# -*- coding:utf-8 -*-
"""插件执行信任判定：签名可信 ≠ 允许在宿主进程内执行（严格模式）.

- ``builtin``（官方）包：inprocess / subprocess 均放行；
- 第三方（``verified`` / ``unverified``）：默认必须 ``subprocess`` 且宿主实测到生效的 OS 隔离
  （bwrap 或运维注入的 wrapper）；``inprocess`` 仅当管理员逐包显式授权
  （``inprocess_opt_in_resolver``）时放行并告警；
- ``dev_mode`` / 未启用 ``enforce_trust`` 时沿用旧行为（不拦截）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from common.core.package.trust import TrustLevel, TrustResolver
from common.utils import get_logger

logger = get_logger(__name__)

#: 视为「已实测生效」的 worker 隔离方式（内置 bwrap 或运维注入的隔离包装前缀）
EFFECTIVE_ISOLATIONS = frozenset({"bwrap", "wrapper"})


def inprocess_opted_in(package_id: str, resolver: Callable[[str], bool] | None) -> bool:
    """管理员是否逐包显式授权该第三方包在宿主进程内执行（解析异常按未授权 fail-closed）。"""

    if resolver is None or not package_id:
        return False
    try:
        return bool(resolver(package_id))
    except Exception:  # noqa: BLE001 授权解析异常按未授权 fail-closed
        logger.warning("inprocess 管理员授权解析失败：package=%s", package_id, exc_info=True)
        return False


def effective_worker_isolation(resolver: Callable[[], str] | None) -> str:
    """实测生效的 worker 隔离方式；未接线或探测异常按 ``unknown``（严格模式据此拒绝）。"""

    if resolver is None:
        return "unknown"
    try:
        return str(resolver() or "unknown").strip().lower() or "unknown"
    except Exception:  # noqa: BLE001 隔离探测异常按未知 fail-closed
        logger.warning("worker 隔离探测失败（按 unknown 处理）", exc_info=True)
        return "unknown"


def evaluate_execution_denial(
    manifest: Any,
    *,
    trust_resolver: TrustResolver,
    enforce_trust: bool,
    dev_mode: bool,
    inprocess_opt_in_resolver: Callable[[str], bool] | None,
    worker_isolation_resolver: Callable[[], str] | None,
) -> str | None:
    """返回拒绝加载的原因（``None`` = 允许）；纯策略函数，不写任何状态."""

    if not enforce_trust:
        return None
    level = trust_resolver.resolve(manifest)
    if level is TrustLevel.BUILTIN or dev_mode:
        return None
    mode = getattr(getattr(manifest, "sandbox", None), "mode", "inprocess")
    if not isinstance(mode, str) or not mode:
        mode = "inprocess"
    raw_id = str(getattr(manifest, "id", "") or "").strip()
    package_id = raw_id or "<unknown>"
    if mode == "subprocess":
        isolation = effective_worker_isolation(worker_isolation_resolver)
        if isolation in EFFECTIVE_ISOLATIONS:
            return None
        return (
            f"第三方插件 {package_id} 以 subprocess 运行，但宿主未实测到生效的 OS 隔离"
            f"（effective={isolation}，需要可用的 bubblewrap 或实测可执行的 XADMIN_PLUGIN_WORKER_WRAPPER）；"
            "严格模式下拒绝加载。处置：(1) 宿主机 / 容器允许非特权 user namespace"
            "（如 Ubuntu 24.04 的 kernel.apparmor_restrict_unprivileged_userns / kernel.unprivileged_userns_clone）；"
            "(2) 配置经实测生效的隔离 wrapper（XADMIN_PLUGIN_WORKER_WRAPPER）；"
            f"(3) 管理员逐包 `xadmin package inprocess-opt-in {package_id}` 走 inprocess（隔离更弱，不推荐作为默认）；"
            "不要以 --privileged 或关闭 XADMIN_PLUGIN_STRICT_SECURITY 作为默认方案；"
            f"详见 `python manage.py doctor --plugin {package_id}`"
        )
    if inprocess_opted_in(raw_id, inprocess_opt_in_resolver):
        logger.warning(
            "第三方插件 %s 经管理员逐包 inprocess 授权在宿主进程内加载（无进程隔离，线程不可强杀，请确认风险）",
            package_id,
        )
        return None
    return (
        f"第三方插件 {package_id} 默认禁止在宿主进程内执行（inprocess）：签名可信不授予执行信任；"
        "请改为 sandbox.mode=subprocess 并确保 bwrap 可用，或由管理员逐包显式授权 "
        f"`xadmin package inprocess-opt-in {package_id}` 后再加载"
    )
