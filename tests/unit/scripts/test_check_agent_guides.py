# -*- coding: utf-8 -*-
"""AGENTS 指南门禁（scripts/check_agent_guides.py）的行为测试。"""

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_agent_guides  # noqa: E402

REPOS = check_agent_guides.WORKSPACE_REPOS
SKILLS = ("xadmin-dev", "xadmin-release")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _link(source_dir: Path, workspace: Path, rel: str) -> str:
    target = (workspace / rel).resolve()
    return os.path.relpath(target, source_dir).replace(os.sep, "/")


def _guide(workspace: Path, source_dir: Path, *, required_links: tuple[str, ...], terms: tuple[str, ...]) -> str:
    lines = ["# AGENTS", "", "## 任务路由", f"按需加载 {' '.join(f'`{skill}`' for skill in SKILLS)}。", ""]
    lines += ["## 硬红线", "照规则施工。", ""]
    lines += [f"- {rel}: [{rel}]({_link(source_dir, workspace, rel)})" for rel in required_links]
    lines += ["", *[f"- 术语：{term}" for term in terms], ""]
    return "\n".join(lines)


def _make_workspace(tmp_path: Path, repos: tuple[str, ...] | None = None) -> Path:
    """创建一个够本门禁校验的最小工作区（默认五仓齐全）。"""
    repos = tuple(repos or REPOS)
    workspace = tmp_path
    for repo in repos:
        (workspace / repo).mkdir(parents=True, exist_ok=True)
    for repo in repos:
        for rel in check_agent_guides.REPO_REQUIRED_LINKS[repo]:
            if rel == "AGENTS.md":
                continue
            _write(workspace / rel, "# 文档\n")
        for skill in SKILLS:
            _write(workspace / "xadmin-server/.agents/skills" / skill / "SKILL.md", f"# {skill}\n")
    if len(repos) == len(REPOS):
        for rel in check_agent_guides.ROOT_REQUIRED_LINKS:
            if not rel.endswith("AGENTS.md"):
                _write(workspace / rel, "# 文档\n")
        _write(
            workspace / "AGENTS.md",
            _guide(
                workspace,
                workspace,
                required_links=check_agent_guides.ROOT_REQUIRED_LINKS,
                terms=check_agent_guides.ROOT_REQUIRED_TERMS,
            ),
        )

    for repo in repos:
        guide = workspace / repo / "AGENTS.md"
        _write(
            guide,
            _guide(
                workspace,
                workspace / repo,
                required_links=check_agent_guides.REPO_REQUIRED_LINKS[repo],
                terms=check_agent_guides.REPO_REQUIRED_TERMS[repo],
            ),
        )
    return workspace


def _run(root: Path) -> int:
    return check_agent_guides.main(["--root", str(root)])


def test_workspace_passes(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    assert _run(workspace / "xadmin-server") == 0
    out = capsys.readouterr().out
    assert "通过：6 份指南" in out
    assert "单仓检出" not in out


def test_standalone_server_repo_skips_siblings(tmp_path, capsys):
    workspace = _make_workspace(tmp_path, repos=("xadmin-server",))
    assert _run(workspace / "xadmin-server") == 0
    out = capsys.readouterr().out
    assert "单仓检出" in out
    assert "xadmin-client" in out
    assert "通过：1 份指南" in out


def test_root_line_budget(tmp_path):
    workspace = _make_workspace(tmp_path)
    guide = workspace / "AGENTS.md"
    guide.write_text(
        guide.read_text(encoding="utf-8") + "\n" * (check_agent_guides.MAX_ROOT_LINES + 1), encoding="utf-8"
    )
    errors = check_agent_guides.check(workspace / "xadmin-server")
    assert any("超过预算 100 行" in error for error in errors)


def test_repo_byte_budget(tmp_path):
    workspace = _make_workspace(tmp_path)
    guide = workspace / "xadmin-server/AGENTS.md"
    guide.write_text(guide.read_text(encoding="utf-8") + "x" * check_agent_guides.MAX_REPO_BYTES, encoding="utf-8")
    errors = check_agent_guides.check(workspace / "xadmin-server")
    assert any("xadmin-server/AGENTS.md" in error and "字节" in error for error in errors)


def test_total_budget_is_checked(tmp_path, monkeypatch):
    workspace = _make_workspace(tmp_path)
    monkeypatch.setattr(check_agent_guides, "MAX_TOTAL_BYTES", 100)
    errors = check_agent_guides.check(workspace / "xadmin-server")
    assert any("六份 AGENTS 合计" in error for error in errors)


def test_missing_required_link(tmp_path):
    workspace = _make_workspace(tmp_path)
    guide = workspace / "AGENTS.md"
    lines = [line for line in guide.read_text(encoding="utf-8").splitlines() if "ai-dev-playbook.md" not in line]
    guide.write_text("\n".join(lines) + "\n", encoding="utf-8")
    errors = check_agent_guides.check(workspace / "xadmin-server")
    assert any("缺少指向 xadmin-server/docs/ai-dev-playbook.md 的链接" in error for error in errors)


def test_missing_required_term(tmp_path):
    workspace = _make_workspace(tmp_path)
    guide = workspace / "xadmin-server/AGENTS.md"
    guide.write_text(guide.read_text(encoding="utf-8").replace("权限点", "权限"), encoding="utf-8")
    errors = check_agent_guides.check(workspace / "xadmin-server")
    assert any("缺少必需内容 '权限点'" in error for error in errors)


def test_missing_release_fact_card(tmp_path):
    workspace = _make_workspace(tmp_path)
    guide = workspace / "xadmin-client/AGENTS.md"
    guide.write_text(guide.read_text(encoding="utf-8").replace("发布通道事实卡", "发布说明"), encoding="utf-8")
    errors = check_agent_guides.check(workspace / "xadmin-server")
    assert any("xadmin-client/AGENTS.md" in error and "发布通道事实卡" in error for error in errors)


def test_broken_relative_link(tmp_path):
    workspace = _make_workspace(tmp_path)
    guide = workspace / "AGENTS.md"
    guide.write_text(guide.read_text(encoding="utf-8") + "\n[不存在](docs/not-there.md)\n", encoding="utf-8")
    errors = check_agent_guides.check(workspace / "xadmin-server")
    assert any("相对链接不可达：docs/not-there.md" in error for error in errors)


def test_skill_route_is_required(tmp_path):
    workspace = _make_workspace(tmp_path)
    _write(workspace / "xadmin-server/.agents/skills/xadmin-new/SKILL.md", "# xadmin-new\n")
    errors = check_agent_guides.check(workspace / "xadmin-server")
    assert any("未在根入口路由 skill 'xadmin-new'" in error for error in errors)


def test_missing_guide_is_reported(tmp_path):
    workspace = _make_workspace(tmp_path)
    (workspace / "xadmin-client/AGENTS.md").unlink()
    errors = check_agent_guides.check(workspace / "xadmin-server")
    assert "缺少 AGENTS 指南：xadmin-client/AGENTS.md" in errors


def test_real_workspace_guides_pass():
    if not (REPO_ROOT.parent / "AGENTS.md").is_file():
        pytest.skip("非完整工作区")
    assert check_agent_guides.check(REPO_ROOT) == []
