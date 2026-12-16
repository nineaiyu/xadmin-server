#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""代码生成器：插件模式路径解析（``--plugin`` / ``--plugin-path``）。

插件模式下产物落点从宿主仓库改为插件分发形态（见 docs/guide/plugin-development.md §八）：

- 后端四件套写进插件包目录（``models.py`` 同级），不写宿主 ``<app>/``；
- 前端页面写进 ``<client>/src/extensions/<frontend>/<model>/``，不写 ``src/views/``；
- 菜单种子写进插件 ``seeds/``（按主键合并已有条目）。

插件根解析优先用内核清单接口 ``common.core.plugin_manifest.plugin_manifest_path``
（该模块可能尚未提供，缺失时退回「已安装 app 包目录向上找 plugin.json」）。
"""

import importlib
import importlib.util
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.apps import apps
from django.core.management.base import CommandError

MANIFEST_NAME = "plugin.json"


@dataclass(frozen=True)
class PluginTarget:
    """插件产物根：``root`` 含 plugin.json，``app_dir`` 是插件包目录。"""

    root: Path
    app_dir: Path
    frontend: str
    manifest: dict[str, Any] = field(default_factory=dict)


def resolve_plugin(options: dict[str, Any], app_label: str) -> PluginTarget | None:
    """解析插件产物根；非插件模式返回 None（``--plugin-path`` 优先于 ``--plugin``）。"""

    plugin_path = str(options.get("plugin_path") or "").strip()
    plugin_id = str(options.get("plugin") or "").strip()
    if not plugin_path and not plugin_id:
        return None
    if plugin_path:
        base = Path(plugin_path).expanduser()
        if not base.is_dir():
            raise CommandError(f"--plugin-path 目录不存在：{base}")
        manifest = load_manifest(base / MANIFEST_NAME)
        default_name = plugin_id or base.name
    else:
        manifest_path = _manifest_path(plugin_id)
        if manifest_path is None:
            raise CommandError(
                f"未找到插件 {plugin_id!r} 的 {MANIFEST_NAME}：请确认插件已安装并装配进 XADMIN_APPS，"
                "或改用 --plugin-path 直接指定插件根目录"
            )
        base = manifest_path.parent
        manifest = load_manifest(manifest_path)
        default_name = plugin_id
    root, app_dir = _root_and_app_dir(base, app_label)
    frontend = _frontend_name(manifest, str(manifest.get("id") or default_name))
    _validate_frontend(frontend)
    return PluginTarget(root=root, app_dir=app_dir, frontend=frontend, manifest=manifest)


def load_manifest(path: Path) -> dict[str, Any]:
    """插件清单（缺失按空清单处理：``--plugin-path`` 允许先建目录后补清单）。"""

    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommandError(f"插件清单无法解析，请先修复：{path}（{exc}）") from exc
    return data if isinstance(data, dict) else {}


def kebab_case(text: str) -> str:
    """插件 id → 前端扩展目录名（下划线 / 驼峰分隔符统一为连字符）。"""

    return re.sub(r"[^0-9A-Za-z]+", "-", text).strip("-").lower()


def _manifest_path(plugin_id: str) -> Path | None:
    """插件清单路径：内核接口优先，其次按已安装 app 包目录向上找。"""

    return _manifest_via_kernel(plugin_id) or _manifest_beside_app(plugin_id)


def _manifest_via_kernel(plugin_id: str) -> Path | None:
    """内核清单接口（``common.core.plugin_manifest.plugin_manifest_path``）。"""

    try:
        spec = importlib.util.find_spec("common.core.plugin_manifest")
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    resolver = getattr(importlib.import_module("common.core.plugin_manifest"), "plugin_manifest_path", None)
    if not callable(resolver):
        return None
    try:
        path = resolver(plugin_id)
    except (CommandError, KeyError, LookupError, OSError, TypeError, ValueError):
        return None
    return Path(path) if path and Path(path).is_file() else None


def _manifest_beside_app(plugin_id: str) -> Path | None:
    """兜底解析：已安装 app 的包目录或其父目录（插件根）里的 ``plugin.json``。"""

    try:
        app_path = Path(apps.get_app_config(plugin_id).path)
    except LookupError:
        return None
    for candidate in (app_path / MANIFEST_NAME, app_path.parent / MANIFEST_NAME):
        if candidate.is_file():
            return candidate
    return None


def _root_and_app_dir(base: Path, app_label: str) -> tuple[Path, Path]:
    """清单所在目录 → (插件根, 插件包目录)。

    清单既可能在插件根（多 app 插件），也可能与 ``apps.py`` 同级（插件包内）：
    后者按包名 / 已安装 app 路径识别，向前一层取插件根。
    """

    installed = _installed_path(app_label)
    if installed is not None and base == installed:
        return base.parent, base
    direct = base / app_label
    if direct.is_dir():
        return base, direct
    if base.name == app_label and ((base / "models.py").is_file() or (base / "__init__.py").is_file()):
        return base.parent, base
    if installed is not None and base in installed.parents:
        return base, installed
    if base.is_dir():
        packages = sorted(child for child in base.iterdir() if child.is_dir() and (child / "models.py").is_file())
        if len(packages) == 1:
            return base, packages[0]
    return base, direct


def _installed_path(app_label: str) -> Path | None:
    try:
        return Path(apps.get_app_config(app_label).path)
    except LookupError:
        return None


def _frontend_name(manifest: dict[str, Any], fallback: str) -> str:
    """前端扩展目录名：取 manifest 的 ``frontend.extensions``，缺省用插件 id 的 kebab-case。"""

    frontend = manifest.get("frontend")
    value = frontend.get("extensions") if isinstance(frontend, dict) else None
    if isinstance(value, list):
        value = next((item for item in value if isinstance(item, str) and item.strip()), None)
    if isinstance(value, str) and value.strip():
        return value.strip().strip("/")
    return kebab_case(str(manifest.get("id") or fallback))


def _validate_frontend(value: str) -> None:
    """扩展目录名会拼成 ``<client>/src/extensions/<value>/...`` 落盘：拒绝越界片段。"""

    parts = value.replace("\\", "/").split("/")
    if not value or value.startswith(("/", "\\")) or any(part in ("", ".", "..") for part in parts):
        raise CommandError(f"插件清单解析出的前端扩展目录非法：{value!r}（frontend.extensions）")
