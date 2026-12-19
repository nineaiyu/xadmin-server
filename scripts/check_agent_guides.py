#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AGENTS 指南的体量、路由与链接一致性门禁。

AGENTS.md 是会话级常驻入口，应只承载工作区事实、任务路由与硬红线；详细命令、
施工步骤和发布矩阵留在 docs/ 与按需加载的 skill 中。本门禁防止三件事回涨或漂移：
体量超预算、根入口漏掉 skill / 子仓、相对链接失效或发布事实卡缺席。

用法::

    python scripts/check_agent_guides.py
    python scripts/check_agent_guides.py --root xadmin-server

单仓检出（只有 xadmin-server）时跳过不存在的工作区根与兄弟仓，仍校验本仓指南。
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

#: 常驻入口的预算：根最多 100 行 / 8 KiB，每仓最多 80 行 / 8 KiB，六份合计 40 KiB。
MAX_ROOT_LINES = 100
MAX_ROOT_BYTES = 8 * 1024
MAX_REPO_LINES = 80
MAX_REPO_BYTES = 8 * 1024
MAX_TOTAL_BYTES = 40 * 1024

LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
SKILL_REF_RE = re.compile(r"`(xadmin-[a-z0-9-]+)`")
EXTERNAL_PREFIXES = ("http://", "https://", "mailto:", "#")

COMMON_REQUIRED_LINKS = (
    "AGENTS.md",
    "xadmin-server/docs/ai-dev-playbook.md",
    "xadmin-server/.agents/skills/README.md",
    "xadmin-server/docs/ci-gates.md",
    "xadmin-server/docs/ops/release-channels.md",
)

ROOT_REQUIRED_LINKS = (
    *(f"{repo}/AGENTS.md" for repo in WORKSPACE_REPOS),
    "xadmin-server/.agents/skills/README.md",
    "xadmin-server/docs/ai-dev-playbook.md",
    "xadmin-server/docs/ci-gates.md",
    "xadmin-server/docs/ops/release-channels.md",
    "xadmin-server/docs/ops/workspace-health.md",
)
ROOT_REQUIRED_TERMS = ("任务路由", "硬红线", "不换假绿", "_delete/")

REPO_REQUIRED_LINKS = {
    "xadmin-server": (*COMMON_REQUIRED_LINKS, "xadmin-server/docs/README.md"),
    "xadmin-client": (*COMMON_REQUIRED_LINKS, "xadmin-client/docs/README.md", "xadmin-client/e2e/README.md"),
    "xadmin-installer": (*COMMON_REQUIRED_LINKS, "xadmin-server/docs/ops/release-checklist.md"),
    "xadmin-web": (*COMMON_REQUIRED_LINKS, "xadmin-installer/AGENTS.md"),
    "xadmin-docs": (*COMMON_REQUIRED_LINKS, "xadmin-server/docs/README.md"),
}
REPO_REQUIRED_TERMS = {
    "xadmin-server": ("发布通道事实卡", "权限点", "SearchFieldsAction"),
    "xadmin-client": ("发布通道事实卡", "RePlusPage", "addDialog", "E2E"),
    "xadmin-installer": ("发布通道事实卡", "shellcheck", "set -u"),
    "xadmin-web": ("发布通道事实卡", "CSP", "/web/health/"),
    "xadmin-docs": ("发布通道事实卡", "VitePress", "check_doc_facts"),
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _labels(workspace: Path, path: Path) -> str:
    return path.relative_to(workspace).as_posix()


def _collect_links(
    guide: Path,
    text: str,
    workspace: Path,
    errors: list[str],
    single_repo_root: Path | None = None,
) -> set[Path]:
    """解析 Markdown 相对链接，校验目标存在且没有逃出工作区。"""
    targets: set[Path] = set()
    label = _labels(workspace, guide)
    for match in LINK_RE.finditer(text):
        raw = match.group(1).strip()
        if raw.startswith(EXTERNAL_PREFIXES):
            continue
        path_part = raw.split("#", 1)[0].strip()
        if not path_part:
            continue
        candidate = (guide.parent / path_part).resolve()
        targets.add(candidate)
        if not candidate.exists():
            if single_repo_root is not None and not candidate.is_relative_to(single_repo_root):
                continue
            errors.append(f"{label}: 相对链接不可达：{raw}")
            continue
        try:
            candidate.relative_to(workspace.resolve())
        except ValueError:
            errors.append(f"{label}: 相对链接逃出工作区：{raw}")
    return targets


def _check_budget(path: Path, text: str, *, max_lines: int, max_bytes: int, errors: list[str]) -> None:
    label = path.as_posix()
    line_count = len(text.splitlines())
    byte_count = len(text.encode("utf-8"))
    if line_count > max_lines:
        errors.append(f"{label}: {line_count} 行，超过预算 {max_lines} 行；长内容请下沉到 docs / skill")
    if byte_count > max_bytes:
        errors.append(f"{label}: {byte_count} 字节，超过预算 {max_bytes} 字节；长内容请下沉到 docs / skill")


def _check_guide(
    guide: Path,
    workspace: Path,
    *,
    required_links: tuple[str, ...],
    required_terms: tuple[str, ...],
    max_lines: int,
    max_bytes: int,
    errors: list[str],
    single_repo_root: Path | None = None,
) -> None:
    if not guide.is_file():
        errors.append(f"缺少 AGENTS 指南：{_labels(workspace, guide)}")
        return
    try:
        text = _read(guide)
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"{_labels(workspace, guide)}: 无法读取：{exc}")
        return

    _check_budget(guide, text, max_lines=max_lines, max_bytes=max_bytes, errors=errors)
    label = _labels(workspace, guide)
    for term in required_terms:
        if term not in text:
            errors.append(f"{label}: 缺少必需内容 {term!r}")
    targets = _collect_links(guide, text, workspace, errors, single_repo_root)
    for rel in required_links:
        required = (workspace / rel).resolve()
        if single_repo_root is not None and not required.is_relative_to(single_repo_root):
            continue
        if required not in targets:
            errors.append(f"{label}: 缺少指向 {rel} 的链接")


def _check_skill_routes(root: Path, guide_text: str, errors: list[str]) -> None:
    """根入口必须能路由到每个规范 skill，避免新增 skill 后仍靠猜。"""
    skills_dir = root / ".agents/skills"
    if not skills_dir.is_dir():
        return
    routed = set(SKILL_REF_RE.findall(guide_text))
    for skill_dir in sorted(path for path in skills_dir.iterdir() if path.is_dir()):
        if (skill_dir / "SKILL.md").is_file() and skill_dir.name not in routed:
            errors.append(f"AGENTS.md: 未在根入口路由 skill {skill_dir.name!r}（需要反引号名称）")


def _check_workspace_root(root: Path, workspace: Path, errors: list[str]) -> int:
    """校验工作区根与所有已检出的兄弟仓，返回已校验指南字节数。"""
    total_bytes = 0
    root_guide = workspace / "AGENTS.md"
    single_repo_root = None if root_guide.is_file() else root
    if root_guide.is_file():
        text = _read(root_guide)
        _check_budget(
            Path("AGENTS.md"),
            text,
            max_lines=MAX_ROOT_LINES,
            max_bytes=MAX_ROOT_BYTES,
            errors=errors,
        )
        _check_guide(
            root_guide,
            workspace,
            required_links=ROOT_REQUIRED_LINKS,
            required_terms=ROOT_REQUIRED_TERMS,
            max_lines=MAX_ROOT_LINES,
            max_bytes=MAX_ROOT_BYTES,
            errors=errors,
            single_repo_root=single_repo_root,
        )
        _check_skill_routes(root, text, errors)
        total_bytes += len(text.encode("utf-8"))

    for repo in WORKSPACE_REPOS:
        repo_root = root if repo == "xadmin-server" else workspace / repo
        if not repo_root.is_dir():
            continue
        guide = repo_root / "AGENTS.md"
        if guide.is_file():
            total_bytes += len(_read(guide).encode("utf-8"))
        _check_guide(
            guide,
            workspace,
            required_links=REPO_REQUIRED_LINKS[repo],
            required_terms=REPO_REQUIRED_TERMS[repo],
            max_lines=MAX_REPO_LINES,
            max_bytes=MAX_REPO_BYTES,
            single_repo_root=single_repo_root,
            errors=errors,
        )

    complete = all((workspace / repo / "AGENTS.md").is_file() for repo in WORKSPACE_REPOS)
    if complete and total_bytes > MAX_TOTAL_BYTES:
        errors.append(
            f"六份 AGENTS 合计 {total_bytes} 字节，超过预算 {MAX_TOTAL_BYTES} 字节；请把长内容下沉到 docs / skill"
        )
    return total_bytes


def _workspace_repos(workspace: Path) -> tuple[list[str], list[str]]:
    present = [name for name in WORKSPACE_REPOS if (workspace / name).is_dir()]
    missing = [name for name in WORKSPACE_REPOS if name not in present]
    return present, missing


def check(root: Path) -> list[str]:
    """校验指定 xadmin-server 仓库根及其可发现的工作区兄弟仓。"""
    root = root.resolve()
    workspace = root.parent
    errors: list[str] = []
    if not (root / "AGENTS.md").is_file():
        errors.append("缺少 xadmin-server/AGENTS.md")
    _check_workspace_root(root, workspace, errors)
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 AGENTS 指南的体量、路由与链接")
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="xadmin-server 仓库根（默认脚本所在仓库）",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    workspace = root.parent
    present, missing = _workspace_repos(workspace)
    errors = check(root)
    if errors:
        print(f"[agent-guides] 失败：{len(errors)} 项")
        for error in errors:
            print(f"  - {error}")
        return 1
    included = len(present) + (1 if (workspace / "AGENTS.md").is_file() else 0)
    if missing:
        print(f"[agent-guides] 单仓检出，跳过未检出的兄弟仓：{', '.join(missing)}")
    print(f"[agent-guides] 通过：{included} 份指南符合体量、路由与链接约定")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
