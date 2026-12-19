#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""发布通道矩阵的唯一性与防遗漏门禁。

``docs/ops/release-channels.md`` 是全部对外发布通道的唯一明细矩阵：平台镜像、
installer / docs 交付物、PyPI 与 npm 独立包、基础镜像与镜像同步都必须在这里登记。
本脚本从 workflow 文件名和发布动作标记识别发布型 workflow，再从真实源码提取
tag 前缀，避免新增或改名通道后只改实现、不改矩阵。

用法::

    python scripts/check_release_channels.py
    python scripts/check_release_channels.py --root xadmin-server

工作区五仓齐全时校验全部事实卡与 workflow；单仓检出（只有 xadmin-server）时
自动跳过缺失兄弟仓的部分，仍校验本仓 workflow、PyPI 前缀、skills 与文档接线。
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_REPOS = (
    "xadmin-server",
    "xadmin-client",
    "xadmin-installer",
    "xadmin-web",
    "xadmin-docs",
)
RELEASE_SKILLS = (
    "xadmin-release",
    "xadmin-pypi-release",
    "xadmin-npm-release",
    "xadmin-installer-release",
)
RELEASE_WORKFLOW_NAME_RE = re.compile(r"(?:publish|release|build-(?:base-)?image|sync-(?:base-)?image)", re.IGNORECASE)
RELEASE_WORKFLOW_MARKERS = (
    "docker/build-push-action",
    "softprops/action-gh-release",
    "release-drafter/release-drafter",
    "uv publish",
    "npm publish",
    "pnpm publish",
    "image-syncer",
    "twine upload",
    "docker push",
    "gh release upload",
)
WORKFLOW_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])"
    r"(?P<path>xadmin-(?:server|client|installer|web|docs)/\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml)"
)
PYPI_PREFIX_BLOCK_RE = re.compile(r"TAG_PREFIXES\s*=\s*\{(?P<body>.*?)\n\}", re.DOTALL)
NPM_PREFIX_BLOCK_RE = re.compile(
    r"RELEASE_TAG_PREFIX_BY_PACKAGE\s*=\s*Object\.freeze\(\{(?P<body>.*?)\}\)",
    re.DOTALL,
)
STRING_PAIR_RE = re.compile(r"""(?P<key>["'](?:[^"']+)["'])\s*:\s*(?P<value>["'][^"']+["'])""")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _string_pairs(block: str) -> dict[str, str]:
    """从简单的 JS / Python 字面量对象体中读出字符串键值表。"""
    pairs: dict[str, str] = {}
    for match in STRING_PAIR_RE.finditer(block):
        key = match.group("key")[1:-1]
        value = match.group("value")[1:-1]
        pairs[key] = value
    return pairs


def read_pypi_prefixes(root: Path) -> dict[str, str]:
    path = root / "scripts/release_pypi_tags.py"
    if not path.is_file():
        return {}
    match = PYPI_PREFIX_BLOCK_RE.search(_read(path))
    return _string_pairs(match.group("body")) if match else {}


def read_npm_prefixes(workspace: Path) -> dict[str, str]:
    path = workspace / "xadmin-client/scripts/lib/publish-policy.mjs"
    if not path.is_file():
        return {}
    match = NPM_PREFIX_BLOCK_RE.search(_read(path))
    return _string_pairs(match.group("body")) if match else {}


def collect_workflows(workspace: Path, repos: list[str]) -> tuple[set[str], set[str]]:
    """返回所有 workflow 与发布型 workflow 的仓库相对路径。"""
    all_paths: set[str] = set()
    release_paths: set[str] = set()
    for repo in repos:
        workflow_dir = workspace / repo / ".github/workflows"
        if not workflow_dir.is_dir():
            continue
        for path in sorted(workflow_dir.iterdir()):
            if not path.is_file() or path.suffix not in {".yml", ".yaml"}:
                continue
            rel = f"{repo}/.github/workflows/{path.name}"
            all_paths.add(rel)
            text = _read(path).lower()
            if RELEASE_WORKFLOW_NAME_RE.search(path.name) or any(marker in text for marker in RELEASE_WORKFLOW_MARKERS):
                release_paths.add(rel)
    return all_paths, release_paths


def documented_workflow_paths(doc_text: str) -> set[str]:
    return {match.group("path") for match in WORKFLOW_PATH_RE.finditer(doc_text)}


def check_workflow_inventory(workspace: Path, repos: list[str], doc_text: str, errors: list[str]) -> None:
    all_paths, release_paths = collect_workflows(workspace, repos)
    documented = documented_workflow_paths(doc_text)
    for path in sorted(release_paths - documented):
        errors.append(f"发布型 workflow 未登记到 release-channels.md：{path}")
    for path in sorted(documented):
        repo = path.split("/", 1)[0]
        if repo in repos and path not in all_paths:
            errors.append(f"release-channels.md 引用了不存在的 workflow：{path}")


def check_tag_prefixes(workspace: Path, repos: list[str], doc_text: str, errors: list[str]) -> None:
    py_prefixes = read_pypi_prefixes(workspace / "xadmin-server")
    if not py_prefixes:
        errors.append("无法从 scripts/release_pypi_tags.py 读取 PyPI tag 前缀映射")
    for package, prefix in sorted(py_prefixes.items()):
        if package not in doc_text or prefix not in doc_text:
            errors.append(f"PyPI 通道未在 release-channels.md 登记：{package} → {prefix}")
    if "xadmin-client" in repos:
        npm_prefixes = read_npm_prefixes(workspace)
        if not npm_prefixes:
            errors.append("无法从 xadmin-client/scripts/lib/publish-policy.mjs 读取 npm tag 前缀映射")
        for package, prefix in sorted(npm_prefixes.items()):
            if package not in doc_text or prefix not in doc_text:
                errors.append(f"npm 通道未在 release-channels.md 登记：{package} → {prefix}")


def check_release_skills(root: Path, doc_text: str, errors: list[str]) -> None:
    for name in RELEASE_SKILLS:
        skill = root / ".agents/skills" / name / "SKILL.md"
        if not skill.is_file():
            errors.append(f"缺少发布 skill：{skill.relative_to(root)}")
        if name not in doc_text:
            errors.append(f"release-channels.md 未路由发布 skill：{name}")


def check_agent_cards(workspace: Path, repos: list[str], errors: list[str]) -> None:
    for repo in repos:
        path = workspace / repo / "AGENTS.md"
        if not path.is_file():
            errors.append(f"缺少仓库规则文件：{repo}/AGENTS.md")
            continue
        text = _read(path)
        if "发布通道事实卡" not in text:
            errors.append(f"{repo}/AGENTS.md 缺少「发布通道事实卡」")
        if "release-channels.md" not in text:
            errors.append(f"{repo}/AGENTS.md 的发布通道事实卡未链接 release-channels.md")
    root_agents = workspace / "AGENTS.md"
    if root_agents.is_file() and "release-channels.md" not in _read(root_agents):
        errors.append("工作区根 AGENTS.md 未链接 release-channels.md")


def check_registration(root: Path, errors: list[str]) -> None:
    expected = (
        ("docs/README.md", "ops/release-channels.md", "文档索引"),
        ("docs/ci-gates.md", "check_release_channels.py", "门禁索引"),
        (".github/workflows/lint.yml", "check_release_channels.py", "lint workflow"),
    )
    for rel, needle, label in expected:
        path = root / rel
        if not path.is_file():
            errors.append(f"缺少{label}：{rel}")
        elif needle not in _read(path):
            errors.append(f"{label} {rel} 未登记 {needle}")


def check(root: Path) -> list[str]:
    """校验指定 xadmin-server 仓库根及其可发现的工作区兄弟仓。"""
    root = root.resolve()
    workspace = root.parent
    errors: list[str] = []
    doc = root / "docs/ops/release-channels.md"
    if not doc.is_file():
        return [f"缺少发布通道唯一矩阵：{doc}"]
    doc_text = _read(doc)
    repos = [name for name in WORKSPACE_REPOS if (workspace / name).is_dir()]
    check_workflow_inventory(workspace, repos, doc_text, errors)
    check_tag_prefixes(workspace, repos, doc_text, errors)
    check_release_skills(root, doc_text, errors)
    check_agent_cards(workspace, repos, errors)
    check_registration(root, errors)
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 xadmin 发布通道矩阵与 workflow 是否遗漏")
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="xadmin-server 仓库根（默认脚本所在仓库）",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    workspace = root.parent
    repos = [name for name in WORKSPACE_REPOS if (workspace / name).is_dir()]
    missing = [name for name in WORKSPACE_REPOS if name not in repos]
    errors = check(root)
    if errors:
        print(f"[release-channels] 失败：{len(errors)} 项")
        for error in errors:
            print(f"  - {error}")
        return 1
    if missing:
        print(f"[release-channels] 单仓检出，跳过未检出的兄弟仓：{', '.join(missing)}")
    print(
        f"[release-channels] 通过：{len(repos)} 个仓库、{len(RELEASE_SKILLS)} 个发布 skill 与全部发布型 workflow 已登记"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
