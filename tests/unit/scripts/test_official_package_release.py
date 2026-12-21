# -*- coding: utf-8 -*-
"""官方 app 分发包发布规格 / tag / workflow 接线守护。"""

import json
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
    "xadmin-market": "plugin_market",
    "xadmin-ldap": "ldap",
    "xadmin-ops": "ops_monitor",
    "xadmin-datamask": "datamask",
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


def test_all_package_specs_have_required_members_manifests_ids_and_versions():
    for name, spec in sorted(artifacts.PACKAGE_SPECS.items()):
        for member in spec.required_members:
            path = REPO_ROOT / spec.member_dir / member
            assert path.is_file(), f"{name} required_members 指向的成员不存在：{spec.member_dir}/{member}"
        if spec.version_kind != "xadmin_json":
            continue
        version, problems = artifacts.check_package_version(spec)
        assert problems == [], f"{name} 版本事实源校验失败：{problems}"
        assert spec.import_package in spec.packages
        for package in spec.packages:
            relative = f"{package}/xadmin.json"
            path = REPO_ROOT / spec.member_dir / relative
            assert path.is_file(), f"{name} 缺少清单 {spec.member_dir}/{relative}"
            assert relative in spec.required_members, f"{name} required_members 未包含 {relative}"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            assert manifest.get("id") == package, f"{name} 清单 id 与导入包不一致：{relative}"
            assert manifest.get("version") == version, f"{name} 清单 {relative} 版本与事实源不一致"


def test_official_package_specs_and_tag_prefixes_cover_each_other():
    assert set(artifacts.PACKAGE_SPECS) | {"xadmin-common"} == set(tags.TAG_PREFIXES)
    for name in sorted(artifacts.PACKAGE_SPECS):
        assert tags.TAG_PREFIXES[name] == f"{name}-v", f"{name} 专属 tag 前缀口径不一致"
        assert tags.expected_tag(name, "1.0.0") == f"{name}-v1.0.0"


def test_official_package_ids_are_partitioned_by_root_and_distribution_manifests():
    from common.core.package.assembly import OFFICIAL_PACKAGE_IDS

    root_ids: set[str] = set()
    for path in sorted(REPO_ROOT.glob("*/xadmin.json")):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        package_id = manifest.get("id")
        assert package_id == path.parent.name, f"根内置清单 id 与目录不一致：{path}"
        assert package_id not in root_ids, f"根内置清单 id 重复：{package_id}"
        assert package_id is not None
        assert manifest.get("backend", {}).get("apps") == [package_id], f"根内置清单 apps 异常：{path}"
        root_ids.add(package_id)
    assert root_ids == {"audit", "file", "identity", "notifications", "settings", "system", "task"}

    distribution_ids: set[str] = set()
    for name, spec in sorted(artifacts.PACKAGE_SPECS.items()):
        for package in spec.packages:
            path = REPO_ROOT / spec.member_dir / package / "xadmin.json"
            if not path.is_file():
                continue
            manifest = json.loads(path.read_text(encoding="utf-8"))
            package_id = manifest.get("id")
            assert package_id == package, f"{name} 分发清单 id 与导入包不一致：{path}"
            assert manifest.get("backend", {}).get("apps") == [package_id], f"{name} 分发清单 apps 异常：{path}"
            assert package_id not in distribution_ids, f"分发清单 id 重复：{package_id}"
            assert package_id not in root_ids, f"分发清单 id 与根内置清单重复：{package_id}"
            distribution_ids.add(package_id)

    assert distribution_ids == set(OFFICIAL_PACKAGE_IDS) - root_ids
    assert root_ids | distribution_ids == set(OFFICIAL_PACKAGE_IDS)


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
    for name in sorted(artifacts.PACKAGE_SPECS):
        assert name in options, f"publish-pypi.yml options 缺少 {name}"
    for name in _official_packages():
        assert name in options, f"publish-pypi.yml options 缺少 {name}"
    text = (WORKFLOWS / "publish-pypi.yml").read_text(encoding="utf-8")
    assert "XADMIN_OFFICIAL_PUBLISH_URL" in text
    assert "XADMIN_OFFICIAL_PUBLISH_TOKEN" in text
    for name in _official_packages():
        assert f"inputs.package == '{name}' && secrets.XADMIN_OFFICIAL_PUBLISH_URL" in text
        assert f"inputs.package == '{name}' && secrets.XADMIN_OFFICIAL_PUBLISH_TOKEN" in text
    assert on["workflow_dispatch"]["inputs"]["dry_run"]["default"] is True


def test_distribution_guide_lists_secret_groups_and_official_packages():
    doc = REPO_ROOT / "docs" / "guide" / "plugin-distribution-and-ops.md"
    assert doc.is_file(), f"缺少分发运维文档：{doc}"
    text = doc.read_text(encoding="utf-8")
    for secret in (
        "KERNEL_PUBLISH_URL",
        "KERNEL_PUBLISH_TOKEN",
        "XADMIN_DEVTOOLS_PUBLISH_URL",
        "XADMIN_DEVTOOLS_PUBLISH_TOKEN",
        "XADMIN_CLI_PUBLISH_URL",
        "XADMIN_CLI_PUBLISH_TOKEN",
        "XADMIN_IO_PUBLISH_URL",
        "XADMIN_IO_PUBLISH_TOKEN",
        "XADMIN_OFFICIAL_PUBLISH_URL",
        "XADMIN_OFFICIAL_PUBLISH_TOKEN",
    ):
        assert secret in text, f"plugin-distribution-and-ops.md 缺少 secret 说明：{secret}"
    for name in _official_packages():
        assert name in text, f"plugin-distribution-and-ops.md 缺少官方包说明：{name}"
