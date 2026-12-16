#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包卸载的 ``config.yml`` 读写：计算并从 ``XADMIN_APPS`` 移除 app 项（保留其它配置与注释）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from django.conf import settings

CONFIG_NAMES = ("config.yml", "config.yaml")
XADMIN_APPS_KEY = "XADMIN_APPS"
_KEY_RE = re.compile(rf"^{XADMIN_APPS_KEY}:(?P<inline>.*)$", re.MULTILINE)
_INLINE_LIST_RE = re.compile(r"^(?P<items>\[[^\]]*\])(?P<tail>.*)$")
_BLOCK_ITEM_RE = re.compile(r"^\s*-\s+(?P<value>.*?)(?P<comment>\s+#.*)?$")


class ConfigError(ValueError):
    """配置读取 / 编辑失败（调用方统一转 ``XADM-PKG-001``）。"""


def find_default_config() -> Path | None:
    """宿主用户配置（config.yml 优先于 config.yaml；缺失返回 None）。"""

    root = Path(str(settings.PROJECT_DIR))
    for name in CONFIG_NAMES:
        candidate = root / name
        if candidate.is_file():
            return candidate
    return None


def matches_app(entry: str, labels: set[str]) -> bool:
    """配置项是否命中包 app：支持 ``demo`` 与 ``demo.apps.DemoConfig``（按点号首段）。"""

    text = entry.strip()
    if not text:
        return False
    return text in labels or text.split(".", 1)[0] in labels


def normalize_apps(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    raise ConfigError(f"{XADMIN_APPS_KEY} 不是列表形态，请手工修正后重试")


def read_config(path: Path) -> tuple[str, dict[str, Any], list[str]]:
    """读取 YAML 配置，返回（原文、解析字典、当前 ``XADMIN_APPS`` 列表）。"""

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件：{exc}") from exc
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"配置文件无法按 YAML 解析：{exc}") from exc
    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        raise ConfigError("配置文件顶层不是映射，无法安全编辑")
    return text, parsed, normalize_apps(parsed.get(XADMIN_APPS_KEY))


def _strip_quotes(value: str) -> str:
    return value.strip().strip("\"'")


def _remove_scalar_inline(text: str, match: re.Match[str], labels: set[str]) -> str:
    raw_inline = match.group("inline")
    leading = raw_inline[: len(raw_inline) - len(raw_inline.lstrip())]
    value_part, sep, comment = raw_inline.strip().partition("#")
    if not matches_app(_strip_quotes(value_part), labels):
        return text
    tail = f" #{comment}".rstrip() if sep else ""
    return text[: match.start("inline")] + f"{leading}[]{tail}" + text[match.end("inline") :]


def _remove_inline_list(text: str, match: re.Match[str], labels: set[str]) -> str:
    raw_inline = match.group("inline")
    leading = raw_inline[: len(raw_inline) - len(raw_inline.lstrip())]
    inline_match = _INLINE_LIST_RE.match(raw_inline.strip())
    if inline_match is None:
        return _remove_scalar_inline(text, match, labels)
    tokens = [token.strip() for token in inline_match.group("items")[1:-1].split(",") if token.strip()]
    kept = [token for token in tokens if not matches_app(_strip_quotes(token), labels)]
    new_inline = f"{leading}[{', '.join(kept)}]{inline_match.group('tail')}"
    return text[: match.start("inline")] + new_inline + text[match.end("inline") :]


def _remove_block_items(text: str, match: re.Match[str], labels: set[str]) -> str:
    lines = text.splitlines(keepends=True)
    key_index = text.count("\n", 0, match.start())
    new_lines = list(lines[: key_index + 1])
    removed_any = False
    kept_items = 0
    index = key_index + 1
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            new_lines.append(line)
            index += 1
            continue
        item_match = _BLOCK_ITEM_RE.match(line)
        if item_match is None:
            break
        if matches_app(_strip_quotes(item_match.group("value")), labels):
            removed_any = True
        else:
            new_lines.append(line)
            kept_items += 1
        index += 1
    new_lines.extend(lines[index:])
    if removed_any and kept_items == 0:
        key_line = new_lines[key_index]
        suffix = key_line.split(":", 1)[1].strip()
        comment = f" {suffix}" if suffix.startswith("#") else ""
        new_lines[key_index] = f"{XADMIN_APPS_KEY}: []{comment}\n"
    return "".join(new_lines)


def _remove_apps_from_text(text: str, labels: set[str]) -> str:
    match = _KEY_RE.search(text)
    if match is None:
        return text
    inline = match.group("inline").strip()
    if not inline:
        return _remove_block_items(text, match, labels)
    if inline.startswith("["):
        return _remove_inline_list(text, match, labels)
    return _remove_scalar_inline(text, match, labels)


def write_removed_config(
    path: Path,
    original: str,
    data: dict[str, Any],
    labels: set[str],
    expected_remaining: list[str],
) -> None:
    """文本级移除 ``XADMIN_APPS`` 中命中 ``labels`` 的项；写前用 YAML 复验并保留其它配置。"""

    updated = _remove_apps_from_text(original, labels)
    try:
        parsed = yaml.safe_load(updated)
    except yaml.YAMLError as exc:
        raise ConfigError(f"移除后配置无法按 YAML 解析（已放弃修改）：{exc}") from exc
    if not isinstance(parsed, dict) or normalize_apps(parsed.get(XADMIN_APPS_KEY)) != expected_remaining:
        raise ConfigError("移除 XADMIN_APPS 项后复验失败（已放弃修改）")
    expected_other = {key: value for key, value in data.items() if key != XADMIN_APPS_KEY}
    actual_other = {key: value for key, value in parsed.items() if key != XADMIN_APPS_KEY}
    if actual_other != expected_other:
        raise ConfigError("移除 XADMIN_APPS 项会改动其它配置（已放弃修改）")
    try:
        path.write_text(updated, encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"写入配置文件失败：{exc}") from exc
