#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""AI 动作注册表：按应用自动发现 + 合并（唯一白名单入口）。

约定（应用级扩展点，二开零核心文件改动）：业务 app 提供 ``ai_declarations.py``，
以 ``AI_ACTIONS`` / ``AI_READ_ACTIONS`` / ``AI_WRITE_ACTIONS`` 字典声明动作
（值为 ``ActionSpec`` 或 ``ApiActionSpec``）：

    # myapp/ai_declarations.py
    from ai.services.actions.ai_api_actions import api_action

    AI_ACTIONS = {
        "myapp.thing.list": api_action(...),
    }

发现器遍历 ``apps.get_app_configs()``，声明随 app 安装自动纳入；未安装（模块裁剪
只拦路由，不卸载 app）或未提供文件的应用自然不参与。合并规则：

- key 全局唯一，重复直接 fail-fast（跨应用声明互踩必须在启动/测试期暴露）；
- 声明字典的 key 必须与 ``spec.key`` 一致（防复制粘贴改名漏改，静默失效）；
- 结果按 key 排序，保证工具目录与 prompt 在多环境一致；
- 进程级缓存：改声明需重启（与 ``config.py::URLPATTERNS`` / ``modules.py`` 同口径）。

首次取数发生在 django.setup 之后（目录构建、巡检命令、测试），**不要在
AppConfig.ready() 里构造**——那时 app registry 与数据库都可能未就绪。
"""

from collections.abc import Mapping
from functools import lru_cache
from importlib import import_module
from typing import Any

from django.apps import apps as django_apps
from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy as _

from common.core.capability import (
    get_capability_record,
    list_capabilities,
    register_builtin_capability,
    register_capability,
    reset_capabilities,
    unregister_capability,
)
from common.core.plugin.spi_conflicts import (
    POLICY_STRICT,
    SOURCE_EXTENSION,
    SpiCandidate,
    resolve_spi_conflict,
)
from common.utils import get_logger

logger = get_logger(__name__)

#: 应用级声明文件名（模块名，位于应用根）
DISCOVERY_MODULE = "ai_declarations"
#: 识别的声明变量（``AI_ACTIONS`` 为新约定；两个读写分桶兼容代码生成器产物）
DECLARATION_ATTRS = ("AI_ACTIONS", "AI_READ_ACTIONS", "AI_WRITE_ACTIONS")
#: AI 动作在统一能力注册表中的命名前缀
AI_ACTION_CAPABILITY_PREFIX = "ai.action."


def _declared_specs(module: Any, module_path: str) -> dict[str, Any]:
    """读取一个声明模块的全部动作（合并三个变量桶，校验值与 key 一致）。"""
    declared: dict[str, Any] = {}
    for attr in DECLARATION_ATTRS:
        bucket = getattr(module, attr, None)
        if not bucket:
            continue
        if not isinstance(bucket, dict):
            raise ImproperlyConfigured(f"{module_path}.{attr} 必须是 dict（key → ActionSpec）")
        for key, spec in bucket.items():
            spec_key = str(getattr(spec, "key", "") or "")
            if spec_key != str(key):
                raise ImproperlyConfigured(f"{module_path}.{attr} 声明 key 与规格不一致：{key} != {spec_key}")
            if key in declared:
                raise ImproperlyConfigured(f"{module_path} 内动作声明重复：{key}")
            declared[str(key)] = spec
    return declared


def _app_declarations(app_config: Any) -> dict[str, Any]:
    """读取单个应用的声明；无声明文件返回空（文件存在但内部 import 失败必须暴露）。"""
    module_path = f"{app_config.name}.{DISCOVERY_MODULE}"
    try:
        module = import_module(module_path)
    except ModuleNotFoundError as exc:
        # 只吞「没有声明文件」；文件内的依赖缺失属于声明坏了，必须冒泡
        if exc.name not in (module_path, app_config.name):
            raise
        return {}
    return _declared_specs(module, module_path)


def action_capability_name(key: str) -> str:
    """AI 动作 key 对应的统一能力名（``ai.action.<key>``）。"""
    return f"{AI_ACTION_CAPABILITY_PREFIX}{key}"


def _register_action_capability(
    key: str,
    spec: Any,
    *,
    origin: str,
    app_label: str = "",
    replace: bool = False,
) -> None:
    metadata: dict[str, Any] = {"kind": "ai.action", "origin": origin, "key": key}
    if app_label:
        metadata["app"] = app_label
    name = action_capability_name(key)
    if origin == "declaration":
        # 应用声明属于安装期内置动作（与审批渲染器同口径）：走内置层，
        # 避免测试/热清理调 reset_capabilities() 误清声明镜像导致缓存与注册表失配。
        if get_capability_record(name) is not None:
            unregister_capability(name)
        register_builtin_capability(
            name,
            spec,
            version="1",
            package="ai",
            metadata=metadata,
        )
        return
    register_capability(
        name,
        spec,
        version="1",
        package="ai",
        replace=replace,
        metadata=metadata,
    )


def register_action(spec: Any) -> Any:
    """运行期登记 AI 动作（二开插件扩展点）：声明式 app 用 ``ai_declarations.py``，
    动态装配（运行期才知道动作面）用本函数——立即生效（失效发现缓存）。

    :param spec: 与声明文件同形态的动作 spec（须含唯一 ``key``）；
        与既有 key 冲突 fail-fast（静默覆盖会让两套动作随机胜出）。
    """
    key = str(getattr(spec, "key", None) or (spec.get("key") if isinstance(spec, dict) else "") or "")
    if not key:
        raise ImproperlyConfigured("AI 动作必须携带 key")
    # 与声明文件（ai_declarations.py）的冲突同样即时 fail-fast：静默登记会让
    # 冲突延迟到首个工具目录构建才爆（此时故障定位已远离登记点）
    existing: list[SpiCandidate] = []
    for app_config in django_apps.get_app_configs():
        if key in _app_declarations(app_config):
            existing.append(SpiCandidate(key=key, source="declaration", package=app_config.name))
    record = get_capability_record(action_capability_name(key))
    if record is not None:
        existing.append(
            SpiCandidate(
                key=key,
                source=str(record.metadata.get("origin") or "capability"),
                package=record.package,
            )
        )
    if key in _extension_action_specs():
        existing.append(SpiCandidate(key=key, source=SOURCE_EXTENSION))
    decision = resolve_spi_conflict(
        SpiCandidate(key=key, source="runtime", package="ai"), existing, policy=POLICY_STRICT
    )
    if not decision.accepted:
        winner = decision.winner
        if winner is not None and winner.source == "declaration":
            raise ImproperlyConfigured(f"AI 动作 key 重复：{key}（与声明文件 {winner.package} 冲突）")
        if winner is not None and winner.source == SOURCE_EXTENSION:
            raise ImproperlyConfigured(f"AI 动作 key 重复：{key}（与扩展点 core.ai.action 冲突）")
        raise ImproperlyConfigured(f"AI 动作 key 重复：{key}（register_action）")
    _register_action_capability(key, spec, origin="runtime")
    _base_action_specs.cache_clear()
    _invalidate_contract_cache()
    return spec


def _sync_declared_actions() -> None:
    """把各应用声明同步进统一能力注册表（与运行期登记合并；冲突 fail-fast）。"""
    declared_names: set[str] = set()
    for app_config in django_apps.get_app_configs():
        for key, spec in _app_declarations(app_config).items():
            name = action_capability_name(key)
            existing = get_capability_record(name)
            existing_candidates: list[SpiCandidate] = []
            override = False
            if existing is not None:
                origin = existing.metadata.get("origin")
                existing_candidates.append(
                    SpiCandidate(
                        key=key,
                        source=str(origin or "capability"),
                        package=str(existing.metadata.get("app") or existing.package or ""),
                    )
                )
                conflict = origin == "runtime" or (
                    origin == "declaration" and existing.metadata.get("app") != app_config.label
                )
                override = not conflict
            decision = resolve_spi_conflict(
                SpiCandidate(key=key, source="declaration", package=app_config.label),
                existing_candidates,
                policy=POLICY_STRICT,
                override=override,
            )
            if not decision.accepted:
                raise ImproperlyConfigured(f"AI 动作 key 重复：{key}")
            _register_action_capability(
                key, spec, origin="declaration", app_label=app_config.label, replace=existing is not None
            )
            declared_names.add(name)
    # 声明热改（应用裁剪/声明删除）后清理失效声明镜像；运行期登记保留
    for name, record in list_capabilities(prefix=AI_ACTION_CAPABILITY_PREFIX).items():
        if record.metadata.get("origin") == "declaration" and name not in declared_names:
            unregister_capability(name)


@lru_cache(maxsize=1)
def _base_action_specs() -> dict[str, Any]:
    """声明 + 运行期登记的动作注册表（进程级缓存；扩展点贡献每次调用实时叠加）。"""
    _sync_declared_actions()
    merged: dict[str, Any] = {}
    for name, record in list_capabilities(prefix=AI_ACTION_CAPABILITY_PREFIX).items():
        key = str(record.metadata.get("key") or name[len(AI_ACTION_CAPABILITY_PREFIX) :])
        if key in merged:
            raise ImproperlyConfigured(f"AI 动作 key 重复：{key}")
        merged[key] = record.provider
    logger.debug("ai action registry discovered: %s actions", len(merged))
    return dict(sorted(merged.items()))


def _normalize_required_visits(raw: Any) -> tuple[tuple[str, str], ...]:
    """规整扩展动作的权限点声明：仅接受 ``(method, path)`` 二元组列表。"""
    visits: list[tuple[str, str]] = []
    for item in raw or ():
        if isinstance(item, (list, tuple)) and len(item) == 2:
            method, path = str(item[0] or "").upper(), str(item[1] or "")
            if method and path:
                visits.append((method, path))
    return tuple(visits)


def _default_extension_validate(rules: dict[str, Any]) -> Any:
    """扩展动作默认参数校验：按 metadata.params 的 required/const 收敛白名单。"""

    def validate(user: Any, params: Any) -> tuple[dict[str, Any], str | None]:
        if not isinstance(params, Mapping):
            return {}, str(_("Operation failed, please check the submitted data"))
        clean: dict[str, Any] = {}
        for name, rule in rules.items():
            if not isinstance(rule, Mapping):
                continue
            if "const" in rule:
                clean[name] = rule["const"]
                continue
            if name not in params:
                if rule.get("required"):
                    return {}, str(_("Missing required parameter: {}").format(name))
                continue
            clean[name] = params[name]
        return clean, None

    return validate


def _normalize_extension_result(result: Any) -> dict[str, Any]:
    """规整扩展动作返回值：映射且含 ``ok`` 直接采用，None 视为成功，其余判失败。"""
    if result is None:
        return {"ok": True, "detail": str(_("Operation successful")), "data": {}}
    if isinstance(result, Mapping) and "ok" in result:
        ok = bool(result.get("ok"))
        detail = result.get("detail") or (_("Operation successful") if ok else _("Operation failed"))
        data = result.get("data")
        return {"ok": ok, "detail": str(detail), "data": data if isinstance(data, Mapping) else {}}
    logger.warning("extension ai action returned invalid result: %s", type(result).__name__)
    return {"ok": False, "detail": str(_("The action failed, please try again later")), "data": {}}


def _build_extension_action_spec(contribution: Any) -> Any:
    """把 ``core.ai.action`` 贡献转换为 ActionSpec（metadata 声明规格 + provider 执行）。"""
    from ai.services.actions.ai_action_types import ActionSpec

    meta = contribution.metadata or {}
    key = str(meta.get("key") or contribution.contribution_id)
    params = meta.get("params") or {}
    if not isinstance(params, Mapping):
        raise ImproperlyConfigured(f"AI 动作扩展点 {contribution.contribution_id} 的 params 必须是 dict")
    validate = meta.get("validate")
    if not callable(validate):
        validate = _default_extension_validate(dict(params))
    approval = meta.get("requires_approval", False)
    if not callable(approval):
        approval_flag = bool(approval)

        def _approval(user: Any, params: Any) -> bool:
            return approval_flag

        approval = _approval

    available = meta.get("available", True)
    if not callable(available):
        available_flag = bool(available)

        def _available(user: Any) -> bool:
            return available_flag

        available = _available

    def execute(user: Any, clean_params: Any) -> dict[str, Any]:
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import AI_ACTION_POINT

        context = {"user": user, "key": key, "contribution_id": contribution.contribution_id}
        try:
            result = get_extension_hub().call_contribution(
                AI_ACTION_POINT, contribution.contribution_id, clean_params, context=context
            )
        except Exception:  # noqa: BLE001 扩展动作 provider 异常 / 超时 / 熔断隔离为可读失败结果
            logger.warning(
                "extension ai action failed: cid=%s key=%s", contribution.contribution_id, key, exc_info=True
            )
            return {"ok": False, "detail": str(_("The action failed, please try again later")), "data": {}}
        return _normalize_extension_result(result)

    catalog = meta.get("catalog")
    return ActionSpec(
        key=key,
        label=meta.get("label") or key,
        description=meta.get("description") or key,
        params=dict(params),
        required_visits=_normalize_required_visits(meta.get("required_visits")),
        validate=validate,
        execute=execute,
        requires_approval=approval,
        available=available,
        catalog=catalog if callable(catalog) else None,
        modules=tuple(meta.get("modules") or ()),
    )


def _extension_action_specs() -> dict[str, Any]:
    """从标准扩展点 ``core.ai.action`` 构建动作规格（每次实时读取，卸载即生效）。"""
    from common.core.plugin.hub import get_extension_hub
    from common.core.plugin.standard_points import AI_ACTION_POINT

    specs: dict[str, Any] = {}
    existing: list[SpiCandidate] = []
    for contribution in get_extension_hub().registry.list_contributions(AI_ACTION_POINT):
        spec = _build_extension_action_spec(contribution)
        candidate = SpiCandidate(
            key=spec.key,
            source=SOURCE_EXTENSION,
            priority=int(contribution.priority or 0),
            package=contribution.package,
            contribution_id=contribution.contribution_id,
        )
        decision = resolve_spi_conflict(candidate, existing, policy=POLICY_STRICT)
        if not decision.accepted:
            raise ImproperlyConfigured(f"AI 动作 key 重复：{spec.key}（扩展点 core.ai.action 贡献冲突）")
        existing.append(candidate)
        specs[spec.key] = spec
    return specs


def action_specs() -> dict[str, Any]:
    """全量动作注册表（各应用声明 + 运行期登记 + 扩展点贡献；key 排序保证多环境一致）。"""
    base = _base_action_specs()
    extensions = _extension_action_specs()
    if not extensions:
        return base
    merged = dict(base)
    base_candidates = [SpiCandidate(key=key, source="capability") for key in base]
    for key, spec in extensions.items():
        decision = resolve_spi_conflict(
            SpiCandidate(key=key, source=SOURCE_EXTENSION),
            base_candidates,
            policy=POLICY_STRICT,
        )
        if not decision.accepted:
            raise ImproperlyConfigured(f"AI 动作 key 重复：{key}（与扩展点 core.ai.action 冲突）")
        merged[key] = spec
    return dict(sorted(merged.items()))


def _invalidate_contract_cache() -> None:
    """注册表重建后同步失效框架契约缓存（防同一契约解析出两个对象）。"""
    from common.contracts import invalidate_contract

    invalidate_contract("API_ACTION_SPECS")


def reset_action_specs_cache() -> None:
    """清空发现缓存与运行期登记（测试 / 声明热改后的显式重建入口）。"""
    reset_capabilities(prefix=AI_ACTION_CAPABILITY_PREFIX)
    _base_action_specs.cache_clear()
    _invalidate_contract_cache()
