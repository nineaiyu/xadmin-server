# -*- coding: utf-8 -*-
"""``xadmin distro plan / build / verify`` 单测：锁结构、漂移检测、错误码与 JSON 纯度。"""

import hashlib
import io
import json

import pytest
from django.core.management import call_command

from common.core.modules import preview_modules
from common.core.package import discover_package_records, host_version, manifest_to_dict
from common.plugin_sdk import PLUGIN_SDK_VERSION


def _run(*args):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _canonical_checksum(manifest):
    text = json.dumps(manifest_to_dict(manifest), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _plan_lock(*args):
    code, stdout, stderr = _run("distro", "plan", *args, "--json")
    assert code == 0, stderr
    return json.loads(stdout)["lock"]


def _build_lock(tmp_path, *args):
    target = tmp_path / "xadmin.lock"
    code, stdout, stderr = _run("distro", "build", *args, "--output", str(target), "--json")
    assert code == 0, stderr
    return target, json.loads(stdout)


def test_plan_json_full_matches_resolution_and_checksums(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("distro", "plan", "--preset", "full", "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert set(payload) == {"ok", "lock", "problems", "output"}
    assert payload["ok"] is True
    assert payload["output"] is None
    assert payload["problems"] == []
    lock = payload["lock"]
    assert lock["schemaVersion"] == 1
    assert lock["preset"] == "full"
    assert lock["hostVersion"] == host_version()
    assert lock["sdk"] == {"backend": PLUGIN_SDK_VERSION}
    assert lock["overrides"] == {"enable": [], "disable": []}
    resolution = preview_modules(preset="full", enable=(), disable=())
    assert lock["modules"]["enabled"] == sorted(resolution.enabled)
    assert lock["modules"]["disabled"] == sorted(resolution.disabled)
    ids = [item["id"] for item in lock["packages"]]
    assert ids == sorted(ids)
    manifests = {record.manifest.id: record.manifest for record in discover_package_records()}
    for item in lock["packages"]:
        manifest = manifests[item["id"]]
        assert item["kind"] == "official"
        assert item["version"] == manifest.version
        assert item["modules"] == sorted(module.id for module in manifest.modules)
        assert item["checksum"] == _canonical_checksum(manifest)
    assert "message" in ids


def test_plan_core_and_standard_filter_packages(module_config):
    module_config(preset="full")
    for preset in ("core", "standard"):
        lock = _plan_lock("--preset", preset)
        resolution = preview_modules(preset=preset, enable=(), disable=())
        assert lock["preset"] == preset
        assert lock["modules"]["enabled"] == sorted(resolution.enabled)
        assert lock["modules"]["disabled"] == sorted(resolution.disabled)
        enabled = set(lock["modules"]["enabled"])
        for item in lock["packages"]:
            assert not item["modules"] or set(item["modules"]) & enabled
        if preset == "core":
            assert "message" not in {item["id"] for item in lock["packages"]}
        else:
            assert "approval" in {item["id"] for item in lock["packages"]}
            assert "message" not in {item["id"] for item in lock["packages"]}


def test_plan_enable_disable_overrides(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run(
        "distro", "plan", "--preset", "full", "--enable", "webhook demo", "--disable", "chat", "--json"
    )
    assert code == 0
    lock = json.loads(stdout)["lock"]
    assert lock["overrides"] == {"enable": ["demo", "webhook"], "disable": ["chat"]}
    resolution = preview_modules(preset="full", enable=("webhook", "demo"), disable=("chat",))
    assert lock["modules"]["enabled"] == sorted(resolution.enabled)
    assert lock["modules"]["disabled"] == sorted(resolution.disabled)
    assert "chat" in lock["modules"]["disabled"]

    lock = _plan_lock("--preset", "core", "--enable", "devtools,demo")
    assert lock["overrides"]["enable"] == ["demo", "devtools"]
    enabled = set(lock["modules"]["enabled"])
    assert {"demo", "devtools"} <= enabled
    assert "approval" not in enabled


def test_plan_illegal_combinations_report_103(module_config):
    module_config(preset="full")
    for args in (
        ("--preset", "full", "--disable", "core_rbac"),
        ("--preset", "core", "--enable", "ai"),
        ("--preset", "full", "--enable", "ghost"),
    ):
        code, stdout, stderr = _run("distro", "plan", *args, "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["lock"] is None
        assert payload["problems"][0]["code"] == "XADM-PKG-103"
        assert payload["problems"][0]["message"].startswith("模块组合非法")
        assert "XADM-PKG-103" in stderr

        code, stdout, stderr = _run("distro", "plan", *args)
        assert code == 1
        assert stdout == ""
        assert "XADM-PKG-103" in stderr


def test_build_writes_stable_lock_and_rejects_overwrite(tmp_path, module_config):
    module_config(preset="full")
    target, payload = _build_lock(tmp_path, "--preset", "core")
    lock = payload["lock"]
    assert payload["ok"] is True
    assert payload["output"] == str(target)
    assert payload["problems"] == []
    expected_text = json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert target.read_text(encoding="utf-8") == expected_text
    plan_lock = _plan_lock("--preset", "core")
    assert lock == plan_lock

    original = target.read_bytes()
    code, stdout, stderr = _run("distro", "build", "--preset", "full", "--output", str(target), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["output"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-421"
    assert target.read_bytes() == original
    assert "XADM-PKG-421" in stderr

    code, stdout, _stderr = _run("distro", "build", "--preset", "full", "--output", str(target), "--force", "--json")
    assert code == 0
    assert json.loads(stdout)["output"] == str(target)
    assert target.read_text(encoding="utf-8") != original.decode("utf-8")


def test_build_write_failure_reports_001(tmp_path, module_config):
    module_config(preset="full")
    missing_parent = tmp_path / "absent" / "xadmin.lock"
    code, stdout, stderr = _run("distro", "build", "--preset", "core", "--output", str(missing_parent), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["output"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "XADM-PKG-001" in stderr


def test_verify_passes_and_human_output(tmp_path, module_config):
    module_config(preset="full")
    target, built = _build_lock(tmp_path, "--preset", "core")

    code, stdout, _stderr = _run("distro", "verify", str(target), "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert set(payload) == {"ok", "lock", "drift", "problems"}
    assert payload == {"ok": True, "lock": built["lock"], "drift": [], "problems": []}

    code, stdout, _stderr = _run("distro", "verify", str(target))
    assert code == 0
    assert "通过" in stdout
    assert "preset=core" in stdout


def _mutate_version(lock):
    lock["packages"][0]["version"] = "9.9.9"


def _mutate_checksum(lock):
    lock["packages"][0]["checksum"] = "0" * 64


def _mutate_package_set(lock):
    lock["packages"] = lock["packages"][1:]


def _mutate_modules(lock):
    lock["modules"]["enabled"] = lock["modules"]["enabled"][1:]


@pytest.mark.parametrize(
    "mutator, marker",
    [
        (_mutate_version, "版本不一致"),
        (_mutate_checksum, "清单指纹不一致"),
        (_mutate_package_set, "包集合不一致"),
        (_mutate_modules, "modules.enabled"),
    ],
)
def test_verify_detects_drift_with_438(tmp_path, module_config, mutator, marker):
    module_config(preset="full")
    target, _built = _build_lock(tmp_path, "--preset", "core")
    lock = json.loads(target.read_text(encoding="utf-8"))
    mutator(lock)
    target.write_text(json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    code, stdout, stderr = _run("distro", "verify", str(target), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["lock"] == lock
    assert payload["drift"]
    assert any(marker in item for item in payload["drift"])
    assert payload["problems"][0]["code"] == "XADM-PKG-438"
    assert "XADM-PKG-438" in stderr
    assert any(marker in line for line in stderr.splitlines())


def test_verify_bad_lock_file_reports_406(tmp_path, module_config):
    module_config(preset="full")
    cases = {
        "bad.json": "{not json",
        "top-level.json": "[]",
        "schema.json": json.dumps({"schemaVersion": 2, "preset": "full"}),
        "missing.json": json.dumps(
            {
                "schemaVersion": 1,
                "preset": "full",
                "hostVersion": "5.1.1",
                "sdk": {"backend": "1"},
                "overrides": {"enable": [], "disable": []},
                "modules": {"enabled": [], "disabled": []},
            }
        ),
        "bad-package.json": json.dumps(
            {
                "schemaVersion": 1,
                "preset": "full",
                "hostVersion": "5.1.1",
                "sdk": {"backend": "1"},
                "overrides": {"enable": [], "disable": []},
                "modules": {"enabled": [], "disabled": []},
                "packages": [{"id": "x", "kind": "official", "checksum": "abc", "modules": []}],
            }
        ),
    }
    for name, content in cases.items():
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")
        code, stdout, stderr = _run("distro", "verify", str(path), "--json")
        assert code == 1, name
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["lock"] is None
        assert payload["drift"] == []
        assert payload["problems"][0]["code"] == "XADM-PKG-406"
        assert "XADM-PKG-406" in stderr

    code, stdout, stderr = _run("distro", "verify", str(tmp_path / "absent.lock"), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-406"
    assert "XADM-PKG-406" in stderr


def test_plan_consistent_with_module_list(module_config):
    module_config(preset="full")
    code, stdout, _stderr = _run("module", "list", "--preset", "full", "--disable", "chat", "--json")
    assert code == 0
    modules = json.loads(stdout)["modules"]
    enabled = sorted(item["id"] for item in modules if item["enabled"])
    disabled = sorted(item["id"] for item in modules if not item["enabled"])

    lock = _plan_lock("--preset", "full", "--disable", "chat")
    assert lock["modules"]["enabled"] == enabled
    assert lock["modules"]["disabled"] == disabled


def test_plan_package_disable_excludes_packages_and_records_field(module_config):
    module_config(preset="full")
    lock = _plan_lock("--preset", "full", "--package-disable", "open_platform")
    assert lock["packageDisable"] == ["open_platform"]
    ids = {item["id"] for item in lock["packages"]}
    assert "open_platform" not in ids
    assert "integrations" in ids
    assert "open_platform" in lock["modules"]["disabled"]
    assert "webhook" in lock["modules"]["disabled"]


def test_plan_package_disable_invalid_reports_103(module_config):
    module_config(preset="full")
    for value, marker in (("system", "不可摘除包"), ("approval", "被已装配包")):
        code, stdout, stderr = _run("distro", "plan", "--preset", "full", "--package-disable", value, "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["lock"] is None
        assert payload["problems"][0]["code"] == "XADM-PKG-103"
        assert payload["problems"][0]["message"].startswith("包摘除配置非法")
        assert marker in payload["problems"][0]["message"]
        assert "XADM-PKG-103" in stderr


def test_verify_detects_package_disable_drift(tmp_path, module_config):
    module_config(preset="full")
    target, _built = _build_lock(tmp_path, "--preset", "full", "--package-disable", "open_platform")
    lock = json.loads(target.read_text(encoding="utf-8"))
    lock["packageDisable"] = []
    target.write_text(json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    code, stdout, stderr = _run("distro", "verify", str(target), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-438"
    assert any("open_platform" in item or "包集合" in item for item in payload["drift"])
    assert "XADM-PKG-438" in stderr


def test_verify_accepts_legacy_lock_without_package_disable(tmp_path, module_config):
    module_config(preset="full")
    target, _built = _build_lock(tmp_path, "--preset", "core")
    lock = json.loads(target.read_text(encoding="utf-8"))
    lock.pop("packageDisable", None)
    target.write_text(json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    code, stdout, _stderr = _run("distro", "verify", str(target), "--json")
    assert code == 0
    assert json.loads(stdout)["ok"] is True
