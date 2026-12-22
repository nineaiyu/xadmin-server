#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""代码生成器：插件模式路径解析（``--plugin`` / ``--plugin-path``）。

插件模式下产物落点从宿主仓库改为插件分发形态（见 docs/guide/plugin-development.md §八）：

- 后端四件套写进插件包目录（``models.py`` 同级），不写宿主 ``<app>/``；
- 前端页面写进 ``<client>/src/extensions/<frontend>/<model>/``，不写 ``src/views/``；
- 菜单种子写进插件 ``seeds/``（按主键合并已有条目）。

插件根解析优先用内核 v2 清单定位 ``common.core.package.v2_manifest_path``
（``xadmin.json`` 与 ``apps.py`` 同级）。
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.apps import apps
from django.core.management.base import CommandError

from common.core.package import MANIFEST_FILENAME, v2_manifest_path


@dataclass(frozen=True)
class PluginTarget:
    """插件产物根：``root`` 含 xadmin.json，``app_dir`` 是插件包目录。"""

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
        manifest = _load_manifest_in_dir(base)
        default_name = plugin_id or base.name
    else:
        manifest_path = v2_manifest_path(plugin_id)
        if manifest_path is None:
            raise CommandError(
                f"未找到插件 {plugin_id!r} 的 {MANIFEST_FILENAME}：请确认插件已安装并装配进 XADMIN_APPS，"
                "或改用 --plugin-path 直接指定插件根目录"
            )
        base = manifest_path.parent
        manifest = load_manifest(manifest_path)
        default_name = plugin_id
    root, app_dir = _root_and_app_dir(base, app_label)
    frontend = _frontend_name(manifest, str(manifest.get("id") or default_name))
    _validate_frontend(frontend)
    return PluginTarget(root=root, app_dir=app_dir, frontend=frontend, manifest=manifest)


def plugin_target_for_app(app_label: str) -> Path | None:
    """检测模型所属应用是否为插件布局：清单 ``kind=third-party`` 或声明 ``frontend.extensions``.

    返回应用目录（可直接作为 ``plugin_path`` 传给 :func:`resolve_plugin`）；普通宿主应用、
    应用不存在或清单不可解析时返回 ``None``（按宿主布局处理，不阻断生成）。
    """

    try:
        app_path = Path(apps.get_app_config(app_label).path).resolve()
    except LookupError:
        return None
    manifest_path = app_path / MANIFEST_FILENAME
    if not manifest_path.is_file():
        return None
    try:
        manifest = load_manifest(manifest_path)
    except CommandError:
        return None
    if not manifest:
        return None
    frontend = manifest.get("frontend")
    extensions = frontend.get("extensions") if isinstance(frontend, dict) else None
    if str(manifest.get("kind") or "") == "third-party" or bool(extensions):
        return app_path
    return None


def load_manifest(path: Path) -> dict[str, Any]:
    """包清单（缺失按空清单处理：``--plugin-path`` 允许先建目录后补清单）。"""

    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommandError(f"插件清单无法解析，请先修复：{path}（{exc}）") from exc
    return data if isinstance(data, dict) else {}


def _load_manifest_in_dir(directory: Path) -> dict[str, Any]:
    direct = directory / MANIFEST_FILENAME
    if direct.is_file():
        return load_manifest(direct)
    nested = sorted(directory.glob(f"*/{MANIFEST_FILENAME}"))
    if len(nested) == 1:
        return load_manifest(nested[0])
    if len(nested) > 1:
        names = "、".join(item.parent.name for item in nested)
        raise CommandError(
            f"插件目录存在多个 {MANIFEST_FILENAME}：{directory}（候选：{names}），请传入包目录或清单文件"
        )
    return {}


def kebab_case(text: str) -> str:
    """插件 id → 前端扩展目录名（下划线 / 驼峰分隔符统一为连字符）。"""

    return re.sub(r"[^0-9A-Za-z]+", "-", text).strip("-").lower()


def _root_and_app_dir(base: Path, app_label: str) -> tuple[Path, Path]:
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
