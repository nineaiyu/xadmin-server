#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Phase 4 旧机制残留门禁（纯本地、无 DB）。

校验四类残留（任一命中退出码 1，逐条打印 相对路径:行号 与原因）：

1. 已删除的旧内核 / 旧命令文件不得复活；
2. 源码 / 测试 / 模板不得 import 已删除模块（或引用已删除的 v1 适配符号）；
3. 仓内不得存在 v1 清单文件（历史回收站 `_delete/`、虚拟环境等排除）；
4. 活跃代码 / 脚本 / 非历史文档不得引用旧命令（历史 `docs/plans/`、`docs/adr/`、
   `CHANGELOG*` 不扫描）；活跃文档不得再指向旧清单文件名或旧入口点组。
5. 若同工作区检出了 `xadmin-docs` 文档站，同步扫描其活跃文档（单仓检出无该目录时跳过）。

用法::

    python scripts/check_legacy_mechanisms.py   # 门禁（CI lint.yml）；违例退出码 1
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
#: 同工作区的文档站目录名（与 xadmin-server 平级；单仓检出时不存在，跳过）
DOCS_SITE_DIRNAME = "xadmin-docs"

#: 已删除的旧机制文件（相对仓库根）
DELETED_FILES = (
    "packages/xadmin-common/common/core/plugin_manifest.py",
    "packages/xadmin-common/common/core/package/legacy.py",
    "packages/xadmin-common/common/core/package/builtin.py",
    "packages/xadmin-common/common/core/modules/catalog.py",
    "packages/xadmin-common/common/core/modules/legacy.py",
    "packages/xadmin-common/common/core/capability.py",
    "packages/xadmin-devtools/devtools/management/commands/plugin_create.py",
    "packages/xadmin-devtools/devtools/management/commands/plugin_install.py",
    "packages/xadmin-devtools/devtools/management/commands/plugin_list.py",
    "system/management/commands/modules.py",
)
#: 已删除模块（import 扫描）
DELETED_MODULES = (
    "common.core.plugin_manifest",
    "common.core.package.legacy",
    "common.core.package.builtin",
    "common.core.modules.catalog",
    "common.core.modules.legacy",
    "common.core.capability",
    "devtools.management.commands.plugin_create",
    "devtools.management.commands.plugin_install",
    "devtools.management.commands.plugin_list",
)
#: 已删除的 v1 适配符号（源码文本扫描）
DELETED_SYMBOLS = (
    "v2_to_plugin_manifest",
    "locate_plugin_manifest",
    "validate_installed_plugins",
    "render_modules_source",
    "CapabilityRecord",
    "register_capability",
    "register_builtin_capability",
    "unregister_capability",
    "get_capability",
    "get_capability_record",
    "list_capabilities",
    "reset_capabilities",
    "capability_record_of_contribution",
    "provide_capability",
    "CAPABILITY_REGISTER",
)
#: 旧命令引用（所有活跃文本扫描；限定命令调用语境，避免误伤新的 xadmin_cli 服务模块名）
OLD_COMMAND_PATTERNS = (
    re.compile(r"manage\.py\s+(?:plugin_create|plugin_install|plugin_list)\b"),
    re.compile(r"""call_command\(\s*["']plugin_(?:create|install|list)["']"""),
    re.compile(r"manage\.py\s+modules\b"),
    re.compile(r"""call_command\(\s*["']modules["']"""),
)
#: 活跃文档额外禁止的旧清单 / 旧入口点引用
OLD_DOC_PATTERNS = (
    re.compile(r"(?<![\w.-])plugin\.json\b"),
    re.compile(r"xadmin\.plugins"),
    re.compile(r"\bmodules\.py\b"),
    re.compile(r"\b(?:register|register_builtin|unregister|get|list|reset)_capabilit(?:y|ies)\b"),
    re.compile(r"\bprovide_capability\b"),
    re.compile(r"@capability\b"),
    re.compile(r"common\.core\.capability"),
    re.compile(r"\bcapability\.register\b"),
)
#: 需排除的目录（虚拟环境 / 缓存 / 回收站 / 构建产物）
SKIP_DIRS = {
    ".git",
    ".venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
    "__pycache__",
    "_delete",
    "dist",
    "test-results",
    "playwright-report",
}
#: 文本扫描的扩展名（代码 / 脚本 / 文档 / 配置）
TEXT_SUFFIXES = {".py", ".sh", ".md", ".yml", ".yaml", ".toml", ".tmpl"}
#: 历史文档前缀与文件名（不扫描）
HISTORY_PREFIXES = ("docs/plans/", "docs/adr/")
#: 门禁自身与自测文件（模式字符串所在处，不参与文本扫描）
SELF_FILES = (
    "scripts/check_legacy_mechanisms.py",
    "tests/unit/scripts/test_gate_scripts.py",
)


def _iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        parts = set(path.relative_to(root).parts)
        if parts & SKIP_DIRS:
            continue
        if rel.startswith(HISTORY_PREFIXES) or path.name.startswith("CHANGELOG"):
            continue
        if rel in SELF_FILES:
            continue
        yield rel, path


def _is_doc(rel: str) -> bool:
    return rel.endswith(".md")


def _line_hits(path: Path, patterns) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return hits
    for lineno, line in enumerate(lines, start=1):
        if any(pattern.search(line) for pattern in patterns):
            hits.append((lineno, line.strip()[:120]))
    return hits


def _deleted_file_violations(root: Path) -> list[str]:
    return [f"{rel}: 已删除的旧机制文件仍存在" for rel in DELETED_FILES if (root / rel).exists()]


def _import_violations(rel: str, path: Path) -> list[str]:
    if path.suffix != ".py":
        return []
    text = path.read_text(encoding="utf-8")
    violations: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        has_symbol = any(symbol in line for symbol in DELETED_SYMBOLS)
        has_import = re.match(r"^(?:from|import)\s+", stripped) and any(
            module in stripped for module in DELETED_MODULES
        )
        if has_symbol or has_import:
            violations.append(f"{rel}:{lineno}: 引用已删除模块/符号：{stripped[:120]}")
    return violations


def _legacy_manifest_violations(root: Path) -> list[str]:
    return [
        f"{rel}: 仓内存在 v1 清单文件（统一使用 xadmin.json，schemaVersion 2）"
        for rel, path in _iter_files(root)
        if path.name == "plugin.json"
    ]


def _text_violations(root: Path, prefix: str = "") -> list[str]:
    violations: list[str] = []
    for rel, path in _iter_files(root):
        if path.suffix not in TEXT_SUFFIXES:
            continue
        patterns = list(OLD_COMMAND_PATTERNS)
        if _is_doc(rel):
            patterns.extend(OLD_DOC_PATTERNS)
        for lineno, snippet in _line_hits(path, patterns):
            violations.append(f"{prefix}{rel}:{lineno}: 旧机制引用：{snippet}")
    return violations


def _docs_site_violations(root: Path) -> list[str]:
    """扫描同工作区的文档站；单仓检出（没有 xadmin-docs）时返回空清单。"""

    docs_root = root.parent / DOCS_SITE_DIRNAME
    if not docs_root.is_dir():
        return []
    return _text_violations(docs_root, prefix=f"../{DOCS_SITE_DIRNAME}/")


def scan(root: Path) -> list[str]:
    """扫描仓库树并返回违例清单（相对路径 + 原因；空清单 = 通过）。"""

    violations: list[str] = []
    violations.extend(_deleted_file_violations(root))
    violations.extend(_legacy_manifest_violations(root))
    for rel, path in _iter_files(root):
        violations.extend(_import_violations(rel, path))
    violations.extend(_text_violations(root))
    violations.extend(_docs_site_violations(root))
    return sorted(dict.fromkeys(violations))


def main(argv: list[str] | None = None) -> int:
    root = REPO_ROOT
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 2 and argv[0] == "--root":
        root = Path(argv[1]).resolve()
    violations = scan(root)
    if violations:
        print(f"[check_legacy_mechanisms] 发现 {len(violations)} 处旧机制残留：")
        for item in violations:
            print(f"  - {item}")
        return 1
    print("[check_legacy_mechanisms] 通过：无旧机制残留")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
