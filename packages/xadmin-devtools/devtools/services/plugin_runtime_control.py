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
- 触发约定（见 `docs/adr/` 插件运行时框架文档 §六）：全局代次（启停 / 升级）与权限代次（授权 / 撤权 / 按包重载标记
  :func:`request_package_reload`）都由运行中服务的 watcher 轮询比较 :func:`db_control_generations`
  收敛；CLI 命令只写控制面，不在 CLI 进程里改变运行中的服务。
- 控制面服务（授权 / 安装记录 / 生命周期事件 / 激活单写 / 信任策略）在此再导出。
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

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
from devtools.services.plugin_runtime_activation import bump_control_generation, bump_permission_generation
from devtools.services.plugin_runtime_lease import (
    CONTROL_BUSY_CODE,
    CONTROL_ROW_PK,
    DEFAULT_LEASE_SECONDS,
    DEFAULT_LOCK_TIMEOUT,
    LEASE_RENEW_THREAD_NAME,
    ControlPlaneBusyError,
    ControlPlaneLease,
    _release_lease,
    _renew_lease_once,
    _try_acquire_lease_once,
    control_plane_lock,
    control_plane_problem,
)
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
    "bump_permission_generation",
    "claim_activation",
    "get_installation",
    "grant_permissions",
    "host_trust_resolver",
    "list_grants",
    "package_granted_permissions",
    "record_installation",
    "record_lifecycle_event",
    "request_package_reload",
    "reset_activation",
    "revoke_permissions",
    "runtime_strict_security_enabled",
    "update_installation",
    "upsert_installation",
    "CONTROL_BUSY_CODE",
    "CONTROL_ROW_PK",
    "DEFAULT_LOCK_TIMEOUT",
    "DEFAULT_LEASE_SECONDS",
    "LEASE_RENEW_THREAD_NAME",
    "ControlPlaneBusyError",
    "ControlPlaneLease",
    "control_plane_lock",
    "control_plane_problem",
    "_db_unavailable_reason",
    "_try_acquire_lease_once",
    "_renew_lease_once",
    "_release_lease",
]

logger = get_logger(__name__)


def _state_table_name() -> str:
    from devtools.models import RuntimePluginState

    return str(RuntimePluginState._meta.db_table)


def _db_unavailable_reason() -> str:
    """返回控制面数据库不可用原因；可用时返回空串（不抛异常）。"""

    try:
        from django.apps import apps as django_apps
        from django.conf import settings

        # models_ready 在 AppConfig.ready() 期间已为 True（apps.ready 要等全部 ready 结束）：
        # 启动期托管同步需要读取控制面 DB，不得被 ready 标志误判为不可用。
        if not settings.configured or not django_apps.models_ready:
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


def db_control_generations() -> tuple[int, int]:
    """读取控制面 ``(全局代次, 权限代次)``（控制行缺失时返回 ``(0, 0)``；单次查询）。"""

    from devtools.models import RuntimePluginControl

    row = (
        RuntimePluginControl.objects.filter(pk=CONTROL_ROW_PK)
        .values_list("generation", "permission_generation")
        .first()
    )
    return (int(row[0] or 0), int(row[1] or 0)) if row else (0, 0)


def request_package_reload(package_id: str) -> int | None:
    """写按包重载标记：复用权限代次收敛（watcher 发现代次领先 → ``sync()`` 只热重载该包）.

    供 ``xadmin runtime reload`` 在 CLI 进程内重载成功后调用，使运行中的服务也重载该包；
    不推进全局代次（不迫使所有进程全量 ``sync``）、不重复 ``on_activate``。数据库不可达时
    返回 ``None``：纯文件后端无法通知常驻服务，需重启或等待运行时根下的文件变化。
    """

    return bump_permission_generation(package_id)


def db_permission_generations() -> dict[str, int]:
    """返回 ``package_id -> 最新权限代次``（状态行与安装记录取较大值；无记录不出现）."""

    from devtools.models import PackageInstallation, RuntimePluginState

    result: dict[str, int] = {}
    for package_id, value in RuntimePluginState.objects.values_list("package_id", "permission_generation"):
        result[str(package_id)] = max(result.get(str(package_id), 0), int(value or 0))
    for package_id, value in PackageInstallation.objects.values_list("package_id", "permission_generation"):
        result[str(package_id)] = max(result.get(str(package_id), 0), int(value or 0))
    return result


def db_activation_generations() -> dict[str, int]:
    """返回 ``package_id -> 激活代次``（取自状态行，按包独立推进）."""

    from devtools.models import RuntimePluginState

    return {
        str(package_id): int(generation or 0)
        for package_id, generation in RuntimePluginState.objects.values_list("package_id", "generation")
    }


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
