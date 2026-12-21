#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""AI 动作注册表：自动发现 + 合并（唯一白名单入口）。

标准扩展点 ``core.ai.action`` 是唯一权威注册面：应用 ``ai_declarations.py`` 声明、
运行期 ``register_action`` 与插件贡献统一写入扩展点注册表；声明与运行期登记以宿主
托管贡献（``xadmin.host.ai.action.<origin>.<key>``）区分来源。
"""

from collections.abc import Mapping
from functools import lru_cache
from importlib import import_module
from typing import Any

from django.apps import apps as django_apps
from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy as _

from common.core.plugin.extension_points import get_extension_registry
from common.core.plugin.host_contributions import (
    HOST_ORIGIN_DECLARATION,
    HOST_ORIGIN_RUNTIME,
    host_contribution_id,
    host_contribution_origin,
    host_contributions,
    is_host_contribution,
)
from common.core.plugin.spi_conflicts import (
    POLICY_STRICT,
    SOURCE_EXTENSION,
    SpiCandidate,
    resolve_spi_conflict,
)
from common.core.plugin.standard_points import (
    AI_ACTION_POINT,
    register_standard_point_builtin_installer,
)
from common.utils import get_logger

logger = get_logger(__name__)

DISCOVERY_MODULE = "ai_declarations"
DECLARATION_ATTRS = ("AI_ACTIONS", "AI_READ_ACTIONS", "AI_WRITE_ACTIONS")
HOST_AI_ACTION_DOMAIN = "ai.action"
HOST_AI_ACTION_KIND = "ai.action"


def _declared_specs(module: Any, module_path: str) -> dict[str, Any]:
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
    module_path = f"{app_config.name}.{DISCOVERY_MODULE}"
    try:
        module = import_module(module_path)
    except ModuleNotFoundError as exc:
        if exc.name not in (module_path, app_config.name):
            raise
        return {}
    return _declared_specs(module, module_path)


def _host_metadata(origin: str, key: str, app_label: str = "") -> dict[str, Any]:
    meta: dict[str, Any] = {"kind": HOST_AI_ACTION_KIND, "origin": origin, "key": key}
    if app_label:
        meta["app"] = app_label
    return meta


class _ActionPayloadProvider:
    """Wrap non-callable action spec as extension point provider."""

    __slots__ = ("spec",)

    def __init__(self, spec: Any) -> None:
        self.spec = spec

    def __call__(self, params: Any = None, context: Any = None) -> Any:
        execute = getattr(self.spec, "execute", None)
        if callable(execute):
            user = context.get("user") if isinstance(context, Mapping) else None
            return execute(user, params)
        return None


def _as_provider(spec: Any) -> Any:
    return spec if callable(spec) else _ActionPayloadProvider(spec)


def _spec_of_contribution(contribution: Any) -> Any:
    provider = contribution.provider
    return provider.spec if isinstance(provider, _ActionPayloadProvider) else provider


def _host_action_contributions(origins: tuple[str, ...] | None = None) -> list[tuple[str, Any]]:
    return host_contributions(get_extension_registry().list_contributions(AI_ACTION_POINT), origins)


def _host_action_by_key(key: str, origins: tuple[str, ...] | None = None) -> tuple[str, Any] | None:
    for origin, contribution in _host_action_contributions(origins):
        if str((contribution.metadata or {}).get("key") or "") == key:
            return origin, contribution
    return None


def _write_host_action(key: str, spec: Any, origin: str, app_label: str = "", *, replace: bool = False) -> None:
    registry = get_extension_registry()
    registry.register(
        AI_ACTION_POINT,
        host_contribution_id(HOST_AI_ACTION_DOMAIN, origin, key),
        _as_provider(spec),
        package="ai",
        metadata=_host_metadata(origin, key, app_label),
        replace=replace,
    )


def _sync_declared_actions() -> None:
    """Sync app declarations into the standard extension point (fail-fast on conflicts)."""
    registry = get_extension_registry()
    declared: dict[str, tuple[Any, Any]] = {}
    for app_config in django_apps.get_app_configs():
        for key, spec in _app_declarations(app_config).items():
            if key in declared:
                first = declared[key][0].label
                raise ImproperlyConfigured(f"AI 动作 key 重复：{key}（声明文件 {first} / {app_config.label} 冲突）")
            declared[key] = (app_config, spec)
    declared_ids: set[str] = set()
    for key, (app_config, spec) in declared.items():
        if _host_action_by_key(key, origins=(HOST_ORIGIN_RUNTIME,)) is not None:
            raise ImproperlyConfigured(f"AI 动作 key 重复：{key}")
        cid = host_contribution_id(HOST_AI_ACTION_DOMAIN, HOST_ORIGIN_DECLARATION, key)
        declared_ids.add(cid)
        existing = registry.get(AI_ACTION_POINT, cid)
        _write_host_action(
            key,
            spec,
            HOST_ORIGIN_DECLARATION,
            app_config.label,
            replace=existing is not None,
        )
    for _origin, contribution in _host_action_contributions((HOST_ORIGIN_DECLARATION,)):
        if contribution.contribution_id not in declared_ids:
            registry.unregister(AI_ACTION_POINT, contribution.contribution_id)


def register_action(spec: Any) -> Any:
    """Register a runtime AI action on the standard extension point immediately."""
    key = str(getattr(spec, "key", None) or (spec.get("key") if isinstance(spec, dict) else "") or "")
    if not key:
        raise ImproperlyConfigured("AI 动作必须携带 key")
    for app_config in django_apps.get_app_configs():
        if key in _app_declarations(app_config):
            raise ImproperlyConfigured(f"AI 动作 key 重复：{key}（与声明文件 {app_config.label} 冲突）")
    if _host_action_by_key(key) is not None:
        raise ImproperlyConfigured(f"AI 动作 key 重复：{key}（register_action）")
    if key in _extension_action_specs():
        raise ImproperlyConfigured(f"AI 动作 key 重复：{key}（与扩展点 core.ai.action 冲突）")
    _write_host_action(key, spec, HOST_ORIGIN_RUNTIME)
    _base_action_specs.cache_clear()
    _invalidate_contract_cache()
    return spec


@lru_cache(maxsize=1)
def _base_action_specs() -> dict[str, Any]:
    """Declared + runtime host actions cached per process; extension contributions overlaid live."""
    _sync_declared_actions()
    merged: dict[str, Any] = {}
    for _origin, contribution in _host_action_contributions():
        key = str((contribution.metadata or {}).get("key") or "")
        if not key:
            raise ImproperlyConfigured("AI 动作贡献缺少 key")
        if key in merged:
            raise ImproperlyConfigured(f"AI 动作 key 重复：{key}")
        merged[key] = _spec_of_contribution(contribution)
    logger.debug("ai action registry discovered: %s actions", len(merged))
    return dict(sorted(merged.items()))


def _normalize_required_visits(raw: Any) -> tuple[tuple[str, str], ...]:
    visits: list[tuple[str, str]] = []
    for item in raw or ():
        if isinstance(item, (list, tuple)) and len(item) == 2:
            method, path = str(item[0] or "").upper(), str(item[1] or "")
            if method and path:
                visits.append((method, path))
    return tuple(visits)


def _default_extension_validate(rules: dict[str, Any]) -> Any:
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

        context = {"user": user, "key": key, "contribution_id": contribution.contribution_id}
        try:
            result = get_extension_hub().call_contribution(
                AI_ACTION_POINT, contribution.contribution_id, clean_params, context=context
            )
        except Exception:  # noqa: BLE001 extension provider errors isolated as readable failure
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
    specs: dict[str, Any] = {}
    existing: list[SpiCandidate] = []
    for contribution in get_extension_registry().list_contributions(AI_ACTION_POINT):
        if is_host_contribution(contribution):
            continue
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
    """Full action registry: declarations + runtime registrations + extension contributions."""
    base = _base_action_specs()
    extensions = _extension_action_specs()
    if not extensions:
        return base
    merged = dict(base)
    base_candidates = [SpiCandidate(key=key, source="host") for key in base]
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


def _reinstall_declared_action_builtins() -> None:
    """Reinstall app-declared actions after extension point reset (builtin layer)."""
    _base_action_specs.cache_clear()
    _sync_declared_actions()


register_standard_point_builtin_installer(_reinstall_declared_action_builtins)


def _invalidate_contract_cache() -> None:
    from common.contracts import invalidate_contract

    invalidate_contract("API_ACTION_SPECS")


def reset_action_specs_cache() -> None:
    """Clear discovery cache and runtime registrations (test isolation / hot reset)."""
    registry = get_extension_registry()
    for contribution in list(registry.list_contributions(AI_ACTION_POINT)):
        if host_contribution_origin(contribution) == HOST_ORIGIN_RUNTIME:
            registry.unregister(AI_ACTION_POINT, contribution.contribution_id)
    _base_action_specs.cache_clear()
    _invalidate_contract_cache()
