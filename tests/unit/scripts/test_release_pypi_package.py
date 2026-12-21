# -*- coding: utf-8 -*-
"""PyPI 独立分发包发布脚本、tag 门禁与 workflow 接线守护。

不依赖网络 / 真实上传：构建产物用临时目录里的假 wheel/sdist 验证，
发布动作通过 monkeypatch 替换 ``_run`` 记录命令，绝不让 ``uv publish`` 真跑。
"""

import io
import re
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import release_pypi_artifacts as artifacts  # noqa: E402
import release_pypi_package as release  # noqa: E402
import release_pypi_tags as tags  # noqa: E402

PACKAGES = sorted(tags.TAG_PREFIXES)
NON_KERNEL = sorted(artifacts.PACKAGE_SPECS)
OFFICIAL_APP_PACKAGES = (
    "xadmin-demo",
    "xadmin-chat",
    "xadmin-dataset",
    "xadmin-ai",
    "xadmin-approval",
    "xadmin-auth-extras",
    "xadmin-open-platform",
    "xadmin-integrations",
    "xadmin-demo-seed",
    "xadmin-market",
    "xadmin-ldap",
    "xadmin-ops",
    "xadmin-datamask",
)
EXPECTED_PREFIXES = {
    "xadmin-common": "common-v",
    "xadmin-devtools": "xadmin-devtools-v",
    "xadmin-cli": "xadmin-cli-v",
    "xadmin-io": "xadmin-io-v",
    **{package: f"{package}-v" for package in OFFICIAL_APP_PACKAGES},
}
EXPECTED_REQUIREMENTS = {
    "xadmin-devtools": "xadmin-common>=0.3.0,<1",
    "xadmin-cli": "xadmin-devtools>=1.0.0,<2",
    "xadmin-io": "xadmin-cli>=1.0.0,<2",
    **{package: "xadmin-common>=0.3.0,<1" for package in OFFICIAL_APP_PACKAGES},
}
REQUIRED_SECRETS = (
    "XADMIN_DEVTOOLS_PUBLISH_URL",
    "XADMIN_DEVTOOLS_PUBLISH_TOKEN",
    "XADMIN_CLI_PUBLISH_URL",
    "XADMIN_CLI_PUBLISH_TOKEN",
    "XADMIN_IO_PUBLISH_URL",
    "XADMIN_IO_PUBLISH_TOKEN",
    "XADMIN_OFFICIAL_PUBLISH_URL",
    "XADMIN_OFFICIAL_PUBLISH_TOKEN",
)
PUBLISH_ENTRIES = ("publish-kernel.yml", "publish-pypi.yml", "publish-xadmin-cli.yml")


def _on(doc: dict) -> dict:
    """PyYAML 按 YAML 1.1 会把 on: 解析成布尔 True 键。"""
    return doc.get("on", doc.get(True))


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _step(text: str, title: str) -> str:
    marker = f"- name: {title}"
    start = text.index(marker)
    tail = text[start + len(marker) :]
    match = re.search(r"\n      - (?:name:|uses:)", tail)
    return marker + (tail[: match.start()] if match else tail)


def _uses_action(text: str, action: str, major: str) -> bool:
    wanted = major.lstrip("v").split(".")[0]
    pattern = re.compile(rf"uses:\s*{re.escape(action)}@(?P<ref>[^\s#]+)(?:\s*#\s*(?P<comment>v[\d.]+))?")
    for match in pattern.finditer(text):
        if match.group("ref").lstrip("v").split(".")[0] == wanted:
            return True
        comment = match.group("comment")
        if comment and comment.lstrip("v").split(".")[0] == wanted:
            return True
    return False


def _clear_release_env(monkeypatch):
    for name in (
        tags.ENV_REF_TYPE,
        tags.ENV_REF_NAME,
        release.ENV_PUBLISH_URL,
        release.ENV_PUBLISH_TOKEN,
        release.ENV_PUBLISH_USERNAME,
        release.ENV_PUBLISH_PASSWORD,
        release.ENV_CHECK_URL,
    ):
        monkeypatch.delenv(name, raising=False)


def _fake_artifacts(
    out_dir: Path,
    spec: artifacts.PackageSpec,
    *,
    version: str = "1.0.0",
    metadata_version: str | None = None,
    metadata_name: str | None = None,
    include_requirement: bool = True,
    include_entry_point: bool = True,
    omit_member: str | None = None,
    extra_wheel_member: str | None = None,
    sdist_project_version: str | None = None,
    extra_sdist_entry: str | None = None,
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = spec.name.replace("-", "_")
    wheel = out_dir / f"{stem}-{version}-py3-none-any.whl"
    dist_info = f"{stem}-{version}.dist-info"
    with zipfile.ZipFile(wheel, "w") as archive:
        for member in spec.required_members:
            if member != omit_member:
                archive.writestr(member, "")
        metadata = (
            f"Metadata-Version: 2.5\nName: {metadata_name or spec.name}\nVersion: {metadata_version or version}\n"
        )
        if include_requirement:
            metadata += f"Requires-Dist: {spec.internal_requirement}\n"
        archive.writestr(f"{dist_info}/METADATA", metadata)
        if spec.entry_point and include_entry_point:
            archive.writestr(f"{dist_info}/entry_points.txt", f"[console_scripts]\n{spec.entry_point}\n")
        if extra_wheel_member:
            archive.writestr(extra_wheel_member, "")
    sdist = out_dir / f"{stem}-{version}.tar.gz"
    root = f"{stem}-{version}"
    pyproject_version = sdist_project_version or version
    pyproject = (
        "[project]\n"
        f'name = "{spec.name}"\n'
        f'version = "{pyproject_version}"\n'
        f'dependencies = ["{spec.internal_requirement}"]\n'
    )
    payloads = {
        "pyproject.toml": pyproject.encode(),
        f"{spec.import_package}/__init__.py": b"",
        **{member: b"" for member in spec.required_members},
    }
    with tarfile.open(sdist, "w:gz") as archive:
        for member, payload in payloads.items():
            info = tarfile.TarInfo(f"{root}/{member}")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        if extra_sdist_entry:
            payload = b""
            info = tarfile.TarInfo(extra_sdist_entry)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return wheel, sdist


class TestTagRules:
    def test_fixed_prefix_map_covers_all_pypi_packages(self):
        assert tags.TAG_PREFIXES == EXPECTED_PREFIXES

    @pytest.mark.parametrize(("package", "prefix"), sorted(EXPECTED_PREFIXES.items()))
    def test_package_accepts_only_its_tight_release_tag(self, package, prefix):
        assert tags.expected_tag(package, "1.2.3") == f"{prefix}1.2.3"
        assert tags.validate_release_tag(package, "1.2.3", "tag", f"{prefix}1.2.3") == []

    @pytest.mark.parametrize(("package", "prefix"), sorted(EXPECTED_PREFIXES.items()))
    def test_platform_v_bare_and_other_package_tags_are_rejected(self, package, prefix):
        other = next(name for name in PACKAGES if name != package)
        other_prefix = tags.TAG_PREFIXES[other]
        bad_refs = (
            "v1.2.3",
            "1.2.3",
            f"{other_prefix}1.2.3",
            f"{prefix}1.2.4",
            f"{prefix}v1.2.3",
        )
        for bad_ref in bad_refs:
            problems = tags.validate_release_tag(package, "1.2.3", "tag", bad_ref)
            assert problems, f"{package} 不应接受 tag {bad_ref}"
            assert any("tag 不匹配" in problem for problem in problems)

    @pytest.mark.parametrize(("package", "prefix"), sorted(EXPECTED_PREFIXES.items()))
    def test_non_tag_ref_is_rejected_even_with_tight_tag_name(self, package, prefix):
        for ref_type in ("branch", "", "release"):
            problems = tags.validate_release_tag(package, "1.2.3", ref_type, f"{prefix}1.2.3")
            assert problems and any("ref_type" in problem for problem in problems)

    def test_tag_prefix_override_must_match_package(self):
        with pytest.raises(ValueError, match="tag 前缀与包不匹配"):
            tags.expected_tag("xadmin-io", "1.2.3", "common-v")
        assert tags.expected_tag("xadmin-io", "1.2.3", "xadmin-io-v") == "xadmin-io-v1.2.3"
        problems = tags.validate_release_tag("xadmin-io", "1.2.3", "tag", "xadmin-io-v1.2.3", "common-v")
        assert problems and any("tag 前缀与包不匹配" in problem for problem in problems)


class TestVersionsAndBounds:
    def test_all_package_version_fact_sources_align(self):
        for package in PACKAGES:
            version, problems = artifacts.read_source_version(package)
            assert problems == [], f"{package} 版本事实源不一致：{problems}"
            assert version
            assert tags.expected_tag(package, version) == f"{EXPECTED_PREFIXES[package]}{version}"
        assert artifacts.read_source_version("xadmin-common")[0] == tags.read_common_version(REPO_ROOT)

    @pytest.mark.parametrize(("package", "requirement"), sorted(EXPECTED_REQUIREMENTS.items()))
    def test_internal_dependency_bounds_are_declared_in_pyproject(self, package, requirement):
        spec = artifacts.PACKAGE_SPECS[package]
        assert spec.internal_requirement == requirement
        data = tomllib.loads((REPO_ROOT / spec.member_dir / "pyproject.toml").read_text(encoding="utf-8"))
        assert requirement in data["project"]["dependencies"]
        _version, problems = artifacts.check_package_version(spec)
        assert problems == []

    def test_lower_bounds_track_current_internal_versions_and_next_major(self):
        versions = {package: artifacts.read_source_version(package)[0] for package in PACKAGES}
        dependencies = {
            "xadmin-devtools": "xadmin-common",
            "xadmin-cli": "xadmin-devtools",
            "xadmin-io": "xadmin-cli",
            **{package: "xadmin-common" for package in OFFICIAL_APP_PACKAGES},
        }
        for package, dependency in dependencies.items():
            name, specifiers = artifacts.requirement_parts(artifacts.PACKAGE_SPECS[package].internal_requirement)
            assert name == dependency
            assert f">={versions[dependency]}" in specifiers
            major = int(versions[dependency].split(".")[0])
            assert f"<{major + 1}" in specifiers

    def test_version_source_mismatch_is_reported(self, tmp_path, monkeypatch):
        spec = artifacts.PACKAGE_SPECS["xadmin-io"]
        member = tmp_path / spec.member_dir
        (member / "xadmin_io").mkdir(parents=True)
        (member / "pyproject.toml").write_text(
            "[project]\n"
            'name = "xadmin-io"\n'
            'version = "1.0.1"\n'
            'dependencies = ["xadmin-cli>=1.0.0,<2"]\n'
            "[tool.hatch.build.targets.wheel]\n"
            'packages = ["xadmin_io"]\n',
            encoding="utf-8",
        )
        (member / "xadmin_io" / "__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
        monkeypatch.setattr(artifacts, "REPO_ROOT", tmp_path)
        version, problems = artifacts.check_package_version(spec)
        assert version == "1.0.1"
        assert any("版本事实源不一致" in problem for problem in problems)


class TestWorkflowWiring:
    @pytest.mark.parametrize("name", PUBLISH_ENTRIES)
    def test_publish_workflow_yaml_parses_and_is_manual(self, name):
        doc = _workflow(name)
        assert doc["name"]
        assert "workflow_dispatch" in _on(doc)

    @pytest.mark.parametrize("name", PUBLISH_ENTRIES)
    def test_dispatch_defaults_to_dry_run_and_has_no_free_tag_input(self, name):
        inputs = _on(_workflow(name))["workflow_dispatch"]["inputs"]
        assert set(inputs) == ({"dry_run"} if name != "publish-pypi.yml" else {"package", "dry_run"})
        assert inputs["dry_run"]["type"] == "boolean"
        assert inputs["dry_run"]["default"] is True
        for key in inputs:
            lowered = key.lower()
            assert "tag" not in lowered and "ref" not in lowered and "version" not in lowered

    def test_pypi_workflow_package_choices(self):
        on = _on(_workflow("publish-pypi.yml"))
        package_input = on["workflow_dispatch"]["inputs"]["package"]
        assert package_input["type"] == "choice"
        assert set(package_input["options"]) == set(NON_KERNEL)
        assert package_input["default"] in NON_KERNEL
        call_inputs = on["workflow_call"]["inputs"]
        assert set(call_inputs) == {"package", "dry_run"}
        assert call_inputs["dry_run"]["type"] == "boolean" and call_inputs["dry_run"]["default"] is True

    def test_every_publish_workflow_has_tag_gate_or_delegates_to_gated_workflow(self):
        files = sorted(WORKFLOWS.glob("publish*.yml"))
        assert {path.name for path in files} == set(PUBLISH_ENTRIES)
        for path in files:
            text = path.read_text(encoding="utf-8")
            if "./.github/workflows/publish-pypi.yml" in text:
                assert "check-tag" not in text, "薄包装不应复制 tag 门禁逻辑，统一走 publish-pypi.yml"
                continue
            tag_step = _step(text, "Enforce release tag")
            assert "if: ${{ !inputs.dry_run }}" in tag_step, f"{path.name} tag 门禁应只拦真实发布，放行任意分支 dry-run"
            assert "GITHUB_REF_TYPE: ${{ github.ref_type }}" in tag_step
            assert "GITHUB_REF_NAME: ${{ github.ref_name }}" in tag_step
            assert "scripts/release_pypi_package.py check-tag" in tag_step
            assert "--package" in tag_step
            assert text.index("name: Enforce release tag") < text.index("name: Upload to private index")
            if path.name == "publish-kernel.yml":
                assert "--package xadmin-common" in tag_step
                assert "--tag-prefix common-v" in tag_step
            else:
                assert '--package "$PACKAGE"' in tag_step

    def test_wrapper_publish_xadmin_cli_delegates_with_fixed_package(self):
        doc = _workflow("publish-xadmin-cli.yml")
        job = doc["jobs"]["publish"]
        assert job["uses"] == "./.github/workflows/publish-pypi.yml"
        assert job["with"] == {"package": "xadmin-cli", "dry_run": "${{ inputs.dry_run }}"}
        assert job["secrets"] == "inherit"
        for scope in ("contents", "id-token", "attestations"):
            assert job["permissions"][scope] == "write"

    def test_pypi_workflow_credentials_fail_fast_and_secret_mapping(self):
        text = (WORKFLOWS / "publish-pypi.yml").read_text(encoding="utf-8")
        validate = _step(text, "Validate publish configuration")
        assert "if: ${{ !inputs.dry_run }}" in validate
        assert 'test -n "$XADMIN_PYPI_PUBLISH_URL"' in validate
        assert 'if [ -z "$UV_PUBLISH_TOKEN" ]' in validate
        assert "secrets.XADMIN_PYPI_PUBLISH_USERNAME" in validate and "secrets.XADMIN_PYPI_PUBLISH_PASSWORD" in validate
        assert "::error::缺少" in validate
        assert 'check-config --package "$PACKAGE" --upload' in validate
        upload = _step(text, "Upload to private index")
        assert "if: ${{ !inputs.dry_run }}" in upload
        assert "XADMIN_PYPI_PUBLISH_URL" in upload and "UV_PUBLISH_TOKEN" in upload
        for secret in REQUIRED_SECRETS:
            assert f"secrets.{secret}" in text, f"publish-pypi.yml 缺少 {secret} 映射"

    def test_pypi_workflow_builds_verifies_sbom_attests_and_releases(self):
        text = (WORKFLOWS / "publish-pypi.yml").read_text(encoding="utf-8")
        assert 'scripts/release_pypi_package.py check --package "$PACKAGE"' in text
        assert 'scripts/release_pypi_package.py meta --package "$PACKAGE"' in text
        assert 'scripts/release_pypi_package.py build --package "$PACKAGE" --out-dir dist' in text
        assert 'scripts/release_pypi_package.py publish --package "$PACKAGE" --out-dir dist --upload' in text
        assert "python - <<'PY'" not in text, "workflow 内不应再堆长 Python heredoc，统一走发布脚本"
        for scope in ("contents: write", "id-token: write", "attestations: write"):
            assert scope in text
        assert _uses_action(text, "anchore/sbom-action", "v0")
        assert "format: cyclonedx-json" in text
        assert "output-file: sbom/sbom-${{ inputs.package }}.cdx.json" in text
        assert _uses_action(text, "actions/attest-build-provenance", "v4")
        assert "subject-path:" in text and "dist/*.whl" in text and "dist/*.tar.gz" in text
        assert _uses_action(text, "softprops/action-gh-release", "v3")
        assert "tag_name: ${{ steps.meta.outputs.tag }}" in text
        assert "prerelease: true" in text
        release_step = _step(text, "Create package release")
        assert "if: ${{ inputs.dry_run == false }}" in release_step

    def test_kernel_workflow_common_tag_gate_and_dry_run_credential_gating(self):
        text = (WORKFLOWS / "publish-kernel.yml").read_text(encoding="utf-8")
        validate = _step(text, "Validate publish configuration")
        assert "if: ${{ !inputs.dry_run }}" in validate
        assert "secrets.KERNEL_PUBLISH_URL" in text and "secrets.KERNEL_PUBLISH_TOKEN" in text
        assert "缺少 KERNEL_PUBLISH_URL secret" in text
        assert "inputs.dry_run == false && '--upload' || ''" in text
        assert "common-v${{ steps.version.outputs.version }}" in text

    def test_pypi_workflow_verifies_published_package_only_on_real_publish(self):
        text = (WORKFLOWS / "publish-pypi.yml").read_text(encoding="utf-8")
        verify = _step(text, "Verify published package")
        assert "if: ${{ !inputs.dry_run }}" in verify
        assert 'scripts/release_pypi_package.py verify-publish --package "$PACKAGE"' in verify
        assert "XADMIN_PYPI_PUBLISH_URL" in verify and "UV_PUBLISH_TOKEN" in verify
        assert "secrets.XADMIN_PYPI_INDEX_URL" in verify
        assert "secrets.XADMIN_PYPI_PUBLISH_USERNAME" in verify and "secrets.XADMIN_PYPI_PUBLISH_PASSWORD" in verify
        assert text.index("name: Upload to private index") < text.index("name: Verify published package")
        assert text.index("name: Verify published package") < text.index("name: Create package release")

    def test_kernel_workflow_verifies_published_package_only_on_real_publish(self):
        text = (WORKFLOWS / "publish-kernel.yml").read_text(encoding="utf-8")
        verify = _step(text, "Verify published package")
        assert "if: ${{ !inputs.dry_run }}" in verify
        assert "scripts/release_kernel.py verify-publish" in verify
        assert "secrets.KERNEL_PUBLISH_URL" in verify and "secrets.KERNEL_PUBLISH_TOKEN" in verify
        assert "secrets.XADMIN_PYPI_INDEX_URL" in verify
        assert "secrets.XADMIN_PYPI_PUBLISH_USERNAME" in verify and "secrets.XADMIN_PYPI_PUBLISH_PASSWORD" in verify
        assert text.index("name: Upload to private index") < text.index("name: Verify published package")
        assert text.index("name: Verify published package") < text.index("name: Create kernel release")


class TestPackageScriptBehavior:
    @pytest.mark.parametrize("package", PACKAGES)
    def test_check_package_passes_for_all_packages(self, package, capsys):
        assert release.check_package(package) == 0
        out = capsys.readouterr().out
        assert package in out and tags.TAG_PREFIXES[package] in out

    def test_meta_output_feeds_workflow_outputs(self, capsys):
        assert release.meta("xadmin-io") == 0
        out = capsys.readouterr().out
        version = artifacts.read_source_version("xadmin-io")[0]
        assert f"version={version}" in out
        assert f"tag=xadmin-io-v{version}" in out
        assert "dist_name=xadmin_io" in out

    @pytest.mark.parametrize("package", NON_KERNEL)
    def test_build_package_runs_uv_build_and_verifies_artifacts(self, package, tmp_path, monkeypatch, capsys):
        spec = artifacts.PACKAGE_SPECS[package]
        version = artifacts.read_source_version(package)[0]
        calls: list[list[str]] = []

        def _fake_run(command):
            calls.append(command)
            _fake_artifacts(tmp_path, spec, version=version)

        monkeypatch.setattr(release, "_run", _fake_run)
        assert release.build_package(package, tmp_path) == 0
        assert len(calls) == 1
        assert calls[0][:2] == ["uv", "build"] and spec.name in calls[0]
        assert tmp_path.name in " ".join(calls[0])
        out = capsys.readouterr().out
        assert "已验证产物" in out
        assert f"{spec.name.replace('-', '_')}-{version}" in out

    @pytest.mark.parametrize("package", NON_KERNEL)
    def test_dry_run_on_branch_needs_no_credentials_and_never_uploads(self, package, tmp_path, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        monkeypatch.setenv(tags.ENV_REF_TYPE, "branch")
        monkeypatch.setenv(tags.ENV_REF_NAME, "dev")
        spec = artifacts.PACKAGE_SPECS[package]
        version = artifacts.read_source_version(package)[0]
        _fake_artifacts(tmp_path, spec, version=version)
        calls: list[list[str]] = []
        monkeypatch.setattr(release, "_run", lambda command: calls.append(command))
        assert release.publish_package(package, tmp_path, None, dry_run=True) == 0
        out = capsys.readouterr().out
        assert "dry-run 完成（未上传）" in out and "已上传" not in out
        assert calls == []

    @pytest.mark.parametrize("package", NON_KERNEL)
    def test_upload_rejects_non_tight_tag_before_any_upload(self, package, tmp_path, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        spec = artifacts.PACKAGE_SPECS[package]
        version = artifacts.read_source_version(package)[0]
        _fake_artifacts(tmp_path, spec, version=version)
        monkeypatch.setenv(release.ENV_PUBLISH_URL, "https://upload.invalid/legacy/")
        monkeypatch.setenv(release.ENV_PUBLISH_TOKEN, "test-token")
        prefix = tags.TAG_PREFIXES[package]
        other_prefix = tags.TAG_PREFIXES["xadmin-common"]
        bad_refs = (
            ("branch", f"{prefix}{version}"),
            ("tag", f"v{version}"),
            ("tag", version),
            ("tag", f"{other_prefix}{version}"),
            ("tag", f"{prefix}{version}.1"),
            ("", f"{prefix}{version}"),
        )
        calls: list[list[str]] = []
        monkeypatch.setattr(release, "_run", lambda command: calls.append(command))
        for ref_type, ref_name in bad_refs:
            monkeypatch.setenv(tags.ENV_REF_TYPE, ref_type)
            monkeypatch.setenv(tags.ENV_REF_NAME, ref_name)
            assert release.publish_package(package, tmp_path, None, dry_run=False) == 1
            out = capsys.readouterr().out
            assert "ERROR:" in out and "真实发布" in out
        assert calls == []

    @pytest.mark.parametrize("package", NON_KERNEL)
    def test_upload_fails_fast_when_credentials_missing(self, package, tmp_path, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        spec = artifacts.PACKAGE_SPECS[package]
        version = artifacts.read_source_version(package)[0]
        _fake_artifacts(tmp_path, spec, version=version)
        monkeypatch.setenv(tags.ENV_REF_TYPE, "tag")
        monkeypatch.setenv(tags.ENV_REF_NAME, f"{tags.TAG_PREFIXES[package]}{version}")
        calls: list[list[str]] = []
        monkeypatch.setattr(release, "_run", lambda command: calls.append(command))
        assert release.publish_package(package, tmp_path, None, dry_run=False) == 1
        out = capsys.readouterr().out
        assert spec.url_secret in out and spec.token_secret in out
        assert "缺少" in out
        assert calls == []

    @pytest.mark.parametrize("package", NON_KERNEL)
    def test_upload_runs_uv_publish_only_after_all_gates(self, package, tmp_path, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        spec = artifacts.PACKAGE_SPECS[package]
        version = artifacts.read_source_version(package)[0]
        wheel, sdist = _fake_artifacts(tmp_path, spec, version=version)
        url, token = "https://upload.invalid/legacy/", "test-token"
        monkeypatch.setenv(tags.ENV_REF_TYPE, "tag")
        monkeypatch.setenv(tags.ENV_REF_NAME, f"{tags.TAG_PREFIXES[package]}{version}")
        monkeypatch.setenv(release.ENV_PUBLISH_URL, url)
        monkeypatch.setenv(release.ENV_PUBLISH_TOKEN, token)
        calls: list[list[str]] = []
        monkeypatch.setattr(release, "_run", lambda command: calls.append(command))
        assert release.publish_package(package, tmp_path, None, dry_run=False) == 0
        assert len(calls) == 1
        command = calls[0]
        assert command[:2] == ["uv", "publish"]
        assert "--dry-run" not in command
        assert str(wheel) in command and str(sdist) in command
        assert "--publish-url" in command and url in command
        assert "--check-url" in command and url in command
        assert "已上传" in capsys.readouterr().out

    def test_upload_accepts_basic_auth_and_custom_check_url(self, tmp_path, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        spec = artifacts.PACKAGE_SPECS["xadmin-cli"]
        version = artifacts.read_source_version("xadmin-cli")[0]
        _fake_artifacts(tmp_path, spec, version=version)
        url = "https://pypi.example.com/root/pypi/"
        check_url = "https://pypi.example.com/root/pypi/+simple/"
        monkeypatch.setenv(tags.ENV_REF_TYPE, "tag")
        monkeypatch.setenv(tags.ENV_REF_NAME, f"xadmin-cli-v{version}")
        monkeypatch.setenv(release.ENV_PUBLISH_URL, url)
        monkeypatch.setenv(release.ENV_PUBLISH_USERNAME, "ci-user")
        monkeypatch.setenv(release.ENV_PUBLISH_PASSWORD, "ci-pass")
        monkeypatch.setenv(release.ENV_CHECK_URL, check_url)
        calls: list[list[str]] = []
        monkeypatch.setattr(release, "_run", lambda command: calls.append(command))
        assert release.check_config("xadmin-cli", upload=True) == 0
        config_out = capsys.readouterr().out
        assert "basic-auth" in config_out
        assert "ci-user" not in config_out and "ci-pass" not in config_out
        assert release.publish_package("xadmin-cli", tmp_path, None, dry_run=False) == 0
        command = calls[0]
        assert command[command.index("--publish-url") + 1] == url
        assert command[command.index("--check-url") + 1] == check_url
        assert "ci-pass" not in " ".join(command), "Basic Auth 口令不得进入命令行参数"
        assert "ci-pass" not in capsys.readouterr().out

    def test_check_config_rejects_partial_basic_auth(self, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        monkeypatch.setenv(release.ENV_PUBLISH_URL, "https://pypi.example.com/root/pypi/")
        monkeypatch.setenv(release.ENV_PUBLISH_USERNAME, "ci-user")
        assert release.check_config("xadmin-io", upload=True) == 1
        out = capsys.readouterr().out
        assert "XADMIN_IO_PUBLISH_TOKEN" in out and release.ENV_PUBLISH_PASSWORD in out

    def test_verify_publish_command_delegates_to_verify_script(self, monkeypatch, capsys):
        calls: list[tuple[str, str, str | None]] = []

        def _fake_verify(package, version, *, index_url=None, **kwargs):
            calls.append((package, version, index_url))
            return 0

        monkeypatch.setattr(release, "verify_package", _fake_verify)
        version = artifacts.read_source_version("xadmin-io")[0]
        assert release.main(["verify-publish", "--package", "xadmin-io"]) == 0
        assert calls[-1] == ("xadmin-io", version, None)
        assert release.main(["verify-publish", "--package", "xadmin-io", "--index-url", "https://x/simple/"]) == 0
        assert calls[-1] == ("xadmin-io", version, "https://x/simple/")
        assert capsys.readouterr().out == ""

    def test_publish_rejects_tag_prefix_override_even_in_dry_run(self, tmp_path, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        spec = artifacts.PACKAGE_SPECS["xadmin-io"]
        version = artifacts.read_source_version("xadmin-io")[0]
        _fake_artifacts(tmp_path, spec, version=version)
        calls: list[list[str]] = []
        monkeypatch.setattr(release, "_run", lambda command: calls.append(command))
        assert release.publish_package("xadmin-io", tmp_path, "common-v", dry_run=True) == 1
        out = capsys.readouterr().out
        assert "tag 前缀与包不匹配" in out and calls == []

    @pytest.mark.parametrize("package", NON_KERNEL)
    def test_stale_artifacts_are_rejected_before_upload(self, package, tmp_path, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        spec = artifacts.PACKAGE_SPECS[package]
        version = artifacts.read_source_version(package)[0]
        _fake_artifacts(tmp_path, spec, version=version)
        _fake_artifacts(tmp_path, spec, version="0.9.0")
        monkeypatch.setenv(tags.ENV_REF_TYPE, "tag")
        monkeypatch.setenv(tags.ENV_REF_NAME, f"{tags.TAG_PREFIXES[package]}{version}")
        monkeypatch.setenv(release.ENV_PUBLISH_URL, "https://upload.invalid/legacy/")
        monkeypatch.setenv(release.ENV_PUBLISH_TOKEN, "test-token")
        calls: list[list[str]] = []
        monkeypatch.setattr(release, "_run", lambda command: calls.append(command))
        assert release.publish_package(package, tmp_path, None, dry_run=False) == 1
        out = capsys.readouterr().out
        assert "非当前版本" in out and "0.9.0" in out
        assert calls == []

    def test_verify_wheel_rejects_wrong_version_missing_member_host_leak_and_missing_dep(self, tmp_path):
        spec = artifacts.PACKAGE_SPECS["xadmin-devtools"]
        wrong_version, _sdist = _fake_artifacts(tmp_path / "version", spec, metadata_version="9.9.9")
        problems = artifacts.verify_wheel(wrong_version, spec, "1.0.0")
        assert any("METADATA Version 不是 1.0.0" in problem for problem in problems)

        wrong_name, _sdist = _fake_artifacts(tmp_path / "name", spec, metadata_name="xadmin-cli")
        problems = artifacts.verify_wheel(wrong_name, spec, "1.0.0")
        assert any("METADATA Name 不是 xadmin-devtools" in problem for problem in problems)

        missing, _sdist = _fake_artifacts(tmp_path / "missing", spec, omit_member="devtools/apps.py")
        problems = artifacts.verify_wheel(missing, spec, "1.0.0")
        assert any("wheel 缺少 devtools/apps.py" in problem for problem in problems)

        leaked, _sdist = _fake_artifacts(tmp_path / "leaked", spec, extra_wheel_member="server/__init__.py")
        problems = artifacts.verify_wheel(leaked, spec, "1.0.0")
        assert any("混入非本包内容" in problem and "server/" in problem for problem in problems)

        no_dep, _sdist = _fake_artifacts(tmp_path / "no-dep", spec, include_requirement=False)
        problems = artifacts.verify_wheel(no_dep, spec, "1.0.0")
        assert any("缺少锁定依赖 xadmin-common>=0.3.0,<1" in problem for problem in problems)

    def test_verify_wheel_rejects_cli_missing_console_script(self, tmp_path):
        spec = artifacts.PACKAGE_SPECS["xadmin-cli"]
        wheel, _sdist = _fake_artifacts(tmp_path, spec, include_entry_point=False)
        problems = artifacts.verify_wheel(wheel, spec, "1.0.0")
        assert any("缺少入口声明" in problem for problem in problems)

    def test_verify_sdist_rejects_wrong_project_version_and_top_level_leak(self, tmp_path):
        spec = artifacts.PACKAGE_SPECS["xadmin-io"]
        _wheel, wrong_version = _fake_artifacts(tmp_path / "version", spec, sdist_project_version="1.0.1")
        problems = artifacts.verify_sdist(wrong_version, spec, "1.0.0")
        assert any("sdist pyproject.toml 版本不是 1.0.0" in problem for problem in problems)

        _wheel, leaked = _fake_artifacts(tmp_path / "leak", spec, extra_sdist_entry="evil.py")
        problems = artifacts.verify_sdist(leaked, spec, "1.0.0")
        assert any("sdist 顶层条目异常：evil.py" in problem for problem in problems)

    def test_valid_fake_artifacts_pass_verification_for_all_packages(self, tmp_path):
        for package in NON_KERNEL:
            spec = artifacts.PACKAGE_SPECS[package]
            out_dir = tmp_path / package
            _fake_artifacts(out_dir, spec)
            _artifacts, problems = artifacts.verify_artifacts(out_dir, spec, "1.0.0")
            assert problems == [], f"{package} 合法假产物不应报错：{problems}"

    def test_check_tag_command_reads_github_env(self, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        monkeypatch.setenv(tags.ENV_REF_TYPE, "tag")
        monkeypatch.setenv(tags.ENV_REF_NAME, "xadmin-io-v1.2.3")
        assert release.check_tag("xadmin-io", "1.2.3", None) == 0
        assert "tag 门禁通过" in capsys.readouterr().out
        assert release.check_tag("xadmin-io", "1.2.3", "common-v") == 1
        assert "tag 前缀与包不匹配" in capsys.readouterr().out
        assert release.check_tag("xadmin-io", "1.2.3", "xadmin-io-v") == 0
        monkeypatch.setenv(tags.ENV_REF_NAME, "v1.2.3")
        assert release.check_tag("xadmin-io", "1.2.3", None) == 1
        assert "tag 不匹配" in capsys.readouterr().out

    def test_check_config_fails_fast_only_for_real_upload(self, monkeypatch, capsys):
        _clear_release_env(monkeypatch)
        assert release.check_config("xadmin-cli", upload=False) == 0
        assert "dry-run" in capsys.readouterr().out
        assert release.check_config("xadmin-cli", upload=True) == 1
        out = capsys.readouterr().out
        assert "XADMIN_CLI_PUBLISH_URL" in out and "XADMIN_CLI_PUBLISH_TOKEN" in out
        monkeypatch.setenv(release.ENV_PUBLISH_URL, "https://upload.invalid/legacy/")
        monkeypatch.setenv(release.ENV_PUBLISH_TOKEN, "test-token")
        assert release.check_config("xadmin-cli", upload=True) == 0
        assert "test-token" not in capsys.readouterr().out

    def test_cli_parser_defaults_to_dry_run_and_supports_explicit_flags(self):
        parser = release.build_parser()
        default_publish = parser.parse_args(["publish", "--package", "xadmin-io"])
        assert default_publish.dry_run is True
        upload = parser.parse_args(["publish", "--package", "xadmin-io", "--upload"])
        assert upload.dry_run is False
        explicit_dry = parser.parse_args(["publish", "--package", "xadmin-io", "--dry-run"])
        assert explicit_dry.dry_run is True
        default_config = parser.parse_args(["check-config", "--package", "xadmin-io"])
        assert default_config.dry_run is True

    def test_version_command_prints_source_version(self, capsys):
        assert release.main(["version", "--package", "xadmin-io"]) == 0
        assert capsys.readouterr().out.strip() == artifacts.read_source_version("xadmin-io")[0]

    def test_publish_env_drops_empty_credential_vars(self, monkeypatch):
        """空 secret（GitHub Actions 未配置）不得让 uv 误判 --username 与 --token 冲突。"""
        monkeypatch.setenv("UV_PUBLISH_TOKEN", "tok")
        monkeypatch.setenv("UV_PUBLISH_USERNAME", "")
        monkeypatch.setenv("UV_PUBLISH_PASSWORD", "   ")
        env = release._publish_env()
        assert env["UV_PUBLISH_TOKEN"] == "tok"
        assert "UV_PUBLISH_USERNAME" not in env and "UV_PUBLISH_PASSWORD" not in env
