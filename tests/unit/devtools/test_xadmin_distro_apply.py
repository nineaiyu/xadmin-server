# -*- coding: utf-8 -*-
"""``xadmin distro verify --runtime-dir`` 运行期对账与 ``xadmin distro apply`` 消费端单测."""

from __future__ import annotations

import io
import json

from django.core.management import call_command

from common.core.package import PackageRecord, load_package_manifest
from devtools.services.plugin_runtime_store import read_state
from devtools.services.xadmin_cli import distro as distro_mod
from devtools.services.xadmin_cli import distro_bundle
from devtools.services.xadmin_cli.distro import run_distro_command
from tests.unit.devtools._plugin_runtime_helpers import (
    build_plugin_archive,
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)


def _run(*args: str):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _build_lock(tmp_path, preset: str = "core"):
    target = tmp_path / "xadmin.lock"
    code, _stdout, stderr = _run("distro", "build", "--preset", preset, "--output", str(target), "--json")
    assert code == 0, stderr
    return target, json.loads(target.read_text(encoding="utf-8"))


def _sync_runtime_packages(root, lock: dict, *, skip: tuple[str, ...] = ()):
    for item in lock["packages"]:
        if item["id"] in skip:
            continue
        write_plugin(root, item["id"], version=str(item["version"]))


def _official_fixture(tmp_path, monkeypatch, module_config):
    module_config(preset="core")
    plugin_dir = write_plugin(tmp_path / "src", "acme_distro", version="1.0.0", source=plugin_source("distro-v1"))
    manifest_path = plugin_dir / "xadmin.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    data["kind"] = "official"
    manifest_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    manifest = load_package_manifest(plugin_dir)
    record = PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry="",
        manifest_path=str(manifest_path),
    )
    monkeypatch.setattr(distro_mod, "discover_package_records", lambda: [record])
    lock_path, lock = _build_lock(tmp_path, "core")
    archive = build_plugin_archive(plugin_dir, tmp_path / "artifacts" / "acme_distro-1.0.0.xadminpkg")
    return lock_path, lock, plugin_dir, archive


class TestDistroVerifyRuntimeDir:
    def test_consistent_runtime_root_passes(self, tmp_path, module_config):
        module_config(preset="core")
        lock_path, lock = _build_lock(tmp_path)
        runtime_root = tmp_path / "runtime"
        runtime_root.mkdir()
        _sync_runtime_packages(runtime_root, lock)

        code, stdout, stderr = _run("distro", "verify", str(lock_path), "--runtime-dir", str(runtime_root), "--json")

        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["drift"] == []
        assert payload["problems"] == []
        assert payload["runtime_dir"] == str(runtime_root)
        runtime = payload["runtime"]
        assert runtime["enabled_source"] == "manifests"
        assert runtime["enabled_packages"] == sorted(item["id"] for item in lock["packages"])
        assert runtime["modules_enabled"] == lock["modules"]["enabled"]
        assert "resolve_modules()" in runtime["module_source"]

        human_code, human_out, _ = _run("distro", "verify", str(lock_path), "--runtime-dir", str(runtime_root))
        assert human_code == 0
        assert "运行时根：" in human_out
        assert str(runtime_root) in human_out

    def test_consistent_runtime_root_with_enabled_state_file(self, tmp_path, module_config):
        module_config(preset="core")
        lock_path, lock = _build_lock(tmp_path)
        runtime_root = tmp_path / "runtime"
        runtime_root.mkdir()
        _sync_runtime_packages(runtime_root, lock)
        enabled_ids = sorted(item["id"] for item in lock["packages"])
        (runtime_root / ".runtime-state.json").write_text(json.dumps({"enabled": enabled_ids}), encoding="utf-8")

        code, stdout, stderr = _run("distro", "verify", str(lock_path), "--runtime-dir", str(runtime_root), "--json")

        assert code == 0, stderr
        payload = json.loads(stdout)
        runtime = payload["runtime"]
        assert runtime["state_present"] is True
        assert runtime["enabled_source"] == "file-state"
        assert runtime["enabled_packages"] == enabled_ids

    def test_module_drift_reports_438(self, tmp_path, module_config):
        module_config(preset="core")
        lock_path, lock = _build_lock(tmp_path)
        runtime_root = tmp_path / "runtime"
        runtime_root.mkdir()
        _sync_runtime_packages(runtime_root, lock)
        module_config(preset="full")

        code, stdout, stderr = _run("distro", "verify", str(lock_path), "--runtime-dir", str(runtime_root), "--json")

        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-438"
        assert payload["runtime_dir"] == str(runtime_root)
        assert any("运行时生效模块不一致" in item for item in payload["drift"])
        assert "XADM-PKG-438" in stderr

    def test_missing_package_in_runtime_root_reports_438(self, tmp_path, module_config):
        module_config(preset="core")
        lock_path, lock = _build_lock(tmp_path)
        runtime_root = tmp_path / "runtime"
        runtime_root.mkdir()
        missing_id = lock["packages"][0]["id"]
        _sync_runtime_packages(runtime_root, lock, skip=(missing_id,))

        code, stdout, stderr = _run("distro", "verify", str(lock_path), "--runtime-dir", str(runtime_root), "--json")

        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-438"
        assert any(f"运行时根缺少包 {missing_id}" in item for item in payload["drift"])
        assert "XADM-PKG-438" in stderr

    def test_missing_runtime_dir_reports_438(self, tmp_path, module_config):
        module_config(preset="core")
        lock_path, _lock = _build_lock(tmp_path)
        missing_root = tmp_path / "absent_runtime"

        code, stdout, _stderr = _run("distro", "verify", str(lock_path), "--runtime-dir", str(missing_root), "--json")

        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-438"
        assert any("运行时根目录不存在" in item for item in payload["drift"])


class TestDistroApply:
    def test_dry_run_prints_plan_without_writing(self, tmp_path, monkeypatch, module_config):
        lock_path, lock, _plugin_dir, _archive = _official_fixture(tmp_path, monkeypatch, module_config)
        runtime_root = tmp_path / "runtime"

        code, stdout, stderr = _run(
            "distro",
            "apply",
            str(lock_path),
            "--dir",
            str(runtime_root),
            "--artifacts",
            str(tmp_path / "artifacts"),
            "--dry-run",
            "--json",
        )

        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["dry_run"] is True
        assert payload["applied"] == []
        assert payload["enabled"] == []
        assert payload["plan"][0]["package_id"] == "acme_distro"
        assert payload["plan"][0]["version"] == lock["packages"][0]["version"]
        assert payload["plan"][0]["action"] == "install"
        assert not runtime_root.exists()

        human = run_distro_command(
            "apply",
            {
                "source": str(lock_path),
                "dir": str(runtime_root),
                "artifacts": str(tmp_path / "artifacts"),
                "dry_run": True,
                "json_output": False,
            },
        )
        assert human.exit_code == 0
        text = "\n".join(human.lines)
        assert "计划：" in text
        assert "acme_distro@1.0.0：install" in text
        assert not runtime_root.exists()

    def test_apply_installs_archive_and_is_idempotent(self, tmp_path, monkeypatch, module_config):
        lock_path, _lock, _plugin_dir, _archive = _official_fixture(tmp_path, monkeypatch, module_config)
        runtime_root = tmp_path / "runtime"
        shared = dict(
            source=str(lock_path),
            dir=str(runtime_root),
            artifacts=str(tmp_path / "artifacts"),
            json_output=True,
        )

        first = run_distro_command("apply", shared)
        assert first.exit_code == 0, first.error_lines
        assert first.payload["ok"] is True
        assert first.payload["applied"][0]["package_id"] == "acme_distro"
        assert first.payload["applied"][0]["status"] == "installed"
        assert first.payload["enabled"] == []
        installed_manifest = runtime_root / "acme_distro" / "xadmin.json"
        assert installed_manifest.is_file()
        assert json.loads(installed_manifest.read_text(encoding="utf-8"))["id"] == "acme_distro"
        assert read_state(runtime_root)["enabled"] == []

        second = run_distro_command("apply", shared)
        assert second.exit_code == 0, second.error_lines
        assert second.payload["applied"][0]["status"] == "skipped"
        assert second.payload["applied"][0]["reason"] == "同版本已安装"
        assert second.payload["enabled"] == []

        v2_dir = write_plugin(tmp_path / "src_v2", "acme_distro", version="1.1.0", source=plugin_source("distro-v2"))
        v2_manifest_path = v2_dir / "xadmin.json"
        v2_data = json.loads(v2_manifest_path.read_text(encoding="utf-8"))
        v2_data["kind"] = "official"
        v2_manifest_path.write_text(json.dumps(v2_data, ensure_ascii=False), encoding="utf-8")
        build_plugin_archive(v2_dir, tmp_path / "artifacts_v2" / "acme_distro-1.1.0.xadminpkg")
        v2_manifest = load_package_manifest(v2_dir)
        record_v2 = PackageRecord(
            manifest=v2_manifest,
            source="xadmin.json",
            entry="",
            manifest_path=str(v2_manifest_path),
        )
        monkeypatch.setattr(distro_mod, "discover_package_records", lambda: [record_v2])
        (tmp_path / "v2").mkdir(exist_ok=True)
        v2_lock_path, _v2_lock = _build_lock(tmp_path / "v2", "core")
        upgraded = run_distro_command(
            "apply",
            {
                "source": str(v2_lock_path),
                "dir": str(runtime_root),
                "artifacts": str(tmp_path / "artifacts_v2"),
                "json_output": True,
            },
        )
        assert upgraded.exit_code == 0, upgraded.error_lines
        assert upgraded.payload["applied"][0]["status"] == "upgraded"
        assert json.loads(installed_manifest.read_text(encoding="utf-8"))["version"] == "1.1.0"

    def test_apply_enable_installs_and_enables(self, tmp_path, monkeypatch, module_config):
        lock_path, _lock, _plugin_dir, _archive = _official_fixture(tmp_path, monkeypatch, module_config)
        runtime_root = tmp_path / "runtime"

        result = run_distro_command(
            "apply",
            {
                "source": str(lock_path),
                "dir": str(runtime_root),
                "artifacts": str(tmp_path / "artifacts"),
                "enable": True,
                "json_output": True,
            },
        )

        assert result.exit_code == 0, result.error_lines
        assert result.payload["ok"] is True
        assert result.payload["enabled"] == ["acme_distro"]
        assert result.payload["applied"][0]["enabled"] is True
        assert read_state(runtime_root)["enabled"] == ["acme_distro"]

    def test_apply_rejects_drifted_lock_with_438(self, tmp_path, monkeypatch, module_config):
        lock_path, lock, _plugin_dir, _archive = _official_fixture(tmp_path, monkeypatch, module_config)
        lock["packages"][0]["version"] = "9.9.9"
        lock_path.write_text(json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        runtime_root = tmp_path / "runtime"

        code, stdout, stderr = _run(
            "distro",
            "apply",
            str(lock_path),
            "--dir",
            str(runtime_root),
            "--artifacts",
            str(tmp_path / "artifacts"),
            "--json",
        )

        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-438"
        assert payload["drift"]
        assert payload["applied"] == []
        assert "XADM-PKG-438" in stderr
        assert not (runtime_root / "acme_distro").exists()

    def test_apply_rejects_missing_archive(self, tmp_path, monkeypatch, module_config):
        lock_path, _lock, _plugin_dir, archive = _official_fixture(tmp_path, monkeypatch, module_config)
        archive.unlink()
        runtime_root = tmp_path / "runtime"

        code, stdout, stderr = _run(
            "distro",
            "apply",
            str(lock_path),
            "--dir",
            str(runtime_root),
            "--artifacts",
            str(tmp_path / "artifacts"),
            "--json",
        )

        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-401"
        assert "缺少锁内包 acme_distro" in payload["problems"][0]["message"]
        assert payload["applied"] == []
        assert "XADM-PKG-401" in stderr
        assert not (runtime_root / "acme_distro").exists()

    def test_apply_bundle_and_directory_sources(self, tmp_path, monkeypatch, module_config):
        lock_path, _lock, _plugin_dir, _archive = _official_fixture(tmp_path, monkeypatch, module_config)
        bundle_path = tmp_path / "offline.tar.gz"
        exported = distro_bundle.export_bundle(lock_path, bundle_path, tmp_path / "artifacts")
        assert exported.exit_code == 0, exported.error_lines

        runtime_bundle = tmp_path / "runtime_bundle"
        code, stdout, stderr = _run("distro", "apply", str(bundle_path), "--dir", str(runtime_bundle), "--json")
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["applied"][0]["status"] == "installed"
        assert (runtime_bundle / "acme_distro" / "xadmin.json").is_file()

        bundle_dir = tmp_path / "bundle_dir"
        (bundle_dir / "artifacts").mkdir(parents=True)
        (bundle_dir / "xadmin.lock").write_text(lock_path.read_text(encoding="utf-8"), encoding="utf-8")
        (bundle_dir / "artifacts" / "acme_distro-1.0.0.xadminpkg").write_bytes(
            (tmp_path / "artifacts" / "acme_distro-1.0.0.xadminpkg").read_bytes()
        )
        runtime_dir = tmp_path / "runtime_dir"
        result = run_distro_command("apply", {"source": str(bundle_dir), "dir": str(runtime_dir), "json_output": True})
        assert result.exit_code == 0, result.error_lines
        assert result.payload["applied"][0]["status"] == "installed"
        assert (runtime_dir / "acme_distro" / "xadmin.json").is_file()

    def test_apply_requires_source_and_dir(self):
        result = run_distro_command("apply", {"json_output": True})
        assert result.exit_code == 1
        assert result.payload["ok"] is False
        assert {item["code"] for item in result.payload["problems"]} == {"XADM-PKG-001"}
        assert result.payload["applied"] == []
        assert result.payload["enabled"] == []

    def test_apply_cli_parser_wires_options(self, tmp_path, monkeypatch, module_config):
        lock_path, _lock, _plugin_dir, _archive = _official_fixture(tmp_path, monkeypatch, module_config)
        runtime_root = tmp_path / "runtime_cli"

        code, stdout, stderr = _run(
            "distro",
            "apply",
            str(lock_path),
            "--dir",
            str(runtime_root),
            "--artifacts",
            str(tmp_path / "artifacts"),
            "--enable",
            "--json",
        )

        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["enable"] is True
        assert payload["enabled"] == ["acme_distro"]
        assert read_state(runtime_root)["enabled"] == ["acme_distro"]
