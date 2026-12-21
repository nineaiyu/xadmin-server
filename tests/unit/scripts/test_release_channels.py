# -*- coding: utf-8 -*-
"""发布通道防遗漏门禁（scripts/check_release_channels.py）的行为测试。"""

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_release_channels  # noqa: E402

REPOS = check_release_channels.WORKSPACE_REPOS
SKILLS = check_release_channels.RELEASE_SKILLS
PYPI_PREFIXES = {
    "xadmin-common": "common-v",
    "xadmin-devtools": "xadmin-devtools-v",
    "xadmin-cli": "xadmin-cli-v",
    "xadmin-io": "xadmin-io-v",
}
NPM_PREFIXES = {
    "@xadmin-io/sdk": "npm-sdk-v",
    "@xadmin-io/cli": "npm-cli-v",
}
RELEASE_WORKFLOWS = {
    "xadmin-server": (
        "build-base-image.yml",
        "build-image.yml",
        "publish-kernel.yml",
        "publish-pypi.yml",
        "publish-xadmin-cli.yml",
        "release-drafter.yml",
    ),
    "xadmin-client": (
        "build-base-image.yml",
        "build-image.yml",
        "publish-cli.yml",
        "publish-sdk.yml",
        "release-drafter.yml",
    ),
    "xadmin-installer": (
        "release-drafter.yml",
        "sync-base-image-mirror.yml",
        "sync-image-mirror.yml",
    ),
    "xadmin-web": ("build-image.yml", "release-drafter.yml"),
    "xadmin-docs": ("build-image.yml", "release-drafter.yml"),
}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _workflow(repo: str, name: str, extra: str = "") -> str:
    return (
        f"name: {name}\n"
        "on:\n"
        "  workflow_dispatch:\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - run: echo {repo}\n{extra}"
    )


def _make_workspace(tmp_path: Path, repos: tuple[str, ...] | None = None) -> Path:
    """创建一个够本门禁校验的最小五仓工作区。"""
    repos = repos or REPOS
    workspace = tmp_path
    doc_lines = [
        "# 发布通道矩阵",
        "",
        "## 通道总表",
        "",
        "| 通道 | 版本事实源 | tag / 触发 | 自动化入口 | 产物与目的地 | 顺序 / 依赖 |",
        "|---|---|---|---|---|---|",
    ]
    for package, prefix in PYPI_PREFIXES.items():
        workflow = "publish-kernel.yml" if package == "xadmin-common" else "publish-pypi.yml"
        doc_lines.append(
            f"| PyPI `{package}` | version | `{prefix}X.Y.Z` | "
            f"`xadmin-server/.github/workflows/{workflow}` | artifact | order |"
        )
    for package, prefix in NPM_PREFIXES.items():
        workflow = "publish-sdk.yml" if package == "@xadmin-io/sdk" else "publish-cli.yml"
        doc_lines.append(
            f"| npm `{package}` | version | `{prefix}X.Y.Z` | "
            f"`xadmin-client/.github/workflows/{workflow}` | artifact | order |"
        )
    doc_lines += ["", "## workflows", ""]
    for repo, names in RELEASE_WORKFLOWS.items():
        for name in names:
            doc_lines.append(f"- `{repo}/.github/workflows/{name}`")
        if repo in repos:
            for name in names:
                _write(workspace / repo / ".github/workflows" / name, _workflow(repo, name))
        if repo == "xadmin-docs" and repo in repos:
            _write(
                workspace / repo / ".github/workflows/docs-build.yml",
                _workflow(repo, "docs-build"),
            )
    doc_lines += ["", "## skills", ""] + [f"- `{name}`" for name in SKILLS]
    doc_lines += [
        "",
        "## 自建仓库",
        "",
        "自建 PyPI / npm 仓库见 [self-hosted-registry.md](self-hosted-registry.md)："
        "凭据 `XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`。",
    ]
    _write(workspace / "xadmin-server/docs/ops/release-channels.md", "\n".join(doc_lines) + "\n")
    _write(workspace / "xadmin-server/docs/ops/self-hosted-registry.md", "# 自建仓库\n")
    _write(
        workspace / "xadmin-server/scripts/release_pypi_tags.py",
        "TAG_PREFIXES = {\n"
        + "".join(f'    "{package}": "{prefix}",\n' for package, prefix in PYPI_PREFIXES.items())
        + "}\n",
    )
    if "xadmin-client" in repos:
        _write(
            workspace / "xadmin-client/scripts/lib/publish-policy.mjs",
            "export const RELEASE_TAG_PREFIX_BY_PACKAGE = Object.freeze({\n"
            + "".join(f'  "{package}": "{prefix}",\n' for package, prefix in NPM_PREFIXES.items())
            + "});\n",
        )
    _write(
        workspace / "xadmin-server/docs/README.md",
        "| [ops/release-channels.md](ops/release-channels.md) | 发布通道 |\n",
    )
    _write(workspace / "xadmin-server/docs/ci-gates.md", "`scripts/check_release_channels.py`\n")
    _write(workspace / "xadmin-server/.github/workflows/lint.yml", "run: python scripts/check_release_channels.py\n")
    for repo in repos:
        card = (
            "docs/ops/release-channels.md"
            if repo == "xadmin-server"
            else "../xadmin-server/docs/ops/release-channels.md"
        )
        _write(
            workspace / repo / "AGENTS.md",
            f"# {repo}\n\n## 发布通道事实卡\n\n唯一矩阵：{card}\n",
        )
    _write(workspace / "AGENTS.md", "发布矩阵见 `xadmin-server/docs/ops/release-channels.md`。\n")
    for name in SKILLS:
        _write(
            workspace / "xadmin-server/.agents/skills" / name / "SKILL.md",
            f"# {name}\n\n唯一矩阵：xadmin-server/docs/ops/release-channels.md\n",
        )
    return workspace


def _run(root: Path) -> int:
    return check_release_channels.main(["--root", str(root)])


def test_workspace_passes(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    assert _run(workspace / "xadmin-server") == 0
    out = capsys.readouterr().out
    assert "通过：5 个仓库" in out
    assert "单仓检出" not in out


def test_standalone_server_repo_skips_siblings(tmp_path, capsys):
    workspace = _make_workspace(tmp_path, repos=("xadmin-server",))
    assert _run(workspace / "xadmin-server") == 0
    out = capsys.readouterr().out
    assert "单仓检出" in out
    assert "xadmin-client" in out


def test_new_publish_workflow_requires_matrix_entry(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    extra = workspace / "xadmin-server/.github/workflows/publish-extra.yml"
    _write(extra, _workflow("xadmin-server", "publish-extra"))
    assert _run(workspace / "xadmin-server") == 1
    assert "publish-extra.yml" in capsys.readouterr().out


def test_release_workflow_detected_by_publish_marker(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    extra = workspace / "xadmin-client/.github/workflows/automation.yml"
    _write(
        extra,
        _workflow(
            "xadmin-client",
            "automation",
            "      - uses: docker/build-push-action@v7\n",
        ),
    )
    assert _run(workspace / "xadmin-server") == 1
    assert "automation.yml" in capsys.readouterr().out


def test_stale_documented_workflow_is_rejected(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    doc = workspace / "xadmin-server/docs/ops/release-channels.md"
    _write(doc, doc.read_text(encoding="utf-8") + "\n- `xadmin-server/.github/workflows/removed.yml`\n")
    assert _run(workspace / "xadmin-server") == 1
    assert "removed.yml" in capsys.readouterr().out


def test_new_pypi_tag_prefix_requires_documentation(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    tags = workspace / "xadmin-server/scripts/release_pypi_tags.py"
    _write(
        tags,
        tags.read_text(encoding="utf-8").replace(
            '"xadmin-io": "xadmin-io-v",', '"xadmin-io": "xadmin-io-v",\n    "xadmin-extra": "extra-v",'
        ),
    )
    assert _run(workspace / "xadmin-server") == 1
    assert "xadmin-extra" in capsys.readouterr().out


def test_new_npm_tag_prefix_requires_documentation(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    policy = workspace / "xadmin-client/scripts/lib/publish-policy.mjs"
    _write(
        policy,
        policy.read_text(encoding="utf-8").replace(
            '"@xadmin-io/cli": "npm-cli-v"',
            '"@xadmin-io/cli": "npm-cli-v",\n  "@xadmin-io/extra": "npm-extra-v"',
        ),
    )
    assert _run(workspace / "xadmin-server") == 1
    assert "npm-extra-v" in capsys.readouterr().out


@pytest.mark.parametrize("needle", ["发布通道事实卡", "release-channels.md"])
def test_repo_fact_card_must_exist_and_link_matrix(tmp_path, capsys, needle):
    workspace = _make_workspace(tmp_path)
    card = workspace / "xadmin-client/AGENTS.md"
    _write(card, card.read_text(encoding="utf-8").replace(needle, "已删除"))
    assert _run(workspace / "xadmin-server") == 1
    assert "xadmin-client/AGENTS.md" in capsys.readouterr().out


def test_missing_release_skill_is_reported(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    (workspace / "xadmin-server/.agents/skills/xadmin-pypi-release/SKILL.md").unlink()
    assert _run(workspace / "xadmin-server") == 1
    assert "xadmin-pypi-release" in capsys.readouterr().out


def test_ci_registration_is_required(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    workflow = workspace / "xadmin-server/.github/workflows/lint.yml"
    _write(workflow, "name: lint\n")
    assert _run(workspace / "xadmin-server") == 1
    assert "lint.yml" in capsys.readouterr().out


def test_matrix_row_workflow_must_exist(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    doc = workspace / "xadmin-server/docs/ops/release-channels.md"
    _write(
        doc,
        doc.read_text(encoding="utf-8").replace(
            "`xadmin-server/.github/workflows/publish-pypi.yml`",
            "`xadmin-server/.github/workflows/publish-missing.yml`",
            1,
        ),
    )
    assert _run(workspace / "xadmin-server") == 1
    out = capsys.readouterr().out
    assert "publish-missing.yml" in out
    assert "矩阵行 workflow 文件不存在" in out


def test_matrix_row_requires_workflow_file(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    doc = workspace / "xadmin-server/docs/ops/release-channels.md"
    _write(
        doc,
        doc.read_text(encoding="utf-8").replace(
            "`xadmin-server/.github/workflows/publish-kernel.yml` | artifact",
            "无 | artifact",
        ),
    )
    assert _run(workspace / "xadmin-server") == 1
    out = capsys.readouterr().out
    assert "矩阵行缺少 workflow 文件：xadmin-common" in out


def test_matrix_pypi_tag_prefix_mismatch_is_rejected(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    tags = workspace / "xadmin-server/scripts/release_pypi_tags.py"
    _write(
        tags,
        tags.read_text(encoding="utf-8").replace('"xadmin-cli": "xadmin-cli-v"', '"xadmin-cli": "xadmin-cli-x-v"'),
    )
    assert _run(workspace / "xadmin-server") == 1
    out = capsys.readouterr().out
    assert "tag 前缀不一致" in out
    assert "xadmin-cli" in out


def test_matrix_npm_tag_prefix_mismatch_is_rejected(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    policy = workspace / "xadmin-client/scripts/lib/publish-policy.mjs"
    _write(
        policy,
        policy.read_text(encoding="utf-8").replace('"@xadmin-io/sdk": "npm-sdk-v"', '"@xadmin-io/sdk": "npm-sdx-v"'),
    )
    assert _run(workspace / "xadmin-server") == 1
    out = capsys.readouterr().out
    assert "tag 前缀不一致" in out
    assert "@xadmin-io/sdk" in out


def test_release_skill_must_link_matrix(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    skill = workspace / "xadmin-server/.agents/skills/xadmin-npm-release/SKILL.md"
    _write(skill, "# xadmin-npm-release\n")
    assert _run(workspace / "xadmin-server") == 1
    out = capsys.readouterr().out
    assert "xadmin-npm-release" in out
    assert "链接矩阵" in out


def test_self_hosted_registry_doc_is_required(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    (workspace / "xadmin-server/docs/ops/self-hosted-registry.md").unlink()
    assert _run(workspace / "xadmin-server") == 1
    assert "self-hosted-registry.md" in capsys.readouterr().out


def test_self_hosted_npm_credentials_must_be_documented(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    doc = workspace / "xadmin-server/docs/ops/release-channels.md"
    _write(doc, doc.read_text(encoding="utf-8").replace("XADMIN_NPM_PUBLISH_TOKEN", "REMOVED"))
    assert _run(workspace / "xadmin-server") == 1
    out = capsys.readouterr().out
    assert "XADMIN_NPM_PUBLISH_TOKEN" in out and "未登记自建 npm 凭据名称" in out


def test_self_hosted_registry_must_be_linked_and_registered(tmp_path, capsys):
    workspace = _make_workspace(tmp_path)
    doc = workspace / "xadmin-server/docs/ops/release-channels.md"
    text = doc.read_text(encoding="utf-8")
    _write(doc, text.replace("[self-hosted-registry.md](self-hosted-registry.md)", "（未链接）"))
    assert _run(workspace / "xadmin-server") == 1
    assert "未链接自建仓库方案文档" in capsys.readouterr().out
    _write(doc, text.replace("自建", "其他"))
    assert _run(workspace / "xadmin-server") == 1
    assert "未登记「自建 PyPI / npm 仓库」分发目的地" in capsys.readouterr().out
