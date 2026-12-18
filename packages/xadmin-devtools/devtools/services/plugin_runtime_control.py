#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件 DB 控制面：启用意图、全局代次与单写者租约锁.

- 状态后端解析 :func:`resolve_state_backend`：显式 ``file`` / ``db`` 优先；``auto``
  （或非法值）读取环境变量 ``XADMIN_PLUGIN_RUNTIME_STATE_BACKEND``，仍为 ``auto`` 时
  探测数据库可用性与控制面数据表是否存在：可用选 ``db``，否则回落 ``file``。
- 状态读写：``db_read_state`` / ``db_write_state`` / ``db_update_state`` 在
  ``transaction.atomic()`` 内以 ``select_for_update()`` 锁控制面单例行，串行化并发
  写入；``db_generation`` 返回全局代次，``db_enabled_map`` 单次查询返回启用映射。
- 存量迁移：:func:`import_file_state` / :func:`ensure_file_state_imported` 一次性
  导入 ``.runtime-state.json`` 的启用列表；DB 已有状态行时只置标记不覆盖。
- 单写者锁 :func:`control_plane_lock`：基于控制面行的租约，只在获取 / 释放 / 续租的
  短事务内持行锁；不同 owner 超时抛 :class:`ControlPlaneBusyError`（``XADM-PKG-409``）。
- 控制面服务（授权 / 安装记录 / 生命周期事件 / 激活单写 / 信任策略）在此再导出。
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from common.core.package import Problem
from common.utils import get_logger
from devtools.services.plugin_control_plane import (
    claim_activation,
    get_installation,
    grant_permissions,
    list_grants,
    package_granted_permissions,
    record_installation,
    record_lifecycle_event,
    reset_activation,
    revoke_permissions,
    update_installation,
    upsert_installation,
)
from devtools.services.plugin_runtime_activation import bump_control_generation
from devtools.services.plugin_runtime_store import (
    BACKEND_AUTO,
    BACKEND_DB,
    BACKEND_FILE,
    STATE_BACKEND_ENV,
    VALID_STATE_BACKENDS,
    normalize_enabled,
)
from devtools.services.plugin_trust_policy import (
    DynamicTrustResolver,
    build_runtime_permission_policy,
    host_trust_resolver,
    runtime_strict_security_enabled,
)

__all__ = [
    "DynamicTrustResolver",
    "build_runtime_permission_policy",
    "bump_control_generation",
    "claim_activation",
    "get_installation",
    "grant_permissions",
    "host_trust_resolver",
    "list_grants",
    "package_granted_permissions",
    "record_installation",
    "record_lifecycle_event",
    "reset_activation",
    "revoke_permissions",
    "runtime_strict_security_enabled",
    "update_installation",
    "upsert_installation",
]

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


def _state_table_name() -> str:
    from devtools.models import RuntimePluginState

    return str(RuntimePluginState._meta.db_table)


def _db_unavailable_reason() -> str:
    """返回控制面数据库不可用原因；可用时返回空串（不抛异常）。"""

    try:
        from django.apps import apps as django_apps
        from django.conf import settings

        if not settings.configured or not django_apps.ready:
            return "Django 尚未完成初始化"
        from django.db import connection

        if not connection.settings_dict.get("NAME"):
            return "数据库未配置"
        table = _state_table_name()
        with connection.cursor() as cursor:
            tables = connection.introspection.table_names(cursor)
        if table not in tables:
            return f"缺少控制面数据表 {table}（请先执行 python manage.py migrate devtools）"
        return ""
    except Exception as exc:  # noqa: BLE001 数据库未配置 / 连接失败 / 测试阻断时按不可用处理
        return f"{type(exc).__name__}: {exc}"


def resolve_state_backend(requested: str = BACKEND_AUTO) -> str:
    """解析运行时插件状态后端（``file`` / ``db``）.

    显式 ``file`` / ``db`` 优先；``auto``（或非法值）先读环境变量
    ``XADMIN_PLUGIN_RUNTIME_STATE_BACKEND``，仍为 ``auto`` 时按数据库可用性探测：
    可用返回 ``db``，否则回落 ``file``；显式 ``db`` 不可用时抛 ``RuntimeError``。
    """

    raw = str(requested or BACKEND_AUTO).strip().lower()
    if raw not in VALID_STATE_BACKENDS:
        raw = BACKEND_AUTO
    if raw == BACKEND_AUTO:
        env = os.environ.get(STATE_BACKEND_ENV, "").strip().lower()
        if env in VALID_STATE_BACKENDS:
            raw = env
    if raw == BACKEND_FILE:
        return BACKEND_FILE
    reason = _db_unavailable_reason()
    if raw == BACKEND_DB:
        if reason:
            raise RuntimeError(f"运行时插件状态后端 db 不可用：{reason}")
        return BACKEND_DB
    return BACKEND_FILE if reason else BACKEND_DB


# ---------------------------------------------------------------- 状态读写


def db_enabled_map() -> dict[str, bool]:
    """单次查询返回全部控制面状态行的启用映射（``package_id -> enabled``）。"""

    from devtools.models import RuntimePluginState

    return {
        str(package_id): bool(enabled)
        for package_id, enabled in RuntimePluginState.objects.values_list("package_id", "enabled")
    }


def db_read_state() -> dict[str, Any]:
    """读取控制面启用意图（按 ``package_id`` 升序返回启用列表；单次查询）。"""

    enabled = [package_id for package_id, flag in db_enabled_map().items() if flag]
    return {"enabled": normalize_enabled(sorted(enabled))}


def db_generation() -> int:
    """读取控制面全局代次（控制行缺失时返回 0）。"""

    from devtools.models import RuntimePluginControl

    value = RuntimePluginControl.objects.filter(pk=CONTROL_ROW_PK).values_list("generation", flat=True).first()
    return int(value or 0)


def _apply_state_rows(rows: dict[str, Any], current: list[str], updated: list[str], generation: int) -> None:
    """按差异更新状态行：新增 / 重新启用置 ``enabled=True``，移除置 ``False``。"""

    from devtools.models import RuntimePluginState

    desired = set(updated)
    for package_id in updated:
        row = rows.get(package_id)
        if row is None:
            RuntimePluginState.objects.create(package_id=package_id, enabled=True, generation=generation)
        elif not row.enabled:
            row.enabled = True
            row.generation = generation
            row.save(update_fields=["enabled", "generation", "updated_at"])
    for package_id in current:
        if package_id in desired:
            continue
        row = rows.get(package_id)
        if row is None:
            continue
        row.enabled = False
        row.generation = generation
        row.save(update_fields=["enabled", "generation", "updated_at"])


def db_update_state(mutate: Callable[[list[str]], Iterable[str]]) -> dict[str, Any]:
    """在控制面行锁内读取 → 变换 → 按差异写状态行并递增代次.

    返回 ``{"enabled": [...], "generation": 全局代次}``；停用只把行置
    ``enabled=False`` 并更新行代次，不删除行（保留审计与代次轨迹）。
    """

    from django.db import transaction

    from devtools.models import RuntimePluginControl, RuntimePluginState

    with transaction.atomic():
        control, _created = RuntimePluginControl.objects.select_for_update().get_or_create(pk=CONTROL_ROW_PK)
        rows = {row.package_id: row for row in RuntimePluginState.objects.select_for_update().all()}
        current = [package_id for package_id in sorted(rows) if rows[package_id].enabled]
        updated = normalize_enabled(mutate(list(current)))
        generation = int(control.generation) + 1
        control.generation = generation
        control.save(update_fields=["generation", "updated_at"])
        _apply_state_rows(rows, current, updated, generation)
        return {"enabled": sorted(updated), "generation": generation}


def db_write_state(enabled: Iterable[str]) -> dict[str, Any]:
    """整体覆盖启用意图（事务内串行化，返回新的启用列表与代次）。"""

    desired = normalize_enabled(enabled)
    return db_update_state(lambda _current: desired)


# ---------------------------------------------------------------- 文件状态迁移


def import_file_state(root: Path, *, force: bool = False) -> dict[str, Any]:
    """首次启用 DB 控制面时把存量状态文件一次性导入状态行（事务内幂等）.

    - ``state_imported`` 已为真且非 ``force``：直接返回，不递增代次；
    - DB 已有状态行且非 ``force``：只置 ``state_imported=True``，不覆盖既有意图；
    - 文件缺失 / 损坏时 ``read_state`` 回退空，同样置标记避免每次检查；
    - 仅当导入到非空启用列表（或 ``force`` 覆盖已有行）时递增全局代次。

    返回 ``{"migrated", "state_imported", "enabled", "generation"}``。
    """

    from django.db import transaction

    from devtools.models import RuntimePluginControl, RuntimePluginState

    with transaction.atomic():
        control, _created = RuntimePluginControl.objects.select_for_update().get_or_create(pk=CONTROL_ROW_PK)
        generation = int(control.generation)
        if control.state_imported and not force:
            return {"migrated": False, "state_imported": True, "enabled": [], "generation": generation}
        rows = {row.package_id: row for row in RuntimePluginState.objects.select_for_update().all()}
        if rows and not force:
            control.state_imported = True
            control.save(update_fields=["state_imported", "updated_at"])
            enabled_now = sorted(package_id for package_id in rows if rows[package_id].enabled)
            return {"migrated": True, "state_imported": True, "enabled": enabled_now, "generation": generation}
        from devtools.services.plugin_runtime_store import read_state

        enabled = normalize_enabled(read_state(Path(root))["enabled"])
        if enabled or (rows and force):
            generation = int(control.generation) + 1
            current = [package_id for package_id in sorted(rows) if rows[package_id].enabled]
            _apply_state_rows(rows, current, enabled, generation)
            control.generation = generation
            control.state_imported = True
            control.save(update_fields=["generation", "state_imported", "updated_at"])
        else:
            control.state_imported = True
            control.save(update_fields=["state_imported", "updated_at"])
        return {"migrated": True, "state_imported": True, "enabled": enabled, "generation": generation}


def ensure_file_state_imported(root: Path) -> dict[str, Any]:
    """幂等确保文件状态已导入（已导入时单次只读查询快速返回）."""

    from devtools.models import RuntimePluginControl

    imported = RuntimePluginControl.objects.filter(pk=CONTROL_ROW_PK).values_list("state_imported", flat=True).first()
    if imported:
        return {"migrated": False, "state_imported": True, "enabled": [], "generation": None}
    return import_file_state(root)


# ---------------------------------------------------------------- 单写者租约锁


def _lease_expired(expires_at: datetime | None, now: datetime) -> bool:
    return expires_at is None or expires_at <= now


def _try_acquire_lease_once(owner: str, lease_seconds: float) -> tuple[bool, str]:
    """短事务内检查 / 写入租约；被未过期其他持有者占用时返回 ``(False, holder)``。"""

    from django.db import transaction
    from django.utils import timezone

    from devtools.models import RuntimePluginControl

    with transaction.atomic():
        control, _created = RuntimePluginControl.objects.select_for_update().get_or_create(pk=CONTROL_ROW_PK)
        now = timezone.now()
        holder = str(control.leader_id or "")
        if holder and holder != owner and not _lease_expired(control.lease_expires_at, now):
            return False, holder
        ttl = max(_MIN_LEASE_SECONDS, float(lease_seconds))
        control.leader_id = owner
        control.lease_expires_at = now + timedelta(seconds=ttl)
        control.save(update_fields=["leader_id", "lease_expires_at", "updated_at"])
        return True, owner


def _renew_lease_once(owner: str, lease_seconds: float) -> bool:
    """短事务内刷新仍由 ``owner`` 持有的未过期租约；已失去租约返回 ``False``。"""

    from django.db import transaction
    from django.utils import timezone

    from devtools.models import RuntimePluginControl

    with transaction.atomic():
        control = RuntimePluginControl.objects.select_for_update().filter(pk=CONTROL_ROW_PK).first()
        if control is None or control.leader_id != owner:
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

    def __init__(self, owner: str, *, lease_seconds: float, interval: float) -> None:
        self._owner = owner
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
                    renewed = _renew_lease_once(self._owner, self._lease_seconds)
                except Exception as exc:  # noqa: BLE001 续租异常仅告警，不使线程崩溃
                    logger.warning("插件控制面租约续租失败：owner=%s error=%s", self._owner, exc)
                    renewed = True
                finally:
                    _close_thread_connections()
                if not renewed:
                    return
        finally:
            _close_thread_connections()


def _acquire_lease(owner: str, *, lease_seconds: float, timeout: float, required: bool) -> bool:
    """尝试获取控制面租约；数据库不可用时按 ``required`` 决定降级或抛错。"""

    reason = _db_unavailable_reason()
    if reason:
        if required:
            raise RuntimeError(f"插件控制面数据库不可用：{reason}")
        logger.debug("插件控制面数据库不可用，单写者锁降级为 no-op：%s", reason)
        return False
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            acquired, holder = _try_acquire_lease_once(owner, lease_seconds)
        except Exception as exc:  # noqa: BLE001 获取租约时数据库异常按不可用处理
            if required:
                raise RuntimeError(f"获取插件控制面写锁失败：{exc}") from exc
            logger.warning("获取插件控制面写锁失败，降级为 no-op：%s", exc)
            return False
        if acquired:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ControlPlaneBusyError(owner, holder)
        time.sleep(min(_LEASE_POLL_INTERVAL, remaining))


def _release_lease(owner: str) -> None:
    """短事务内释放仍由 ``owner`` 持有的租约（被接管时不动他人的租约）。"""

    try:
        from django.db import transaction

        from devtools.models import RuntimePluginControl

        with transaction.atomic():
            control = RuntimePluginControl.objects.select_for_update().filter(pk=CONTROL_ROW_PK).first()
            if control is None or control.leader_id != owner:
                return
            control.leader_id = ""
            control.lease_expires_at = None
            control.save(update_fields=["leader_id", "lease_expires_at", "updated_at"])
    except Exception:  # noqa: BLE001 释放租约失败仅告警（租约到期自动失效，不掩盖主流程）
        logger.warning("释放插件控制面租约失败：owner=%s", owner, exc_info=True)


@contextmanager
def control_plane_lock(
    owner: str,
    *,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    timeout: float = DEFAULT_LOCK_TIMEOUT,
    required: bool = False,
    renew_interval: float | None = None,
) -> Iterator[None]:
    """单写者租约锁（短事务获取 / 释放，后台 daemon 线程周期性续租）.

    同一线程内同 owner 可重入（内层不重复获取、不提前释放）；不同 owner 在租约
    未过期时轮询等待，超过 ``timeout`` 抛 :class:`ControlPlaneBusyError`。续租
    间隔缺省 ``max(lease_seconds / 3, 0.05)`` 秒，退出时停止线程并释放自己的租约。
    """

    owner_text = str(owner or "").strip()[:128] or "unknown"
    key = (owner_text, threading.get_ident())
    with _DEPTH_LOCK:
        depth = _HELD_DEPTH.get(key, 0)
        _HELD_DEPTH[key] = depth + 1
    acquired = False
    renewer: _LeaseRenewer | None = None
    if depth == 0:
        try:
            acquired = _acquire_lease(owner_text, lease_seconds=lease_seconds, timeout=timeout, required=required)
        except BaseException:
            with _DEPTH_LOCK:
                _HELD_DEPTH.pop(key, None)
            raise
        if acquired:
            interval = max(float(lease_seconds) / 3.0, 0.05) if renew_interval is None else float(renew_interval)
            renewer = _LeaseRenewer(owner_text, lease_seconds=float(lease_seconds), interval=interval)
            renewer.start()
    try:
        yield
    finally:
        with _DEPTH_LOCK:
            remaining = _HELD_DEPTH.get(key, 1) - 1
            if remaining <= 0:
                _HELD_DEPTH.pop(key, None)
            else:
                _HELD_DEPTH[key] = remaining
        if renewer is not None:
            renewer.stop()
        if acquired and remaining <= 0:
            _release_lease(owner_text)
