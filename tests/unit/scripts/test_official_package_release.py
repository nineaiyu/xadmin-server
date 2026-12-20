# -*- coding: utf-8 -*-
"""官方 app 分发包发布规格 / tag / workflow 接线守护。"""

import sys
import tomllib
import zipfile
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import release_pypi_artifacts as artifacts  # noqa: E402
import release_pypi_package as release  # noqa: E402
import release_pypi_tags as tags  # noqa: E402

OFFICIAL_APP_PACKAGES = {
    "xadmin-demo": "demo",
    "xadmin-chat": "message",
    "xadmin-dataset": "dataset",
    "xadmin-ai": "ai",
    "xadmin-approval": "approval",
    "xadmin-auth-extras": "mfa",
    "xadmin-open-platform": "open_platform",
    "xadmin-integrations": "integrations",
    "xadmin-demo-seed": "demo_seed",
}


def _official_packages() -> list[str]:
    return sorted(OFFICIAL_APP_PACKAGES)


def _workflow() -> dict:
    doc = yaml.safe_load((WORKFLOWS / "publish-pypi.yml").read_text(encoding="utf-8"))
    return doc.get("on", doc.get(True))


def test_official_package_specs_cover_workspace_members():
    for name, import_package in OFFICIAL_APP_PACKAGES.items():
        spec = artifacts.PACKAGE_SPECS[name]
        assert spec.member_dir == f"packages/{name}", f"{name} 成员目录应为 packages/{name}"
        assert spec.import_package == import_package, f"{name} 导入包不一致"
        assert spec.version_source == f"{import_package}/xadmin.json"
        assert spec.version_kind == "xadmin_json"
        assert spec.internal_requirement == "xadmin-common>=0.3.0,<1"
        assert spec.url_secret == "XADMIN_OFFICIAL_PUBLISH_URL"
        assert spec.token_secret == "XADMIN_OFFICIAL_PUBLISH_TOKEN"
        assert spec.required_members == tuple(spec.required_members), "required_members 须为元组"
        assert f"{import_package}/__init__.py" in spec.required_members
        assert f"{import_package}/apps.py" in spec.required_members
        assert f"{import_package}/xadmin.json" in spec.required_members


def test_official_package_versions_and_dependency_bounds_align():
    for name in _official_packages():
        version, problems = artifacts.check_package_version(artifacts.PACKAGE_SPECS[name])
        assert problems == [], f"{name} 版本/依赖区间校验失败：{problems}"
        assert version == "1.0.0"
        data = tomllib.loads((REPO_ROOT / artifacts.PACKAGE_SPECS[name].member_dir / "pyproject.toml").read_text())
        assert "xadmin-common>=0.3.0,<1" in data["project"]["dependencies"]


def test_multi_import_package_wheel_packages_and_verification(tmp_path):
    spec = artifacts.PACKAGE_SPECS["xadmin-auth-extras"]
    assert spec.import_package == "mfa"
    assert spec.packages == ("mfa", "captcha")
    data = tomllib.loads((REPO_ROOT / spec.member_dir / "pyproject.toml").read_text(encoding="utf-8"))
    wheel_packages = data["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    assert wheel_packages == ["mfa", "captcha"]
    assert artifacts._wheel_package_problems(data, spec) == []

    out = tmp_path / "release"
    out.mkdir()
    wheel = out / "xadmin_auth_extras-1.0.0-py3-none-any.whl"
    dist_info = "xadmin_auth_extras-1.0.0.dist-info"
    with zipfile.ZipFile(wheel, "w") as archive:
        for member in spec.required_members:
            archive.writestr(member, "")
        archive.writestr(
            f"{dist_info}/METADATA",
            "Metadata-Version: 2.5\nName: xadmin-auth-extras\nVersion: 1.0.0\n"
            f"Requires-Dist: {spec.internal_requirement}\n",
        )
    assert artifacts.verify_wheel(wheel, spec, "1.0.0") == []

    leaked = tmp_path / "leaked" / "xadmin_auth_extras-1.0.0-py3-none-any.whl"
    leaked.parent.mkdir()
    with zipfile.ZipFile(leaked, "w") as archive:
        for member in spec.required_members:
            archive.writestr(member, "")
        archive.writestr(f"{dist_info}/METADATA", "Name: xadmin-auth-extras\nVersion: 1.0.0\n")
        archive.writestr("server/__init__.py", "")
    problems = artifacts.verify_wheel(leaked, spec, "1.0.0")
    assert any("混入非本包内容" in problem and "server/" in problem for problem in problems)


def test_official_package_check_and_tag_mapping_pass(capsys):
    for name in _official_packages():
        assert release.check_package(name) == 0
        out = capsys.readouterr().out
        assert f"{name} 1.0.0" in out and f"{name}-v1.0.0" in out
        assert tags.TAG_PREFIXES[name] == f"{name}-v"
        assert tags.expected_tag(name, "1.2.3") == f"{name}-v1.2.3"
        assert tags.validate_release_tag(name, "1.2.3", "branch", f"{name}-v1.2.3")
        assert tags.validate_release_tag(name, "1.2.3", "tag", "v1.2.3")


def test_publish_workflow_covers_official_packages_and_official_secrets():
    on = _workflow()
    options = on["workflow_dispatch"]["inputs"]["package"]["options"]
    for name in _official_packages():
        assert name in options, f"publish-pypi.yml options 缺少 {name}"
    text = (WORKFLOWS / "publish-pypi.yml").read_text(encoding="utf-8")
    assert "XADMIN_OFFICIAL_PUBLISH_URL" in text
    assert "XADMIN_OFFICIAL_PUBLISH_TOKEN" in text
    for name in _official_packages():
        assert f"inputs.package == '{name}' && secrets.XADMIN_OFFICIAL_PUBLISH_URL" in text
        assert f"inputs.package == '{name}' && secrets.XADMIN_OFFICIAL_PUBLISH_TOKEN" in text
    assert on["workflow_dispatch"]["inputs"]["dry_run"]["default"] is True
