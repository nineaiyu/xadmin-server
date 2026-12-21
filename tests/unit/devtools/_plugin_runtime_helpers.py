# -*- coding: utf-8 -*-
"""运行时插件测试辅助：全局清理 fixture、临时插件 / 归档构造与回调记录器。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from common.core.events import reset_event_handlers
from common.core.package import load_package_manifest
from common.core.plugin.container import reset_container
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import reset_plugin_manager
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from devtools.services.plugin_runtime_host import reset_runtime_host
from devtools.services.xadmin_cli.package_archive import build_archive

RECORDED: list[dict[str, Any]] = []

#: 探针扩展点（宿主标准扩展点，消费点不参与测试回调）
PROBE_POINT = "core.data.export_formatter"


def record_event(package_id: str, event: str, **payload: Any) -> None:
    RECORDED.append({"package_id": package_id, "event": event, **payload})


def reset_recorded() -> None:
    RECORDED.clear()


def events_for(package_id: str) -> list[str]:
    return [str(item["event"]) for item in RECORDED if item["package_id"] == package_id]


def records_for(package_id: str, event: str | None = None) -> list[dict[str, Any]]:
    return [item for item in RECORDED if item["package_id"] == package_id and (event is None or item["event"] == event)]


def drop_runtime_modules() -> None:
    for name in list(sys.modules):
        if name.startswith("_xadmin_runtime_plugin_"):
            sys.modules.pop(name, None)


@pytest.fixture(autouse=True)
def clean_runtime_globals():
    """每个用例前后清理插件进程级单例（容器 / 注册表 / 事件 / 管理器 / 运行时宿主）。"""

    def _clean() -> None:
        drop_runtime_modules()
        reset_recorded()
        reset_container()
        reset_extension_points()
        reset_event_handlers()
        reset_permission_audit_hooks()
        reset_sandbox_manager()
        reset_plugin_manager()
        reset_runtime_host()

    _clean()
    yield
    _clean()


def plugin_source(
    value: str = "v1",
    *,
    capability: str = "",
    search: bool = False,
    subscribe: bool = False,
    raise_in: str = "",
) -> str:
    """生成生命周期示例插件源码：回调写入 ``record_event``，可选探针贡献 / 搜索贡献 / 事件订阅。"""

    lines = [
        "from tests.unit.devtools._plugin_runtime_helpers import record_event",
        f"VALUE = {value!r}",
        f"CAPABILITY = {capability!r}",
        "",
        "def register(ctx):",
        "    record_event(ctx.package_id, 'register', value=VALUE)",
        f"    _maybe_raise('register', {raise_in!r})",
        "    ctx.provide_service(f'{ctx.package_id}.greeter', lambda: VALUE, replace=True)",
    ]
    if capability:
        lines.append(
            "    ctx.register_extension('core.data.export_formatter', CAPABILITY, "
            "lambda *args, **kwargs: VALUE, replace=True)"
        )
    if search:
        lines.extend(
            [
                "    ctx.register_extension(",
                "        'core.search.provider',",
                "        f'{ctx.package_id}.search',",
                "        lambda query, context=None: [{'value': f'{VALUE}:{query}'}],",
                "        priority=0,",
                "        replace=True,",
                "    )",
            ]
        )
    if subscribe:
        lines.append("    ctx.on_event('core.plugin.lifecycle', lambda event: record_event(ctx.package_id, 'event'))")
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
            "def _maybe_raise(stage, target):",
            "    if stage == target:",
            "        raise RuntimeError(f'{stage} boom')",
        ]
    )
    return "\n".join(lines) + "\n"


def write_plugin(
    parent: Path,
    package_id: str,
    *,
    dirname: str | None = None,
    version: str = "1.0.0",
    source: str | None = None,
    permissions: tuple[str, ...] = (
        "service.register",
        "extension.register",
        "event.subscribe",
    ),
    requires: tuple[str, ...] = (),
    host: str = "",
    sdk_backend: str = "",
    apps: tuple[str, ...] = (),
    sandbox: dict[str, Any] | None = None,
    runtime: dict[str, Any] | None = None,
) -> Path:
    """在 ``parent`` 下写入一个运行时插件目录（``xadmin.json`` + 可选 ``plugin.py``）。"""

    root = parent / (dirname or package_id)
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
    if host:
        data["host"] = host
    if sdk_backend:
        data["sdk"] = {"backend": sdk_backend}
    if apps:
        data["backend"] = {"apps": list(apps)}
    if sandbox is not None:
        data["sandbox"] = dict(sandbox)
    if runtime is not None:
        data["runtime"] = dict(runtime)
    (root / "xadmin.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    if source is not None:
        (root / "plugin.py").write_text(source, encoding="utf-8")
    return root


def build_plugin_archive(plugin_dir: Path, archive_path: Path, *, sign_key: Path | None = None) -> Path:
    """把插件目录构建成 ``.xadminpkg`` 归档（复用现有确定性构建实现）。"""

    manifest = load_package_manifest(plugin_dir)
    result, problems = build_archive(manifest, sign_key=sign_key)
    assert not problems, problems
    assert result is not None
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    archive_path.write_bytes(result.data)
    return archive_path
