# -*- coding: utf-8 -*-
"""运行时插件测试夹具：动态写 ``xadmin.json`` + ``plugin.py`` 与回调记录器。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

RECORDED: list[dict[str, Any]] = []

#: 生命周期示例插件默认声明的权限（register 回调登记扩展点贡献）
DEFAULT_PERMISSIONS: tuple[str, ...] = ("extension.register",)
#: 注册生命周期钩子时需要的权限
HOOK_PERMISSIONS: tuple[str, ...] = ("extension.register",)
#: 示例贡献 id（测试探针扩展点贡献）
DEFAULT_CAPABILITY = "acme.runtime.value"
#: 测试探针扩展点（标准扩展点，消费点不参与生命周期回调）
PROBE_POINT = "core.data.export_formatter"


def probe_provider(contribution_id: str = DEFAULT_CAPABILITY, point_id: str = PROBE_POINT):
    """读取测试探针贡献的 provider（未注册返回 None）。"""
    from common.core.plugin.extension_points import get_extension_registry

    contribution = get_extension_registry().get(point_id, contribution_id)
    return None if contribution is None else contribution.provider


def record_event(package_id: str, event: str, **payload: Any) -> None:
    RECORDED.append({"package_id": package_id, "event": event, **payload})


def reset_recorded() -> None:
    RECORDED.clear()


def events_for(package_id: str) -> list[str]:
    return [str(item["event"]) for item in RECORDED if item["package_id"] == package_id]


def records_for(package_id: str, event: str | None = None) -> list[dict[str, Any]]:
    return [item for item in RECORDED if item["package_id"] == package_id and (event is None or item["event"] == event)]


def write_manifest(
    root: Path,
    package_id: str,
    *,
    version: str = "1.0.0",
    permissions: tuple[str, ...] = (),
    sandbox: dict[str, Any] | None = None,
    host: str = "",
    sdk_backend: str = "",
    requires: tuple[str, ...] = (),
    apps: tuple[str, ...] = (),
    extra: dict[str, Any] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {
        "schemaVersion": 2,
        "id": package_id,
        "name": package_id.replace("_", " ").replace("-", " ").title() or package_id,
        "version": version,
        "kind": "third-party",
        "requires": list(requires),
    }
    if permissions:
        data["permissions"] = list(permissions)
    if sandbox:
        data["sandbox"] = dict(sandbox)
    if host:
        data["host"] = host
    if sdk_backend:
        data["sdk"] = {"backend": sdk_backend}
    if apps:
        data["backend"] = {"apps": list(apps)}
    if extra:
        data.update(extra)
    (root / "xadmin.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return root


def write_plugin_source(root: Path, source: str | None, *, rel: str = "plugin.py") -> Path:
    if source is not None:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return root


def write_plugin(
    root: Path,
    package_id: str,
    source: str | None = None,
    *,
    rel: str = "plugin.py",
    version: str = "1.0.0",
    permissions: tuple[str, ...] = (),
    sandbox: dict[str, Any] | None = None,
    host: str = "",
    sdk_backend: str = "",
    requires: tuple[str, ...] = (),
    apps: tuple[str, ...] = (),
    extra: dict[str, Any] | None = None,
) -> Path:
    write_manifest(
        root,
        package_id,
        version=version,
        permissions=permissions,
        sandbox=sandbox,
        host=host,
        sdk_backend=sdk_backend,
        requires=requires,
        apps=apps,
        extra=extra,
    )
    return write_plugin_source(root, source, rel=rel)


def lifecycle_source(
    value: str = "v1",
    *,
    capability: str = DEFAULT_CAPABILITY,
    raise_in: str = "",
    hook_raises: bool = False,
    handle_hook_raises: bool = False,
    register_hook: bool = False,
) -> str:
    """生成生命周期示例插件源码（回调记录到 ``RECORDED``，register 登记测试探针扩展点贡献）。"""
    lines = [
        "from tests.unit.common.plugin._runtime_plugin_fixtures import record_event",
        f"VALUE = {value!r}",
        f"CAPABILITY = {capability!r}",
        "",
        "def register(ctx):",
        "    record_event(ctx.package_id, 'register', value=VALUE)",
        f"    _maybe_raise('register', {raise_in!r})",
    ]
    if register_hook:
        lines.extend(
            [
                "    ctx.register_lifecycle_hook(",
                "        lambda payload: record_event(",
                "            ctx.package_id, 'hook', hook=payload.get('hook'), state=payload.get('state')",
                "        )",
                "    )",
            ]
        )
    if capability:
        lines.append(
            "    ctx.register_extension('core.data.export_formatter', CAPABILITY, "
            "lambda *args, **kwargs: VALUE, replace=True)"
        )
    lines.extend(
        [
            "",
            "def on_load(ctx):",
            "    record_event(ctx.package_id, 'on_load', value=VALUE)",
            f"    _maybe_raise('on_load', {raise_in!r})",
            "",
            "def on_enable(ctx):",
            "    record_event(ctx.package_id, 'on_enable', value=VALUE)",
            f"    _maybe_raise('on_enable', {raise_in!r})",
            "",
            "def on_disable(ctx):",
            "    record_event(ctx.package_id, 'on_disable', value=VALUE)",
            f"    _maybe_raise('on_disable', {raise_in!r})",
            "",
            "def on_unload(ctx):",
            "    record_event(ctx.package_id, 'on_unload', value=VALUE)",
            f"    _maybe_raise('on_unload', {raise_in!r})",
            "",
            "def handle_hook(event, payload):",
            "    record_event(payload['package_id'], 'handle_hook', hook=event, state=payload.get('state'))",
        ]
    )
    if handle_hook_raises:
        lines.append("    raise RuntimeError('handle_hook boom')")
    lines.extend(
        [
            "",
            "def _maybe_raise(stage, target):",
            "    if stage == target:",
            "        raise RuntimeError(f'{stage} boom')",
        ]
    )
    return "\n".join(lines) + "\n"
