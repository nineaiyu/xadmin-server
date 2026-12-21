#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""源码插件安装的 ``config.yml`` 文本级编辑（保留注释与其余配置）。

支持：``MODULE_ENABLE`` / ``MODULE_DISABLE`` 的增删、``PACKAGE_DISABLE`` 的移出/加入，
以及 ``XADMIN_APPS`` 的移除（复用 ``package_config``）。每次写入前后均用 YAML 复验。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

from .package_config import ConfigError, matches_app, read_config, write_removed_config

CONFIG_NAMES = ("config.yml", "config.yaml")
_XADMIN_APPS_KEY = "XADMIN_APPS"
_KEY_RE_TEMPLATE = r"^{key}:(?P<inline>.*)$"


class PluginConfigError(ValueError):
    """配置无法安全编辑（文件缺失 / YAML 非法 / 形态不支持 / 复验失败）。"""


def find_config(server_dir: Path) -> Path:
    root = Path(server_dir)
    for name in CONFIG_NAMES:
        candidate = root / name
        if candidate.is_file():
            return candidate
    raise PluginConfigError(f"未找到 config.yml（{root}）；请先 cp config_example.yml config.yml")


def _read_yaml(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PluginConfigError(f"无法读取配置文件 {path}：{exc}") from exc
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PluginConfigError(f"配置文件无法按 YAML 解析：{exc}") from exc
    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        raise PluginConfigError("配置文件顶层不是映射，无法安全编辑")
    return text, parsed


def _as_string_list(value: Any, key: str) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    raise PluginConfigError(f"{key} 不是列表形态，请手工修正后重试")


def _replace_list_text(text: str, key: str, desired: list[str]) -> str:
    lines = text.splitlines(keepends=True)
    pattern = re.compile(_KEY_RE_TEMPLATE.format(key=re.escape(key)), re.MULTILINE)
    match = pattern.search(text)
    if match is None:
        if not desired:
            return text
        block = f"\n# 源码插件安装（xadmin plugin install 追加）\n{key}:\n" + "".join(
            f"  - {item}\n" for item in desired
        )
        return text.rstrip("\n") + "\n" + block
    line_index = text.count("\n", 0, match.start())
    key_line = lines[line_index]
    body = key_line.rstrip("\n")
    line_match = re.match(rf"^{re.escape(key)}:(?P<inline>.*)$", body)
    if line_match is None:  # pragma: no cover - 正则同源，防御性分支
        raise PluginConfigError(f"无法解析配置行：{key}")
    inline = line_match.group("inline")
    stripped = inline.strip()
    if stripped.startswith("["):
        close = inline.find("]")
        tail = inline[close + 1 :] if close != -1 else ""
        new_line = f"{key}: [{', '.join(desired)}]{tail}\n"
        return "".join(lines[:line_index] + [new_line] + lines[line_index + 1 :])
    if stripped and not stripped.startswith("#"):
        raise PluginConfigError(f"{key} 不是列表形态（{stripped}），请手工修正后重试")
    # 空行内值 / 块列表：收集后续条目与注释，重建块
    end = line_index + 1
    comments: list[str] = []
    while end < len(lines):
        item_line = lines[end]
        content = item_line.strip()
        if content.startswith("- ") or content == "-":
            end += 1
            continue
        if content.startswith("#"):
            comments.append(item_line)
            end += 1
            continue
        if content == "":
            end += 1
            continue
        break
    if not desired and not stripped:
        key_tail = f" {inline.strip()}" if stripped else ""
        new_key = f"{key}: []{key_tail}\n"
        return "".join(lines[:line_index] + [new_key] + comments + lines[end:])
    if not desired and stripped.startswith("#"):
        return "".join(lines[:line_index] + [key_line] + comments + lines[end:])
    items = [f"  - {item}\n" for item in desired]
    return "".join(lines[:line_index] + [key_line] + comments + items + lines[end:])


def update_list_key(
    config_path: Path,
    key: str,
    *,
    add: list[str] | None = None,
    remove: list[str] | None = None,
) -> dict[str, list[str]]:
    """修改列表型配置键；返回 ``{"before": [...], "after": [...], "added": [...], "removed": [...]}``。"""

    path = Path(config_path)
    text, parsed = _read_yaml(path)
    current = _as_string_list(parsed.get(key), key)
    remove_set = {str(item).strip() for item in (remove or []) if str(item).strip()}
    added_items = list(dict.fromkeys(str(item).strip() for item in (add or []) if str(item).strip()))
    desired = [item for item in current if item not in remove_set]
    for item in added_items:
        if item not in desired:
            desired.append(item)
    if desired == current:
        return {"before": current, "after": current, "added": [], "removed": []}
    updated = _replace_list_text(text, key, desired)
    try:
        new_parsed = yaml.safe_load(updated) or {}
    except yaml.YAMLError as exc:
        raise PluginConfigError(f"修改 {key} 后配置无法按 YAML 解析（已放弃修改）：{exc}") from exc
    if not isinstance(new_parsed, dict):
        raise PluginConfigError(f"修改 {key} 后配置顶层不是映射（已放弃修改）")
    if _as_string_list(new_parsed.get(key), key) != desired:
        raise PluginConfigError(f"修改 {key} 后复验失败（已放弃修改）")
    expected_other = {k: v for k, v in parsed.items() if k != key}
    actual_other = {k: v for k, v in new_parsed.items() if k != key}
    if actual_other != expected_other:
        raise PluginConfigError(f"修改 {key} 会改动其它配置（已放弃修改）")
    path.write_text(updated, encoding="utf-8")
    added = [item for item in desired if item not in current]
    removed = [item for item in current if item not in desired]
    return {"before": current, "after": desired, "added": added, "removed": removed}


def enable_modules(config_path: Path, module_ids: list[str]) -> dict[str, Any]:
    """启用插件模块：移出 ``MODULE_DISABLE``、加入 ``MODULE_ENABLE``。"""

    ids = list(dict.fromkeys(str(item).strip() for item in module_ids if str(item).strip()))
    if not ids:
        return {"enabled": [], "disabled_removed": []}
    disabled_change = update_list_key(config_path, "MODULE_DISABLE", remove=ids)
    enable_change = update_list_key(config_path, "MODULE_ENABLE", add=ids)
    return {
        "enabled": enable_change["added"],
        "already_enabled": [item for item in ids if item not in enable_change["added"]],
        "disabled_removed": disabled_change["removed"],
        "after": enable_change["after"],
    }


def remove_enabled_modules(config_path: Path, module_ids: list[str]) -> list[str]:
    ids = list(dict.fromkeys(str(item).strip() for item in module_ids if str(item).strip()))
    if not ids:
        return []
    change = update_list_key(config_path, "MODULE_ENABLE", remove=ids)
    return change["removed"]


def _profile_ids(profile: str) -> set[str]:
    try:
        from common.core.package.profiles import resolve_package_profile

        return set(resolve_package_profile(profile))
    except Exception:  # noqa: BLE001 非法 profile 交由宿主自身启动校验报错
        return set()


def check_official_package_enableable(config_path: Path, package_id: str) -> None:
    """官方包启用前检查 profile/环境变量是否仍把它列入禁用名单。"""

    _, parsed = _read_yaml(Path(config_path))
    profiles = [str(parsed.get("PACKAGE_PROFILE") or "").strip(), os.environ.get("PACKAGE_PROFILE", "").strip()]
    for profile in profiles:
        if profile and package_id in _profile_ids(profile):
            raise PluginConfigError(
                f"PACKAGE_PROFILE={profile} 会摘除官方包 {package_id}；"
                "请改用显式 PACKAGE_DISABLE（或切换 profile 为 full）后重试"
            )


def enable_official_package(config_path: Path, package_id: str) -> dict[str, Any]:
    """官方源码插件安装：从 ``PACKAGE_DISABLE`` 移出该包（若在名单内）。"""

    check_official_package_enableable(config_path, package_id)
    change = update_list_key(config_path, "PACKAGE_DISABLE", remove=[package_id])
    return {"package_id": package_id, "removed_from_disable": change["removed"]}


def disable_official_package(config_path: Path, package_id: str) -> list[str]:
    change = update_list_key(config_path, "PACKAGE_DISABLE", add=[package_id])
    return change["added"]


def remove_apps(config_path: Path, app_labels: list[str]) -> list[str]:
    """从 ``XADMIN_APPS`` 移除指定 app（复用 package_config 文本级实现）。"""

    labels = {str(item).strip() for item in app_labels if str(item).strip()}
    if not labels:
        return []
    path = Path(config_path)
    try:
        text, data, apps = read_config(path)
    except ConfigError as exc:
        raise PluginConfigError(str(exc)) from exc
    remaining = [item for item in apps if not matches_app(item, labels)]
    if remaining == apps:
        return []
    try:
        write_removed_config(path, text, data, labels, remaining)
    except ConfigError as exc:
        raise PluginConfigError(str(exc)) from exc
    return [item for item in apps if item not in remaining]


__all__ = [
    "PluginConfigError",
    "disable_official_package",
    "enable_modules",
    "enable_official_package",
    "find_config",
    "remove_apps",
    "remove_enabled_modules",
    "update_list_key",
]
