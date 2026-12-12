#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""服务端 gettext 词条同步门禁：源码 ↔ ``locale/*/LC_MESSAGES/django.po``。

守护目标（任一命中即 CI 红，输出可直接执行的修复命令）：

1. **漏译**：源码里的 gettext 字面量在 zh 词条中缺失或译文为空；
2. **陈旧**：词条里存在源码已不再引用的 msgid（该重新生成 ``makemessages`` 了）；
3. **fuzzy**：标记为 fuzzy 的条目不会生效，等同漏译（zh / en 同口径）；
4. **重复**：同一 msgid 出现多次（后者覆盖前者，易漏翻）；
5. **动态文案**：``_()`` 传变量/拼接值——xgettext 无法静态提取，必然漏译
   （应在定义处用 ``gettext_lazy("...")`` 登记字面量）。

只做语义比对（msgid 集合 + 译文状态），**不比对 ``#:`` 位置注释**：源码行号
变动会让位置注释天然漂移，若按 diff 判定，任何无关改动都会误红。因此本门禁
等价于「``makemessages`` 之后是否还会产生语义变化」。

修复：``python manage.py makemessages -l zh -l en --no-obsolete \\
  --ignore='tests/*' --ignore='docs/*' --ignore='ops/*' \\
  --ignore='loadtest/*' --ignore='examples/*'``，补译新条目并清理 fuzzy
（en 为部分翻译目录：空 msgstr 合法，回退英文原文）。

本地复跑：``python scripts/check_i18n_catalog.py``（纯标准库，无需 Django）。
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[1]
CATALOGS = ("zh", "en")

#: 参与扫描的 gettext 调用名（``_`` 为项目惯用别名）
GETTEXT_CALLS = {"_", "gettext", "gettext_lazy", "ngettext", "pgettext", "gettext_noop"}
#: 不参与词条扫描的目录（与 makemessages 的生成口径保持一致）
EXCLUDED_DIRS = {
    ".git",
    ".github",
    ".venv",
    "__pycache__",
    "data",
    "dist",
    "docs",
    "examples",
    "loadtest",
    "media",
    "migrations",
    "node_modules",
    "ops",
    "test-reports",
    "tests",
}

#: 模板里的 ``{% trans '...' %}`` / ``{% translate "..." %}``
TEMPLATE_TRANS = re.compile(r"\{%\s*(?:trans|translate)\s+(['\"])(.+?)\1\s*%\}", re.S)

FIX_HINT = (
    "修复：python manage.py makemessages -l zh -l en --no-obsolete "
    "--ignore='tests/*' --ignore='docs/*' --ignore='ops/*' "
    "--ignore='loadtest/*' --ignore='examples/*'，"
    "补译新条目并清理 fuzzy 后重跑本门禁"
)


class Problem(NamedTuple):
    code: str
    detail: str


def _po_text(raw: str) -> str:
    """去掉 po 字符串外层引号并还原常见转义（多行片段逐段拼接用）。"""
    raw = raw.strip()
    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1]
    return raw.replace('\\"', '"').replace("\\n", "\n")


def iter_po_entries(text: str) -> Iterator[tuple[str, str, bool, bool]]:
    """解析 po 条目 → ``(msgid, msgstr, is_fuzzy, is_obsolete)``。

    只做门禁需要的解析：支持引号续行的多行拼接；``msgid_plural`` / ``msgstr[n]``
    的续行不并入单数 msgid；忽略 msgctxt；``#~`` 废弃条目单独标记。
    """
    for block in re.split(r"\n\s*\n", text):
        lines = block.strip().splitlines()
        if not lines:
            continue
        obsolete = lines[0].startswith("#~")
        fuzzy = any(line.startswith("#,") and "fuzzy" in line for line in lines)
        msgid = msgstr = ""
        mode: str | None = None
        for line in lines:
            if line.startswith("msgid "):
                mode, msgid = "id", _po_text(line[6:])
            elif line.startswith("msgstr "):
                mode, msgstr = "str", _po_text(line[7:])
            elif line.startswith("msgid_plural ") or line.startswith("msgstr["):
                mode = None
            elif line.startswith('"') and mode:
                if mode == "id":
                    msgid += _po_text(line)
                else:
                    msgstr += _po_text(line)
        yield msgid, msgstr, fuzzy, obsolete


def read_entries(path: Path) -> list[tuple[str, str, bool]]:
    """``(msgid, msgstr, fuzzy)`` 列表；跳过废弃条目与头部空 msgid。

    返回列表而非字典：重复 msgid 会被字典覆盖，fuzzy / 空译文检查必须逐条判定。
    """
    return [
        (msgid, msgstr, fuzzy)
        for msgid, msgstr, fuzzy, obsolete in iter_po_entries(path.read_text(encoding="utf-8"))
        if not obsolete and msgid
    ]


def _call_msgid(node: ast.Call) -> tuple[str | None, bool]:
    """取 gettext 调用的 msgid 字面量；返回 ``(msgid, is_dynamic)``。"""
    if not node.args:
        return None, False
    index = 1 if getattr(node.func, "id", None) == "pgettext" and len(node.args) > 1 else 0
    arg = node.args[index]
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value, False
    return None, True


def scan_sources(root: Path = REPO_ROOT) -> tuple[set[str], list[str]]:
    """扫描仓库源码：返回 ``(msgid 集合, 动态调用位置列表)``。"""
    msgids: set[str] = set()
    dynamic: list[str] = []
    for path in root.rglob("*.py"):
        if EXCLUDED_DIRS & set(path.parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            # 只认裸函数名调用：``xx.gettext()`` 是 gettext 翻译对象的方法
            # （如 pycountry 独立词条目录），xgettext 同样不把它当词条来源
            if not isinstance(node.func, ast.Name) or node.func.id not in GETTEXT_CALLS:
                continue
            msgid, is_dynamic = _call_msgid(node)
            if is_dynamic:
                dynamic.append(f"{path.relative_to(root)}:{node.lineno}")
            elif msgid and msgid.strip():
                msgids.add(msgid)
    for path in root.rglob("*.html"):
        if EXCLUDED_DIRS & set(path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        msgids.update(match.group(2) for match in TEMPLATE_TRANS.finditer(text))
    return msgids, dynamic


def collect_problems(root: Path = REPO_ROOT) -> list[Problem]:
    """按上述五类规则收集问题；空列表 = 词条与源码同步。"""
    source, dynamic = scan_sources(root)
    problems: list[Problem] = []

    for lang in CATALOGS:
        path = root / "locale" / lang / "LC_MESSAGES" / "django.po"
        if not path.exists():
            problems.append(Problem("CATALOG_MISSING", f"{path.relative_to(root)} 不存在"))
            continue
        rows = read_entries(path)
        duplicated = _duplicates(rows)
        if duplicated:
            problems.append(Problem("DUPLICATE_MSGID", f"{lang}: {duplicated[:20]}"))
        fuzzy = sorted(msgid for msgid, _msgstr, is_fuzzy in rows if is_fuzzy)
        if fuzzy:
            problems.append(Problem("FUZZY", f"{lang}: {fuzzy[:20]}"))
        stale = sorted({msgid for msgid, _msgstr, _fuzzy in rows} - source)
        if stale:
            problems.append(Problem("STALE_MSGID", f"{lang}: 源码已不再引用，需重新生成词条：{stale[:20]}"))

    zh_path = root / "locale" / "zh" / "LC_MESSAGES" / "django.po"
    if zh_path.exists():
        zh_rows = read_entries(zh_path)
        zh_ids = {msgid for msgid, _msgstr, _fuzzy in zh_rows}
        missing = sorted(source - zh_ids)
        if missing:
            problems.append(Problem("MISSING_MSGID", f"zh 缺词条：{missing[:20]}"))
        empty = sorted(msgid for msgid, msgstr, is_fuzzy in zh_rows if not is_fuzzy and not msgstr.strip())
        if empty:
            problems.append(Problem("EMPTY_TRANSLATION", f"zh 译文为空：{empty[:20]}"))

    if dynamic:
        problems.append(
            Problem(
                "DYNAMIC_GETTEXT",
                f"``_()`` 传了非字面量（xgettext 无法提取，必然漏译）：{dynamic[:20]}",
            )
        )
    return problems


def _duplicates(rows: list[tuple[str, str, bool]]) -> list[str]:
    """同一文件内重复的 msgid（废弃条目不参与）。"""
    seen: dict[str, int] = {}
    for msgid, _msgstr, _fuzzy in rows:
        seen[msgid] = seen.get(msgid, 0) + 1
    return sorted(msgid for msgid, count in seen.items() if count > 1)


def main() -> int:
    problems = collect_problems(REPO_ROOT)
    if not problems:
        source, _dynamic = scan_sources(REPO_ROOT)
        print(f"[i18n-catalog] 词条与源码同步：源码 {len(source)} 个 msgid，zh/en 无缺失、无陈旧、无 fuzzy")
        return 0
    print("[i18n-catalog] 词条需要更新：", file=sys.stderr)
    for problem in problems:
        print(f"  [{problem.code}] {problem.detail}", file=sys.stderr)
    print(FIX_HINT, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
