# -*- coding: utf-8 -*-
"""``xadmin distro export / inspect`` 单测：离线介质确定性、制品打包、篡改检测与问题码."""

from __future__ import annotations

import io
import json
import tarfile

from django.core.management import call_command

from common.core.package import discover_package_records
from devtools.services.xadmin_cli import distro_bundle
from devtools.services.xadmin_cli.distro import run_distro_command


def _run(*args):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _build_lock(tmp_path, *args):
    target = tmp_path / "xadmin.lock"
    code, _stdout, stderr = _run("distro", "build", *args, "--output", str(target), "--json")
    assert code == 0, stderr
    return target


def _read_entries(path):
    entries = {}
    with tarfile.open(path, mode="r:gz") as archive:
        for member in archive.getmembers():
            if member.isfile():
                extracted = archive.extractfile(member)
                assert extracted is not None
                entries[member.name] = extracted.read()
    return entries


def _write_entries(path, entries):
    with tarfile.open(path, mode="w:gz") as archive:
        for name in sorted(entries):
            data = entries[name]
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


def _manifest(entries):
    return json.loads(entries["bundle-manifest.json"].decode("utf-8"))


def _write_manifest(entries, manifest):
    entries["bundle-manifest.json"] = (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def test_export_and_inspect_bundle_with_packages_and_artifacts(tmp_path, module_config):
    module_config(preset="full")
    lock_path = _build_lock(tmp_path, "--preset", "core")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    locked_id = lock["packages"][0]["id"]
    locked_artifact = f"{locked_id}-1.0.0.xadminpkg"
    (artifacts_dir / locked_artifact).write_bytes(b"artifact-a")
    (artifacts_dir / "other.xadminpkg").write_bytes(b"artifact-b")
    (artifacts_dir / "ignored.txt").write_text("ignored", encoding="utf-8")
    bundle_path = tmp_path / "offline.tar.gz"

    result = distro_bundle.export_bundle(lock_path, bundle_path, artifacts_dir)

    assert result.exit_code == 0, result.error_lines
    payload = result.payload
    assert payload["ok"] is True
    assert payload["output"] == str(bundle_path)
    assert payload["bytes"] == bundle_path.stat().st_size
    assert len(payload["sha256"]) == 64
    files = set(payload["files"])
    assert {"xadmin.lock", "bundle-manifest.json", f"artifacts/{locked_artifact}"} <= files
    assert "artifacts/other.xadminpkg" not in files
    assert "artifacts/ignored.txt" not in files
    assert payload["skipped_artifacts"] == ["other.xadminpkg（未匹配锁内包 id，已跳过）"]
    assert any("other.xadminpkg" in item for item in payload["warnings"])
    records = {record.manifest.id: record for record in discover_package_records()}
    expected_manifests = {
        f"packages/{item['id']}/xadmin.json"
        for item in lock["packages"]
        if item["id"] in records and records[item["id"]].manifest_path
    }
    assert expected_manifests <= files
    assert {item["package_id"] for item in payload["artifacts"]} == {locked_id}
    assert payload["lock"]["preset"] == "core"
    assert payload["lock"]["packageCount"] == len(lock["packages"])

    entries = _read_entries(bundle_path)
    manifest = _manifest(entries)
    assert manifest["schemaVersion"] == 1
    assert manifest["lock"]["sha256"] == distro_bundle._sha256_hex(entries["xadmin.lock"])
    recorded = {item["path"]: item for item in manifest["files"]}
    assert set(recorded) == set(entries) - {"bundle-manifest.json"}
    for path, item in recorded.items():
        assert item["sha256"] == distro_bundle._sha256_hex(entries[path])
        assert item["size"] == len(entries[path])
    assert all(item["present"] for item in manifest["packages"])

    inspected = run_distro_command("inspect", {"bundle_path": str(bundle_path), "json_output": True})
    assert inspected.exit_code == 0, inspected.error_lines
    assert inspected.lines == []
    inspect_payload = inspected.payload
    assert inspect_payload["ok"] is True
    assert inspect_payload["verified"] is True
    assert inspect_payload["bundle"] == str(bundle_path)
    assert inspect_payload["lock"]["preset"] == "core"
    assert inspect_payload["lock"]["packageCount"] == len(lock["packages"])
    assert inspect_payload["lock"]["packageIds"] == sorted(item["id"] for item in lock["packages"])
    assert inspect_payload["lock"]["enabledModules"] == lock["modules"]["enabled"]
    assert inspect_payload["lock"]["disabledModules"] == lock["modules"]["disabled"]
    assert len(inspect_payload["artifacts"]) == 1
    assert len(inspect_payload["files"]) == len(entries)
    assert json.loads(json.dumps(inspect_payload)) == inspect_payload

    human = run_distro_command("inspect", {"bundle_path": str(bundle_path), "json_output": False})
    assert human.exit_code == 0
    text = "\n".join(human.lines)
    assert "通过" in text
    assert "preset=core" in text
    assert "制品：1 个" in text


def test_export_bundle_is_deterministic(tmp_path, module_config):
    module_config(preset="full")
    lock_path = _build_lock(tmp_path, "--preset", "core")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    locked_id = lock["packages"][0]["id"]
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    (artifacts_dir / f"{locked_id}-1.0.0.xadminpkg").write_bytes(b"same-bytes")
    first = tmp_path / "first.tar.gz"
    second = tmp_path / "second.tar.gz"

    first_result = distro_bundle.export_bundle(lock_path, first, artifacts_dir)
    second_result = distro_bundle.export_bundle(lock_path, second, artifacts_dir)

    assert first_result.exit_code == 0
    assert second_result.exit_code == 0
    assert first.read_bytes() == second.read_bytes()
    assert first_result.payload["sha256"] == second_result.payload["sha256"]
    assert first_result.payload["bytes"] == second_result.payload["bytes"]


def test_export_via_dispatch_and_human_lines(tmp_path, module_config):
    module_config(preset="full")
    lock_path = _build_lock(tmp_path, "--preset", "core")
    bundle_path = tmp_path / "offline.tar.gz"

    result = run_distro_command(
        "export",
        {"lock_path": str(lock_path), "output": str(bundle_path), "json_output": True},
    )
    assert result.exit_code == 0, result.error_lines
    assert result.payload["ok"] is True
    assert result.lines == []

    human = run_distro_command(
        "export",
        {"lock_path": str(lock_path), "output": str(bundle_path), "force": True, "json_output": False},
    )
    assert human.exit_code == 0
    text = "\n".join(human.lines)
    assert "已写出离线介质" in text
    assert "sha256：" in text
    assert "文件：" in text


def test_export_rejects_existing_output_and_missing_artifacts_dir(tmp_path, module_config):
    module_config(preset="full")
    lock_path = _build_lock(tmp_path, "--preset", "core")
    bundle_path = tmp_path / "offline.tar.gz"
    bundle_path.write_bytes(b"existing")

    blocked = distro_bundle.export_bundle(lock_path, bundle_path)
    assert blocked.exit_code == 1
    assert blocked.payload["ok"] is False
    assert blocked.payload["problems"][0]["code"] == "XADM-PKG-421"
    assert bundle_path.read_bytes() == b"existing"

    forced = distro_bundle.export_bundle(lock_path, bundle_path, force=True)
    assert forced.exit_code == 0
    assert bundle_path.read_bytes() != b"existing"

    missing_dir = tmp_path / "absent"
    failed = distro_bundle.export_bundle(lock_path, tmp_path / "other.tar.gz", missing_dir)
    assert failed.exit_code == 1
    assert failed.payload["problems"][0]["code"] == "XADM-PKG-401"
    assert not (tmp_path / "other.tar.gz").exists()


def test_export_missing_or_invalid_lock_reports_406(tmp_path):
    missing = tmp_path / "absent.lock"
    result = distro_bundle.export_bundle(missing, tmp_path / "out.tar.gz")
    assert result.exit_code == 1
    assert result.payload["ok"] is False
    assert result.payload["output"] is None
    assert result.payload["problems"][0]["code"] == "XADM-PKG-406"
    assert not (tmp_path / "out.tar.gz").exists()

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    result = distro_bundle.export_bundle(bad_json, tmp_path / "out2.tar.gz")
    assert result.exit_code == 1
    assert result.payload["problems"][0]["code"] == "XADM-PKG-406"

    bad_schema = tmp_path / "bad-schema.lock"
    bad_schema.write_text(json.dumps({"schemaVersion": 2, "preset": "core"}), encoding="utf-8")
    result = distro_bundle.export_bundle(bad_schema, tmp_path / "out3.tar.gz")
    assert result.exit_code == 1
    assert result.payload["problems"][0]["code"] == "XADM-PKG-406"

    lock, problems = distro_bundle.verify_lock(missing)
    assert lock is None
    assert problems[0].code == "XADM-PKG-406"

    dispatched = run_distro_command("export", {"json_output": True})
    assert dispatched.exit_code == 1
    assert {item["code"] for item in dispatched.payload["problems"]} == {"XADM-PKG-001"}
    inspected = run_distro_command("inspect", {"json_output": True})
    assert inspected.exit_code == 1
    assert inspected.payload["problems"][0]["code"] == "XADM-PKG-001"


def test_inspect_detects_tampered_file_size_and_manifest(tmp_path, module_config):
    module_config(preset="full")
    lock_path = _build_lock(tmp_path, "--preset", "core")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    artifact_name = f"{lock['packages'][0]['id']}-1.0.0.xadminpkg"
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    (artifacts_dir / artifact_name).write_bytes(b"payload")
    bundle_path = tmp_path / "offline.tar.gz"
    assert distro_bundle.export_bundle(lock_path, bundle_path, artifacts_dir).exit_code == 0
    original = _read_entries(bundle_path)

    tampered = dict(original)
    tampered[f"artifacts/{artifact_name}"] = b"PAYLOAD"
    _write_entries(bundle_path, tampered)
    result = distro_bundle.inspect_bundle(bundle_path)
    assert result.exit_code == 1
    assert result.payload["ok"] is False
    assert result.payload["verified"] is False
    assert any(
        item["code"] == "XADM-PKG-402" and "摘要不一致" in item["message"] for item in result.payload["problems"]
    )

    resized = dict(original)
    resized[f"artifacts/{artifact_name}"] = b"payload-longer"
    _write_entries(bundle_path, resized)
    result = distro_bundle.inspect_bundle(bundle_path)
    assert result.exit_code == 1
    assert any("大小不一致" in item["message"] for item in result.payload["problems"])

    bad_manifest = dict(original)
    manifest = _manifest(bad_manifest)
    manifest["files"][0]["sha256"] = "0" * 64
    _write_manifest(bad_manifest, manifest)
    _write_entries(bundle_path, bad_manifest)
    result = distro_bundle.inspect_bundle(bundle_path)
    assert result.exit_code == 1
    assert result.payload["problems"][0]["code"] == "XADM-PKG-402"


def test_inspect_detects_missing_extra_and_corrupt_lock(tmp_path, module_config):
    module_config(preset="full")
    lock_path = _build_lock(tmp_path, "--preset", "core")
    bundle_path = tmp_path / "offline.tar.gz"
    assert distro_bundle.export_bundle(lock_path, bundle_path).exit_code == 0
    original = _read_entries(bundle_path)

    missing_lock = {name: data for name, data in original.items() if name != "xadmin.lock"}
    _write_entries(bundle_path, missing_lock)
    result = distro_bundle.inspect_bundle(bundle_path)
    assert result.exit_code == 1
    assert any(
        item["code"] == "XADM-PKG-401" and "缺少 xadmin.lock" in item["message"] for item in result.payload["problems"]
    )

    missing_manifest = {name: data for name, data in original.items() if name != "bundle-manifest.json"}
    _write_entries(bundle_path, missing_manifest)
    result = distro_bundle.inspect_bundle(bundle_path)
    assert result.exit_code == 1
    assert result.payload["problems"][0]["code"] == "XADM-PKG-401"
    assert "缺少 bundle-manifest.json" in result.payload["problems"][0]["message"]

    extra = dict(original)
    extra["extra.txt"] = b"unexpected"
    _write_entries(bundle_path, extra)
    result = distro_bundle.inspect_bundle(bundle_path)
    assert result.exit_code == 1
    assert any(
        item["code"] == "XADM-PKG-402" and "未登记文件" in item["message"] for item in result.payload["problems"]
    )

    corrupt = dict(original)
    corrupt["xadmin.lock"] = b"{broken"
    manifest = _manifest(corrupt)
    for item in manifest["files"]:
        if item["path"] == "xadmin.lock":
            item["sha256"] = distro_bundle._sha256_hex(corrupt["xadmin.lock"])
            item["size"] = len(corrupt["xadmin.lock"])
    _write_manifest(corrupt, manifest)
    _write_entries(bundle_path, corrupt)
    result = distro_bundle.inspect_bundle(bundle_path)
    assert result.exit_code == 1
    assert result.payload["problems"][0]["code"] == "XADM-PKG-406"
    assert "xadmin.lock" in result.payload["problems"][0]["message"]


def test_inspect_invalid_bundle_and_manifest_structure(tmp_path):
    missing = distro_bundle.inspect_bundle(tmp_path / "absent.tar.gz")
    assert missing.exit_code == 1
    assert missing.payload["problems"][0]["code"] == "XADM-PKG-401"

    not_archive = tmp_path / "not.tar.gz"
    not_archive.write_bytes(b"not a tar")
    result = distro_bundle.inspect_bundle(not_archive)
    assert result.exit_code == 1
    assert result.payload["problems"][0]["code"] == "XADM-PKG-401"

    bad_manifest = tmp_path / "bad-manifest.tar.gz"
    _write_entries(bad_manifest, {"xadmin.lock": b"{}", "bundle-manifest.json": b"{bad"})
    result = distro_bundle.inspect_bundle(bad_manifest)
    assert result.exit_code == 1
    assert result.payload["problems"][0]["code"] == "XADM-PKG-401"

    no_files = tmp_path / "no-files.tar.gz"
    _write_entries(
        no_files,
        {"xadmin.lock": b"{}", "bundle-manifest.json": json.dumps({"schemaVersion": 1}).encode("utf-8")},
    )
    result = distro_bundle.inspect_bundle(no_files)
    assert result.exit_code == 1
    assert result.payload["problems"][0]["code"] == "XADM-PKG-401"
    assert "files" in result.payload["problems"][0]["message"]
