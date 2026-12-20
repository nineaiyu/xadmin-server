# -*- coding:utf-8 -*-
"""运行时插件控制面租约锁与数据库可用性探测（由 plugin_runtime_control 再导出）.

租约以控制面单例行为载体：获取 / 续租 / 释放均在短事务内以 ``select_for_update``
校验 owner + 随机 token + 单调 epoch；旧 token 无法释放或续租新租约，同名获取在
租约未过期时失败。``control_plane_lock`` 为线程内同 owner 可重入的上下文管理器，
并在后台 daemon 线程中周期性续租。
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from common.core.package import Problem
from common.utils import get_logger

logger = get_logger(__name__)

#: 控制面单例行主键（全局唯一租约与代次）
CONTROL_ROW_PK = 1
#: 单写者锁被占用时使用的问题码（与统一包协议冲突码一致）
CONTROL_BUSY_CODE = "XADM-PKG-409"
#: 默认租约时长（秒）
DEFAULT_LEASE_SECONDS = 300
#: 默认获取锁等待超时（秒）
DEFAULT_LOCK_TIMEOUT = 10.0
#: 等待租约时的轮询间隔（秒）
_LEASE_POLL_INTERVAL = 0.05
#: 租约时长下限（秒；兼容测试用短租约）
_MIN_LEASE_SECONDS = 0.05
#: 租约续租线程名（测试与清理按此识别）
LEASE_RENEW_THREAD_NAME = "xadmin-plugin-runtime-lease-renewer"
#: 续租线程退出时 join 等待上限（秒）
_RENEW_JOIN_TIMEOUT = 2.0
#: 同进程同 owner 重入深度（键为 owner + 线程号；仅同一线程内可重入）
_HELD_DEPTH: dict[tuple[str, int], int] = {}
_DEPTH_LOCK = threading.Lock()
#: 文件状态后端归档安装互斥锁目录（运行时根控制面目录）
ARCHIVE_LOCK_DIRNAME = ".control-plane"


@dataclass(frozen=True)
class ControlPlaneLease:
    """一次成功获取的控制面租约句柄（owner + 随机 token + 单调 epoch 栅栏）.

    释放与续租必须携带同一句柄；租约被接管或过期后旧句柄不能再释放 / 续租新租约。
    """

    owner: str
    token: str
    epoch: int
    expires_at: datetime | None = None


class ControlPlaneBusyError(RuntimeError):
    """控制面单写者锁被其他持有者占用（问题码 ``XADM-PKG-409``）。"""

    code = CONTROL_BUSY_CODE

    def __init__(self, owner: str, holder: str = "", message: str = "") -> None:
        self.owner = owner
        self.holder = holder
        detail = message or f"插件控制面写锁被占用（当前持有者：{holder or '未知'}），请稍后重试"
        super().__init__(detail)


def control_plane_problem(exc: ControlPlaneBusyError, package_id: str = "") -> Problem:
    """把控制面忙异常转为统一 ``Problem``（问题码 ``XADM-PKG-409``）。"""

    return Problem(code=CONTROL_BUSY_CODE, message=str(exc), package=package_id)


# ---------------------------------------------------------------- 单写者租约锁


def _lease_expired(expires_at: datetime | None, now: datetime) -> bool:
    return expires_at is None or expires_at <= now


def _try_acquire_lease_once(owner: str, lease_seconds: float) -> tuple[ControlPlaneLease | None, str]:
    """短事务内获取租约并返回带栅栏 token / epoch 的句柄.

    只要控制行仍被未过期租约占用就拒绝（包括同名 owner 的另一次独立获取，同线程
    重入由 :func:`control_plane_lock` 的深度表处理）；过期或空闲时生成新的随机
    token 并递增单调 epoch，使旧持有者的 token 立即失效。
    """

    from django.db import transaction
    from django.utils import timezone

    from devtools.models import RuntimePluginControl

    with transaction.atomic():
        control, _created = RuntimePluginControl.objects.select_for_update().get_or_create(pk=CONTROL_ROW_PK)
        now = timezone.now()
        holder = str(control.leader_id or "")
        if holder and not _lease_expired(control.lease_expires_at, now):
            return None, holder
        ttl = max(_MIN_LEASE_SECONDS, float(lease_seconds))
        expires_at = now + timedelta(seconds=ttl)
        new_token = secrets.token_hex(16)
        epoch = int(control.lease_epoch or 0) + 1
        control.leader_id = owner
        control.lease_token = new_token
        control.lease_epoch = epoch
        control.lease_expires_at = expires_at
        control.save(update_fields=["leader_id", "lease_token", "lease_epoch", "lease_expires_at", "updated_at"])
        return ControlPlaneLease(owner=owner, token=new_token, epoch=epoch, expires_at=expires_at), owner


def _renew_lease_once(lease: ControlPlaneLease, lease_seconds: float) -> bool:
    """短事务内续租：仅当 leader / token / epoch 完全匹配且未过期时刷新."""

    from django.db import transaction
    from django.utils import timezone

    from devtools.models import RuntimePluginControl

    with transaction.atomic():
        control = RuntimePluginControl.objects.select_for_update().filter(pk=CONTROL_ROW_PK).first()
        if control is None or str(control.leader_id or "") != lease.owner:
            return False
        if str(control.lease_token or "") != lease.token or int(control.lease_epoch or 0) != lease.epoch:
            return False
        now = timezone.now()
        if _lease_expired(control.lease_expires_at, now):
            return False
        control.lease_expires_at = now + timedelta(seconds=max(_MIN_LEASE_SECONDS, float(lease_seconds)))
        control.save(update_fields=["lease_expires_at", "updated_at"])
        return True


def _close_thread_connections() -> None:
    """关闭当前线程持有的 Django 数据库连接（后台续租线程避免连接泄漏）."""

    try:
        from django.db import connections

        connections.close_all()
    except Exception:  # noqa: BLE001 数据库未配置或关闭失败不得影响后台线程退出
        pass


class _LeaseRenewer:
    """后台租约续租线程：周期性刷新 ``lease_expires_at``，失去租约或停止时退出."""

    def __init__(self, lease: ControlPlaneLease, *, lease_seconds: float, interval: float) -> None:
        self._lease = lease
        self._owner = lease.owner
        self._lease_seconds = lease_seconds
        self._interval = max(0.01, float(interval))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=LEASE_RENEW_THREAD_NAME, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = _RENEW_JOIN_TIMEOUT) -> None:
        self._stop.set()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=timeout)

    def _run(self) -> None:
        try:
            while not self._stop.wait(self._interval):
                try:
                    renewed = _renew_lease_once(self._lease, self._lease_seconds)
                except Exception as exc:  # noqa: BLE001 续租异常仅告警，不使线程崩溃
                    logger.warning("插件控制面租约续租失败：owner=%s error=%s", self._owner, exc)
                    renewed = True
                finally:
                    _close_thread_connections()
                if not renewed:
                    return
        finally:
            _close_thread_connections()


def _acquire_lease(owner: str, *, lease_seconds: float, timeout: float, required: bool) -> ControlPlaneLease | None:
    """尝试获取控制面租约；数据库不可用时按 ``required`` 决定降级或抛错."""

    from devtools.services.plugin_runtime_control import _db_unavailable_reason

    reason = _db_unavailable_reason()
    if reason:
        if required:
            raise RuntimeError(f"插件控制面数据库不可用：{reason}")
        logger.debug("插件控制面数据库不可用，单写者锁降级为 no-op：%s", reason)
        return None
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            acquired, holder = _try_acquire_lease_once(owner, lease_seconds)
        except Exception as exc:  # noqa: BLE001 获取租约时数据库异常按不可用处理
            if required:
                raise RuntimeError(f"获取插件控制面写锁失败：{exc}") from exc
            logger.warning("获取插件控制面写锁失败，降级为 no-op：%s", exc)
            return None
        if acquired is not None:
            return acquired
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ControlPlaneBusyError(owner, holder)
        time.sleep(min(_LEASE_POLL_INTERVAL, remaining))


def _release_lease(lease: ControlPlaneLease) -> None:
    """仅当租约仍由同一 owner + token + epoch 持有时才释放（旧 token 不清新租约）."""

    try:
        from django.db import transaction

        from devtools.models import RuntimePluginControl

        with transaction.atomic():
            control = RuntimePluginControl.objects.select_for_update().filter(pk=CONTROL_ROW_PK).first()
            if control is None or str(control.leader_id or "") != lease.owner:
                return
            if str(control.lease_token or "") != lease.token or int(control.lease_epoch or 0) != lease.epoch:
                return
            control.leader_id = ""
            control.lease_token = ""
            control.lease_expires_at = None
            control.save(update_fields=["leader_id", "lease_token", "lease_expires_at", "updated_at"])
    except Exception:  # noqa: BLE001 释放租约失败仅告警（租约到期自动失效，不掩盖主流程）
        logger.warning("释放插件控制面租约失败：owner=%s", lease.owner, exc_info=True)


def _safe_lock_name(package_id: str) -> str:
    cleaned = "".join(char if char.isalnum() or char in "-_." else "_" for char in str(package_id or "")).strip(".")
    return (cleaned or "unknown")[:100]


@contextmanager
def archive_install_file_lock(
    root: str | Path,
    package_id: str,
    *,
    timeout: float = DEFAULT_LOCK_TIMEOUT,
) -> Iterator[None]:
    """文件状态后端 / 跨进程归档安装互斥锁（``<root>/.control-plane/install-<id>.lock`` 上 flock）.

    ``fcntl.flock(LOCK_EX|LOCK_NB)`` 轮询等待直到 ``timeout``，超时抛
    :class:`ControlPlaneBusyError`（``XADM-PKG-409``）；异常退出时自动释放并关闭句柄。
    非 POSIX 平台无 ``fcntl`` 时退化为 no-op。
    """

    try:
        import fcntl
    except ImportError:  # pragma: no cover - 非 POSIX 平台无进程间文件锁
        yield
        return
    lock_dir = Path(root) / ARCHIVE_LOCK_DIRNAME
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"install-{_safe_lock_name(package_id)}.lock"
    handle = open(lock_path, "a+b")
    deadline = time.monotonic() + max(0.0, float(timeout))
    locked = False
    try:
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ControlPlaneBusyError(f"archive-install:{package_id}", holder="file-lock") from None
                time.sleep(min(_LEASE_POLL_INTERVAL, max(0.0, deadline - time.monotonic())))
        yield
    finally:
        if locked:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


@contextmanager
def control_plane_lock(
    owner: str,
    *,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    timeout: float = DEFAULT_LOCK_TIMEOUT,
    required: bool = False,
    renew_interval: float | None = None,
) -> Iterator[ControlPlaneLease | None]:
    """单写者租约锁（短事务获取 / 释放，后台 daemon 线程周期性续租）.

    同一线程内同 owner 可重入（内层复用外层租约句柄、不提前释放）；其他线程 /
    进程（即使同名 owner）在租约未过期时轮询等待，超过 ``timeout`` 抛
    :class:`ControlPlaneBusyError`。成功获取时 yield 带随机 token 与单调 epoch
    的 :class:`ControlPlaneLease`，数据库不可用降级时 yield ``None``。续租间隔
    缺省 ``max(lease_seconds / 3, 0.05)`` 秒，退出时停止线程并释放自己的租约。
    """

    owner_text = str(owner or "").strip()[:128] or "unknown"
    key = (owner_text, threading.get_ident())
    with _DEPTH_LOCK:
        depth = _HELD_DEPTH.get(key, 0)
        _HELD_DEPTH[key] = depth + 1
    acquired: ControlPlaneLease | None = None
    renewer: _LeaseRenewer | None = None
    if depth == 0:
        try:
            acquired = _acquire_lease(owner_text, lease_seconds=lease_seconds, timeout=timeout, required=required)
        except BaseException:
            with _DEPTH_LOCK:
                _HELD_DEPTH.pop(key, None)
            raise
        if acquired is not None:
            interval = max(float(lease_seconds) / 3.0, 0.05) if renew_interval is None else float(renew_interval)
            renewer = _LeaseRenewer(acquired, lease_seconds=float(lease_seconds), interval=interval)
            renewer.start()
    try:
        yield acquired
    finally:
        with _DEPTH_LOCK:
            remaining = _HELD_DEPTH.get(key, 1) - 1
            if remaining <= 0:
                _HELD_DEPTH.pop(key, None)
            else:
                _HELD_DEPTH[key] = remaining
        if renewer is not None:
            renewer.stop()
        if acquired is not None and remaining <= 0:
            _release_lease(acquired)
