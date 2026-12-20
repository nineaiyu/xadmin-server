#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件信任解析与严格安全策略.

- :class:`DynamicTrustResolver`：官方条目取 ``default_trust_resolver()``，已验签包 id 每次
  从 ``PackageInstallation`` 实时读取（安装签名包后无需重启即可生效）；
- :func:`runtime_strict_security_enabled`：显式环境变量合法真 / 假值优先，其次 pytest
  或 Django 调试模式关闭，其余（含无 Django 配置的保守场景）开启；
- :func:`security_posture_summary`：启动 / 自检可读的安全摘要（严格开关与原因、签名策略、
  worker 隔离的配置值与实测生效值、inprocess 管理员授权列表）；
- :func:`build_runtime_permission_policy`：组装动态信任解析 + DB 授权解析 + 严格开关 +
  worker 隔离实测 + 逐包 inprocess 管理员授权解析。
"""

from __future__ import annotations

import os
import time
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package.trust import TrustLevel, TrustResolver, default_trust_resolver
from common.utils import get_logger
from devtools.services.plugin_control_plane import package_granted_permissions

if TYPE_CHECKING:
    from common.core.plugin.lifecycle import PluginRuntimeManager

logger = get_logger(__name__)

#: 严格安全开关环境变量（合法真 / 假值优先于运行环境推断）
STRICT_SECURITY_ENV = "XADMIN_PLUGIN_STRICT_SECURITY"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})
_MANAGER_CACHE: OrderedDict[tuple[str, str], PluginRuntimeManager] = OrderedDict()
_MANAGER_CACHE_LIMIT = 16
#: 视为「已实测生效」的 worker 隔离方式（内置 bwrap 或运维注入的隔离包装前缀）
_EFFECTIVE_ISOLATIONS = frozenset({"bwrap", "wrapper"})
#: 已验签安装记录集合的短 TTL 缓存（秒；多进程下其他节点写入靠 TTL 刷新，进程内写操作主动清）
TRUST_CACHE_TTL_ENV = "XADMIN_PLUGIN_TRUST_CACHE_TTL_SECONDS"
DEFAULT_TRUST_CACHE_TTL_SECONDS = 2.0
_VERIFIED_CACHE: tuple[float, frozenset[str]] | None = None


def default_runtime_manager(root: str, state_backend: str) -> PluginRuntimeManager:
    """按（根目录, 状态后端）复用默认运行时管理器（自动后端场景跨 CLI 子命令保持加载态）。"""

    from common.core.plugin.lifecycle import PluginRuntimeManager

    key = (root, state_backend)
    cached = _MANAGER_CACHE.get(key)
    if cached is not None:
        _MANAGER_CACHE.move_to_end(key)
        return cached
    manager = PluginRuntimeManager(permission_policy=build_runtime_permission_policy())
    _MANAGER_CACHE[key] = manager
    while len(_MANAGER_CACHE) > _MANAGER_CACHE_LIMIT:
        _MANAGER_CACHE.popitem(last=False)
    return manager


def _django_ready() -> bool:
    """Django 是否已配置且模型可用（``AppConfig.ready()`` 期间 ``models_ready`` 已为 True，未就绪时按无已验签包处理）。"""

    try:
        from django.apps import apps as django_apps
        from django.conf import settings

        return bool(settings.configured and django_apps.models_ready)
    except Exception:  # noqa: BLE001 未配置 Django 时按未就绪处理
        return False


def _trust_cache_ttl() -> float:
    raw = os.environ.get(TRUST_CACHE_TTL_ENV, "").strip()
    if not raw:
        return DEFAULT_TRUST_CACHE_TTL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TRUST_CACHE_TTL_SECONDS
    return value if value >= 0 else DEFAULT_TRUST_CACHE_TTL_SECONDS


def reset_trust_resolver_cache() -> None:
    """清空已验签安装集合缓存（安装记录 / 代次变化与测试隔离用）."""

    global _VERIFIED_CACHE
    _VERIFIED_CACHE = None


def _verified_installation_ids() -> frozenset[str]:
    global _VERIFIED_CACHE
    if not _django_ready():
        return frozenset()
    now = time.monotonic()
    cached = _VERIFIED_CACHE
    if cached is not None and now < cached[0]:
        return cached[1]
    try:
        from devtools.models import PackageInstallation

        rows = PackageInstallation.objects.filter(trust_level="verified").values_list("package_id", flat=True)
        ids = frozenset(str(value) for value in rows)
    except Exception as exc:  # noqa: BLE001 读取失败按无已验签包处理
        logger.debug("读取已验签安装记录失败（按空集合处理）：%s", exc)
        return frozenset()
    _VERIFIED_CACHE = (now + _trust_cache_ttl(), ids)
    return ids


class DynamicTrustResolver(TrustResolver):
    """动态信任解析器：官方条目取默认解析器，已验签包 id 每次从安装记录实时读取。"""

    def __init__(self) -> None:
        super().__init__()
        self._base_cache: TrustResolver | None = None

    def _base(self) -> TrustResolver:
        """官方条目按实例缓存（官方清单运行期不变）；已验签集合仍每次实时读取。"""
        if self._base_cache is None:
            try:
                self._base_cache = default_trust_resolver()
            except Exception:  # noqa: BLE001 默认解析器不可用时回退空解析器
                self._base_cache = TrustResolver()
        return self._base_cache

    @property
    def official_ids(self) -> frozenset[str]:
        return frozenset(str(item) for item in self._base().official_ids)

    @property
    def official_paths(self) -> tuple[Path, ...]:
        return tuple(Path(item) for item in self._base().official_paths)

    @property
    def verified_ids(self) -> frozenset[str]:
        base_ids = frozenset(str(item) for item in self._base().verified_ids)
        return base_ids | _verified_installation_ids()

    def resolve(self, manifest: Any) -> TrustLevel:
        base_level = self._base().resolve(manifest)
        if base_level is not TrustLevel.UNVERIFIED:
            return base_level
        package_id = str(getattr(manifest, "id", "") or "").strip()
        if package_id and package_id in _verified_installation_ids():
            return TrustLevel.VERIFIED
        return TrustLevel.UNVERIFIED


def host_trust_resolver() -> TrustResolver:
    """宿主信任解析器：默认官方条目 + 已验签安装记录实时合并。"""

    return DynamicTrustResolver()


def _settings_debug_enabled() -> bool:
    try:
        from django.conf import settings

        if not settings.configured:
            return False
        return bool(getattr(settings, "DEBUG", False)) or bool(getattr(settings, "DEBUG_DEV", False))
    except Exception:  # noqa: BLE001 Django 未配置时按非调试处理
        return False


def _strict_decision() -> tuple[bool, str]:
    """返回（是否严格, 原因）：显式环境变量 > pytest > Django 调试模式 > 默认开启。"""

    raw = os.environ.get(STRICT_SECURITY_ENV, "").strip().lower()
    if raw in _TRUE_VALUES:
        return True, f"env:{STRICT_SECURITY_ENV}"
    if raw in _FALSE_VALUES:
        return False, f"env:{STRICT_SECURITY_ENV}"
    if os.environ.get("PYTEST_CURRENT_TEST", "").strip():
        return False, "pytest"
    if _settings_debug_enabled():
        return False, "debug"
    return True, "default"


def runtime_strict_security_enabled() -> bool:
    """是否启用运行时严格安全策略（显式环境变量 > 测试/调试环境关闭 > 其余保守开启）。"""

    return _strict_decision()[0]


def security_posture_summary() -> dict[str, Any]:
    """插件运行时安全摘要（严格开关与原因 / 签名策略 / worker 隔离实测 / inprocess 管理员授权）.

    ``worker_isolation`` 是实测生效值（``bwrap`` / ``wrapper`` / ``none``），``isolation`` 同时
    给出配置值 ``configured``、生效值 ``effective`` 与 ``shutil.which`` 实测的 ``available``；
    ``inprocess_opt_in`` 是管理员逐包显式授权的包 id 列表。签名策略与 worker 隔离延迟导入并
    容错：无 Django 配置或模块不可用时返回 ``unknown``，保证启动告警与 ``doctor`` 只读自检
    不因环境差异失败。
    """

    strict, reason = _strict_decision()
    try:
        from devtools.services.trust_store import package_signature_policy

        signature_policy = str(package_signature_policy())
    except Exception:  # noqa: BLE001 摘要读取失败不影响启动与自检
        signature_policy = "unknown"
    try:
        from common.core.plugin.lifecycle_worker_env import worker_isolation_status

        status = worker_isolation_status()
        isolation: dict[str, Any] = {
            "configured": str(status.get("configured") or "unknown"),
            "effective": str(status.get("effective") or "unknown"),
            "available": bool(status.get("available")),
        }
        if isolation["configured"] == "wrapper":
            isolation["probed"] = bool(status.get("probed", False))
            if status.get("probe_error"):
                isolation["probe_error"] = str(status.get("probe_error"))
        worker_isolation = isolation["effective"]
    except Exception:  # noqa: BLE001 摘要读取失败不影响启动与自检
        isolation = {"configured": "unknown", "effective": "unknown", "available": False}
        worker_isolation = "unknown"
    try:
        from devtools.services.plugin_inprocess_opt_in import inprocess_opt_in_ids

        inprocess_opt_in = sorted(inprocess_opt_in_ids())
    except Exception:  # noqa: BLE001 授权读取失败按无授权处理（保守）
        inprocess_opt_in = []
    return {
        "strict": strict,
        "strict_reason": reason,
        "signature_policy": signature_policy,
        "worker_isolation": worker_isolation,
        "isolation": isolation,
        "inprocess_opt_in": inprocess_opt_in,
    }


def runtime_security_findings() -> list[dict[str, Any]]:
    """运行时插件安全自检条目（供 ``doctor`` 消费；``level`` 取 ``pass`` / ``warn`` / ``fail``）.

    严格模式下只认实测生效的 worker 隔离：找不到 bwrap（且无运维 wrapper）时第三方插件
    subprocess 会在加载期被拒绝，自检必须报 ``fail``（而不是绿色通过）并给出修复命令。
    """

    posture = security_posture_summary()
    strict = bool(posture.get("strict"))
    reason = str(posture.get("strict_reason") or "unknown")
    raw_isolation = posture.get("isolation")
    isolation: dict[str, Any] = raw_isolation if isinstance(raw_isolation, dict) else {}
    effective = str(isolation.get("effective") or posture.get("worker_isolation") or "unknown")
    configured = str(isolation.get("configured") or effective)
    available = "yes" if isolation.get("available") else "no"
    opt_in = [str(item) for item in (posture.get("inprocess_opt_in") or [])]
    detail = (
        f"strict={'on' if strict else 'off'}（原因：{reason}），"
        f"签名策略：{posture.get('signature_policy') or 'unknown'}，"
        f"worker 隔离：{effective}（configured={configured}，available={available}）"
    )
    if opt_in:
        detail = f"{detail}，inprocess 管理员授权：{','.join(opt_in)}"
    if strict:
        if effective in _EFFECTIVE_ISOLATIONS:
            return [{"level": "pass", "name": "插件运行时安全", "detail": detail}]
        if effective == "unknown":
            return [
                {
                    "level": "warn",
                    "name": "插件运行时安全",
                    "detail": f"{detail}；无法确认 worker 隔离是否生效",
                    "fix": "确认宿主机可执行 `bwrap`（镜像已内置 bubblewrap）或配置 XADMIN_PLUGIN_WORKER_WRAPPER",
                }
            ]
        return [
            {
                "level": "fail",
                "name": "插件运行时安全",
                "detail": (
                    f"{detail}；严格模式下缺少实测生效的 OS 隔离，第三方插件 subprocess 将被拒绝加载"
                    "（仅官方 builtin 包与管理员显式 inprocess 授权可加载）"
                ),
                "fix": (
                    "二选一或组合：(1) 宿主机 / 容器允许非特权 user namespace（如 Ubuntu 24.04 调整 "
                    "kernel.apparmor_restrict_unprivileged_userns / kernel.unprivileged_userns_clone 后复测 "
                    "`bwrap`）；(2) 配置经实测生效的 XADMIN_PLUGIN_WORKER_WRAPPER；"
                    "(3) 管理员逐包 `xadmin package inprocess-opt-in <id>` 走 inprocess（隔离更弱，不推荐作为默认）；"
                    "不要以 `--privileged` 或关闭 XADMIN_PLUGIN_STRICT_SECURITY 作为默认方案；复检：doctor --plugin <id>"
                ),
            }
        ]
    if reason == "pytest":
        return [{"level": "pass", "name": "插件运行时安全", "detail": f"{detail}；测试环境豁免"}]
    return [
        {
            "level": "warn",
            "name": "插件运行时安全",
            "detail": detail,
            "fix": "生产环境设置 XADMIN_PLUGIN_STRICT_SECURITY=1 并确保 DEBUG=false",
        }
    ]


def build_runtime_permission_policy() -> Any:
    """构造运行时权限策略：动态信任解析 + DB 授权解析 + 严格模式开关 + 隔离实测 + inprocess 授权."""

    from common.core.plugin.permissions import PermissionPolicy
    from devtools.services.plugin_inprocess_opt_in import is_inprocess_opted_in

    strict = runtime_strict_security_enabled()
    return PermissionPolicy(
        trust_resolver=host_trust_resolver(),
        grant_resolver=package_granted_permissions,
        enforce_trust=strict,
        enforce_grants=strict,
        inprocess_opt_in_resolver=is_inprocess_opted_in,
        worker_isolation_resolver=runtime_worker_isolation,
    )


def runtime_worker_isolation() -> str:
    """实测生效的 worker 隔离方式（读取失败按 ``unknown`` 处理，严格模式据此拒绝第三方 subprocess）."""

    try:
        from common.core.plugin.lifecycle_worker_env import worker_isolation_status

        return str(worker_isolation_status().get("effective") or "unknown")
    except Exception:  # noqa: BLE001 读取失败按未知处理（保守拒绝）
        return "unknown"
