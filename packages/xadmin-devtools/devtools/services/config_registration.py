#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""宿主 config.yml 的 ``XADMIN_APPS`` 注册（文本级幂等编辑，纯函数）。

定位：插件安装（``manage.py xadmin package install``）的一步——把清单声明的 app label 写进宿主的
应用清单；未登记的 app 其路由 / 迁移 / 种子都不参与装配（``doctor`` 会告警）。

写入是**文本级幂等编辑**（保留原文件注释与排版），三种键形态分别处理：

- ``XADMIN_APPS: [demo]`` 内联列表 → 追加缺失项（行尾注释保留）；
- ``XADMIN_APPS:``（值为空，或值在后续 ``- item`` 行）→ 键行后插入 ``- item``；
- 无该键（或仅有注释示例）→ 文件末尾追加键块。

安全阀：写入后用 ``yaml.safe_load`` 复验，新增项未出现在结果里即放弃写入并抛
:class:`ConfigRegistrationError`（宁可让调用方退回手工指引，不产生坏配置）。
"""

import re
from pathlib import Path

import yaml

XADMIN_APPS_KEY = "XADMIN_APPS"
# 只匹配行首未注释的键（MULTILINE ^）；`# XADMIN_APPS: [demo]` 这类注释示例不算数
_KEY_RE = re.compile(rf"^{XADMIN_APPS_KEY}:(?P<inline>.*)$", re.MULTILINE)
# 内联列表 + 可能的行尾注释（注释原样保留）
_INLINE_LIST_RE = re.compile(r"^(?P<items>\[[^\]]*\])(?P<tail>.*)$")
_BLOCK_INDENT = "  "


class ConfigRegistrationError(ValueError):
    """配置无法安全编辑（文件缺失 / YAML 不可解析 / 键形态不支持 / 复验失败）。"""


def register_apps(config_path: Path, app_labels: list[str]) -> list[str]:
    """把 ``app_labels`` 幂等写入 ``config_path`` 的 ``XADMIN_APPS``；返回本次新增项。

    已存在的 label 跳过（返回列表里不出现），调用方可据此判定「已注册 / 本次新增」。
    无法安全编辑时抛 :class:`ConfigRegistrationError`（不写文件）。
    """

    path = Path(config_path)
    labels = list(dict.fromkeys(label.strip() for label in app_labels if label and label.strip()))
    if not labels:
        return []
    if not path.is_file():
        raise ConfigRegistrationError(f"配置文件不存在：{path}")

    original = path.read_text(encoding="utf-8")
    parsed = _parse(original, path)
    current = _apps_of(parsed, path)
    added = [label for label in labels if label not in current]
    if not added:
        return []

    updated = _upsert(original, added)
    verified = _apps_of(_parse(updated, path), path)
    if not set(added).issubset(set(verified)):
        raise ConfigRegistrationError(f"写入 {path.name} 后复验失败（已放弃修改）：{', '.join(added)}")

    path.write_text(updated, encoding="utf-8")
    return added


# ---------------------------------------------------------------------- 细节


def _parse(text: str, path: Path) -> dict[str, object]:
    """YAML 解析为字典；不可解析或非映射形态即放弃（不猜测用户意图）。"""

    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigRegistrationError(f"{path.name} 无法按 YAML 解析（{exc}），请手工把 app 加入 XADMIN_APPS") from exc
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ConfigRegistrationError(f"{path.name} 顶层不是映射，请手工把 app 加入 XADMIN_APPS")
    return parsed


def _apps_of(parsed: dict[str, object], path: Path) -> list[str]:
    """读取现有 ``XADMIN_APPS``（标量按单元素列表、None 按空列表）。"""

    current = parsed.get(XADMIN_APPS_KEY)
    if current is None:
        return []
    if isinstance(current, str):
        return [current]
    if isinstance(current, list):
        return [str(item) for item in current]
    raise ConfigRegistrationError(f"{path.name} 的 XADMIN_APPS 不是列表形态，请手工修正后重试")


def _upsert(text: str, added: list[str]) -> str:
    """在配置文本中追加 ``added``；无法安全编辑时抛 :class:`ConfigRegistrationError`。"""

    match = _KEY_RE.search(text)
    if match is None:
        return _append_key(text, added)
    inline = match.group("inline").strip()
    if not inline:
        # 键存在但行内无值：块列表（值在后续 - item 行）或纯空键——键行后插入若干项
        return _insert_after_key(text, match, added)
    inline_match = _INLINE_LIST_RE.match(inline)
    if inline_match is None:
        raise ConfigRegistrationError(f"XADMIN_APPS 非内联列表形态（{inline}），请手工加入 {', '.join(added)}")
    items = [item.strip().strip("\"'") for item in inline_match.group("items")[1:-1].split(",") if item.strip()]
    start, end = match.span("inline")
    merged = f" [{', '.join(items + added)}]{inline_match.group('tail')}"
    return text[:start] + merged + text[end:]


def _insert_after_key(text: str, match: re.Match[str], added: list[str]) -> str:
    """键行后插入 ``- app``（缩进与 config_example.yml 的块列表一致）。"""

    lines = text.splitlines(keepends=True)
    key_index = text.count("\n", 0, match.start())
    new_lines = [f"{_BLOCK_INDENT}- {label}\n" for label in added]
    if not lines[key_index].endswith("\n"):
        lines[key_index] += "\n"
    return "".join(lines[: key_index + 1] + new_lines + lines[key_index + 1 :])


def _append_key(text: str, added: list[str]) -> str:
    """键不存在（或仅注释示例）：文件末尾追加键块。"""

    block = (
        "\n# 二开应用注册（xadmin package install 追加）：参与 makemigrations / migrate / 路由自动注入\n"
        f"{XADMIN_APPS_KEY}:\n" + "".join(f"{_BLOCK_INDENT}- {label}\n" for label in added)
    )
    return text.rstrip("\n") + "\n" + block
