# -*- coding: utf-8 -*-
"""AI 编程技能门禁（scripts/check_ai_skills.py）的行为测试。

用临时迷你仓树覆盖规范源校验、工作区镜像生成/漂移/安全覆盖与结构错误，
不依赖真实的核心 skill 内容，也不改动工作区。
"""

import json
import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_ai_skills  # noqa: E402


def _skill_text(name: str) -> str:
    description = (
        f"测试用 {name} 技能，覆盖触发条件与适用边界说明。"
        "Use when 单元测试需要检查该 skill 的结构与引用；边界：仅用于测试，不用于真实施工。"
    )
    return f"---\nname: {name}\ndescription: {description}\n---\n\n# {name} 测试\n\n正文。\n"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_repo(tmp_path: Path, *, workspace: bool = True) -> tuple[Path, Path]:
    repo = tmp_path / "xadmin-server"
    skills = repo / ".agents/skills"
    names = list(check_ai_skills.CORE_SKILLS)
    for name in names:
        _write(skills / name / "SKILL.md", _skill_text(name))
    catalog = "# 测试技能目录\n\n" + "".join(f"- `{name}`\n" for name in names)
    _write(skills / "README.md", catalog)
    if workspace:
        _write(tmp_path / "AGENTS.md", "# test workspace\n")
    return repo, skills


def test_standalone_repo_passes_and_skips_mirror(tmp_path, capsys):
    repo, skills = _make_repo(tmp_path, workspace=False)
    code = check_ai_skills.main(["--root", str(repo)])
    assert code == 0
    out = capsys.readouterr().out
    assert "跳过工作区根镜像检查" in out
    assert not (tmp_path / ".agents").exists()
    assert skills.is_dir()


def test_sync_creates_workspace_mirror_and_passes(tmp_path, capsys):
    repo, skills = _make_repo(tmp_path)
    code = check_ai_skills.main(["--root", str(repo), "--sync"])
    assert code == 0
    out = capsys.readouterr().out
    assert "已同步" in out
    mirror = tmp_path / ".agents/skills"
    assert (mirror / "xadmin-dev/SKILL.md").read_text(encoding="utf-8") == (skills / "xadmin-dev/SKILL.md").read_text(
        encoding="utf-8"
    )
    manifest = json.loads((tmp_path / ".agents/.xadmin-skills-manifest.json").read_text(encoding="utf-8"))
    assert manifest["source"] == check_ai_skills.MANIFEST_SOURCE
    assert manifest["files"] == sorted(manifest["files"])
    assert len(manifest["files"]) == len(check_ai_skills.CORE_SKILLS) + 1


def test_mirror_drift_fails_then_sync_heals(tmp_path, capsys):
    repo, skills = _make_repo(tmp_path)
    assert check_ai_skills.sync_mirror(repo)[0] == []
    mirror_file = tmp_path / ".agents/skills/xadmin-dev/SKILL.md"
    mirror_file.write_text("被手工改坏\n", encoding="utf-8")
    assert check_ai_skills.main(["--root", str(repo)]) == 1
    err = capsys.readouterr().err
    assert "内容漂移" in err

    assert check_ai_skills.main(["--root", str(repo), "--sync"]) == 0
    capsys.readouterr()
    assert mirror_file.read_bytes() == (skills / "xadmin-dev/SKILL.md").read_bytes()


def test_sync_prunes_only_manifest_owned_stale_files(tmp_path):
    repo, skills = _make_repo(tmp_path)
    extra = skills / "xadmin-dev/references/old.md"
    _write(extra, "# old\n")
    assert check_ai_skills.sync_mirror(repo)[0] == []
    mirror_extra = tmp_path / ".agents/skills/xadmin-dev/references/old.md"
    assert mirror_extra.is_file()

    extra.unlink()
    errors, written = check_ai_skills.sync_mirror(repo)
    assert errors == []
    assert written == len(check_ai_skills.CORE_SKILLS) + 1
    assert not mirror_extra.exists()
    assert not mirror_extra.parent.exists()


def test_sync_refuses_unmanaged_existing_mirror(tmp_path):
    repo, _ = _make_repo(tmp_path)
    foreign = _write(tmp_path / ".agents/skills/custom/SKILL.md", "manual\n")
    errors, written = check_ai_skills.sync_mirror(repo)
    assert written == 0
    assert any("缺少生成清单" in error for error in errors)
    assert foreign.read_text(encoding="utf-8") == "manual\n"


def test_sync_refuses_unexpected_file_inside_owned_mirror(tmp_path):
    repo, _ = _make_repo(tmp_path)
    assert check_ai_skills.sync_mirror(repo)[0] == []
    foreign = _write(tmp_path / ".agents/skills/foreign.txt", "manual\n")
    errors, written = check_ai_skills.sync_mirror(repo)
    assert written == 0
    assert any("清单外文件" in error for error in errors)
    assert foreign.is_file()


@pytest.mark.parametrize(
    ("skill_name", "mutation", "expected"),
    [
        ("xadmin-dev", lambda text: text.replace("---\n", "", 1), "frontmatter"),
        ("xadmin-dev", lambda text: text.replace("name: xadmin-dev", "name: xadmin-wrong"), "不一致"),
        (
            "xadmin-dev",
            lambda text: text.replace("Use when ", ""),
            "触发语",
        ),
        (
            "xadmin-dev",
            lambda text: text.replace("适用边界说明", "").replace("边界：", ""),
            "适用边界",
        ),
    ],
)
def test_skill_frontmatter_contract_failures(tmp_path, skill_name, mutation, expected):
    repo, skills = _make_repo(tmp_path, workspace=False)
    target = skills / skill_name / "SKILL.md"
    target.write_text(mutation(target.read_text(encoding="utf-8")), encoding="utf-8")
    errors, _, _ = check_ai_skills.check_canonical(repo)
    assert any(expected in error for error in errors)


def test_tool_specific_and_absolute_paths_are_rejected(tmp_path):
    repo, skills = _make_repo(tmp_path, workspace=False)
    target = skills / "xadmin-dev/SKILL.md"
    with target.open("a", encoding="utf-8") as handle:
        handle.write("\n使用 .qoder 路径，查看 /Users/example/project。\n")
    errors, _, _ = check_ai_skills.check_canonical(repo)
    assert any("工具专属" in error for error in errors)
    assert any("绝对用户目录" in error for error in errors)


def test_unknown_skill_reference_and_broken_link_fail(tmp_path):
    repo, skills = _make_repo(tmp_path, workspace=False)
    target = skills / "xadmin-dev/SKILL.md"
    with target.open("a", encoding="utf-8") as handle:
        handle.write("\n加载 `xadmin-missing`，详情见 [说明](references/nope.md)。\n")
    errors, _, _ = check_ai_skills.check_canonical(repo)
    assert any("不存在的 skill" in error for error in errors)
    assert any("链接不可达" in error for error in errors)
    assert any("随附文件不存在" in error for error in errors)


def test_package_names_in_backticks_are_not_skill_references(tmp_path):
    repo, skills = _make_repo(tmp_path, workspace=False)
    readme = skills / "README.md"
    with readme.open("a", encoding="utf-8") as handle:
        handle.write("\n分发包：`xadmin-cli`、`xadmin-devtools`；命令：`xadmin-ext`。\n")
    errors, _, _ = check_ai_skills.check_canonical(repo)
    assert not any("不存在的 skill" in error for error in errors)


def test_plugin_development_skill_is_registered():
    assert "xadmin-plugin-dev" in check_ai_skills.CORE_SKILLS


def test_missing_core_skill_and_unlisted_skill_fail(tmp_path):
    repo, skills = _make_repo(tmp_path, workspace=False)
    readme = skills / "README.md"
    readme.write_text("# 仅登记一个\n\n`xadmin-dev`\n", encoding="utf-8")
    shutil.rmtree(skills / "xadmin-deploy")
    errors, _, _ = check_ai_skills.check_canonical(repo)
    assert any("缺少核心 skill xadmin-deploy" in error for error in errors)
    assert any("未登记 skill xadmin-release" in error for error in errors)
