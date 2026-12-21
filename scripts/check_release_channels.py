#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""发布通道矩阵的唯一性与防遗漏门禁。

``docs/ops/release-channels.md`` 是全部对外发布通道的唯一明细矩阵：平台镜像、
installer / docs 交付物、PyPI 与 npm 独立包、基础镜像与镜像同步都必须在这里登记。
本脚本从 workflow 文件名和发布动作标记识别发布型 workflow，解析
``release-channels.md`` 通道总表（包 / tag 前缀 / workflow 文件 / 发布 skill / 仓目录），
核对 workflow 在对应仓目录真实存在、tag 前缀与源码常量一致、发布 skill 存在且链接矩阵，
并校验自建 PyPI / npm 仓库目的地与凭据名称已登记，避免新增或改名通道后只改实现、不改矩阵。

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
from typing import Any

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
MATRIX_PACKAGE_CELL_RE = re.compile(r"^(?P<kind>PyPI|npm)\s+`(?P<package>[^`]+)`$")
MATRIX_TAG_PREFIX_RE = re.compile(r"`(?P<prefix>[A-Za-z0-9@._/-]+-v)X\.Y\.Z`")
CHANNEL_SKILL_BY_KIND = {"PyPI": "xadmin-pypi-release", "npm": "xadmin-npm-release"}
SELF_HOSTED_REGISTRY_DOC = "self-hosted-registry.md"
SELF_HOSTED_NPM_CREDENTIALS = ("XADMIN_NPM_REGISTRY_URL", "XADMIN_NPM_PUBLISH_TOKEN")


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


def parse_matrix_rows(doc_text: str) -> list[dict[str, Any]]:
    """解析通道总表的 PyPI / npm 行：包名、tag 前缀、workflow 文件、发布 skill 与仓目录。"""

    rows: list[dict[str, Any]] = []
    for line in doc_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 4:
            continue
        matched = MATRIX_PACKAGE_CELL_RE.match(cells[0])
        if not matched:
            continue
        kind = matched.group("kind")
        package = matched.group("package").strip()
        tag_match = MATRIX_TAG_PREFIX_RE.search(cells[2])
        workflows = tuple(match.group("path") for match in WORKFLOW_PATH_RE.finditer(cells[3]))
        rows.append(
            {
                "kind": kind,
                "package": package,
                "tag_prefix": tag_match.group("prefix") if tag_match else "",
                "workflows": workflows,
                "skill": CHANNEL_SKILL_BY_KIND[kind],
                "repo_dirs": tuple(dict.fromkeys(path.split("/", 1)[0] for path in workflows)),
            }
        )
    return rows


def check_matrix_rows(workspace: Path, root: Path, repos: list[str], doc_text: str, errors: list[str]) -> None:
    """矩阵表逐行核对：源码 tag 前缀一致、workflow 在对应仓目录真实存在、发布 skill 存在。"""

    rows = parse_matrix_rows(doc_text)
    if not rows:
        errors.append("release-channels.md 矩阵表缺少 PyPI / npm 通道行（无法核对 tag 前缀与 workflow）")
        return
    py_prefixes = read_pypi_prefixes(root)
    npm_prefixes = read_npm_prefixes(workspace) if "xadmin-client" in repos else {}
    seen: set[tuple[str, str]] = set()
    for row in rows:
        kind = str(row["kind"])
        package = str(row["package"])
        key = (kind, package)
        if key in seen:
            errors.append(f"release-channels.md 矩阵表重复登记通道：{kind} {package}")
            continue
        seen.add(key)
        prefix_map = py_prefixes if kind == "PyPI" else npm_prefixes
        source_prefix = prefix_map.get(package)
        if source_prefix is None and not (kind == "npm" and "xadmin-client" not in repos):
            errors.append(f"{kind} 通道未在源码 tag 前缀常量登记：{package}")
        tag_prefix = str(row["tag_prefix"])
        if not tag_prefix:
            errors.append(f"矩阵行无法解析 tag 前缀（期望 `<prefix>vX.Y.Z`）：{package}")
        elif source_prefix is not None and tag_prefix != source_prefix:
            errors.append(f"{kind} tag 前缀不一致：{package} 矩阵 {tag_prefix!r} ≠ 源码 {source_prefix!r}")
        workflows = tuple(str(path) for path in row["workflows"])
        if not workflows:
            errors.append(f"矩阵行缺少 workflow 文件：{package}")
        for path in workflows:
            repo = path.split("/", 1)[0]
            if repo not in WORKSPACE_REPOS:
                errors.append(f"矩阵行 workflow 路径不在任何登记仓库：{path}（{package}）")
                continue
            if repo not in repos:
                continue  # 单仓检出：跳过未检出的兄弟仓
            if not (workspace / path).is_file():
                errors.append(f"矩阵行 workflow 文件不存在：{path}（{package}）")
        skill = root / ".agents/skills" / str(row["skill"]) / "SKILL.md"
        if not skill.is_file():
            errors.append(f"{package} 缺少发布 skill：{skill.relative_to(root)}")
    for package, prefix in sorted(py_prefixes.items()):
        if ("PyPI", package) not in seen:
            errors.append(f"PyPI 通道未在 release-channels.md 矩阵表登记：{package} → {prefix}")
    for package, prefix in sorted(npm_prefixes.items()):
        if ("npm", package) not in seen:
            errors.append(f"npm 通道未在 release-channels.md 矩阵表登记：{package} → {prefix}")


def check_tag_prefixes(workspace: Path, repos: list[str], errors: list[str]) -> None:
    """tag 前缀事实源必须可读（矩阵行级一致性由 check_matrix_rows 校验）。"""

    if not read_pypi_prefixes(workspace / "xadmin-server"):
        errors.append("无法从 scripts/release_pypi_tags.py 读取 PyPI tag 前缀映射")
    if "xadmin-client" in repos and not read_npm_prefixes(workspace):
        errors.append("无法从 xadmin-client/scripts/lib/publish-policy.mjs 读取 npm tag 前缀映射")


def check_release_skills(root: Path, doc_text: str, errors: list[str]) -> None:
    for name in RELEASE_SKILLS:
        skill = root / ".agents/skills" / name / "SKILL.md"
        if not skill.is_file():
            errors.append(f"缺少发布 skill：{skill.relative_to(root)}")
        elif "release-channels.md" not in _read(skill):
            errors.append(f"发布 skill 未链接矩阵 release-channels.md：{name}")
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


def check_self_hosted_registry(root: Path, doc_text: str, errors: list[str]) -> None:
    """自建 PyPI / npm 仓库作为新增分发目的地必须在矩阵与文档中登记。"""
    registry_doc = root / "docs/ops" / SELF_HOSTED_REGISTRY_DOC
    if not registry_doc.is_file():
        errors.append(f"缺少自建 PyPI/npm 仓库方案文档：docs/ops/{SELF_HOSTED_REGISTRY_DOC}")
    if SELF_HOSTED_REGISTRY_DOC not in doc_text:
        errors.append(f"release-channels.md 未链接自建仓库方案文档 {SELF_HOSTED_REGISTRY_DOC}")
    if "自建" not in doc_text:
        errors.append("release-channels.md 未登记「自建 PyPI / npm 仓库」分发目的地")
    for name in SELF_HOSTED_NPM_CREDENTIALS:
        if name not in doc_text:
            errors.append(f"release-channels.md 未登记自建 npm 凭据名称：{name}")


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
    check_matrix_rows(workspace, root, repos, doc_text, errors)
    check_tag_prefixes(workspace, repos, errors)
    check_release_skills(root, doc_text, errors)
    check_self_hosted_registry(root, doc_text, errors)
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
