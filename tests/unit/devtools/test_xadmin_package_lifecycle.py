# -*- coding: utf-8 -*-
"""``xadmin package upgrade / remove`` 单测：计划 JSON、问题码、执行调用、确认码与配置写回。"""

import io
import json

import pytest
import yaml
from django.core.management import call_command

from common.core.package import BackendDeclaration, PackageManifest, PackageRecord
from devtools.services.xadmin_cli import package_lifecycle as lifecycle


def _run(*args):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _manifest_payload(version="1.1.0", **overrides):
    payload = {
        "schemaVersion": 2,
        "id": "acme-demo",
        "name": "Acme Demo",
        "version": version,
        "kind": "third-party",
        "backend": {"apps": ["acme_demo"]},
        "seeds": ["seeds"],
    }
    payload.update(overrides)
    return payload


def _write_package(root, payload=None):
    root.mkdir(parents=True, exist_ok=True)
    (root / "xadmin.json").write_text(
        json.dumps(payload if payload is not None else _manifest_payload(), ensure_ascii=False),
        encoding="utf-8",
    )
    return root


def _record(package_id="acme-demo", version="1.0.0", apps=("acme_demo",), name="Acme Demo"):
    manifest = PackageManifest(
        id=package_id,
        name=name,
        version=version,
        kind="third-party",
        backend=BackendDeclaration(apps=tuple(apps)),
    )
    return PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry=package_id,
        manifest_path=f"/tmp/installed/{package_id}/xadmin.json",
        registered=True,
    )


def _demo_record():
    return _record(package_id="demo", version="1.0.0", apps=("demo",), name="演示应用")


def _write_config(tmp_path, text):
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8")
    return path


class _FakeLogger:
    """捕获审计日志调用（不依赖真实 logging 配置）。"""

    def __init__(self):
        self.messages = []

    def info(self, message, *args):
        self.messages.append(message % args if args else message)


# ---------------------------------------------------------------- upgrade


def test_upgrade_dry_run_json_plan_and_purity(monkeypatch, tmp_path):
    root = _write_package(tmp_path / "acme")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record()])
    monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: pytest.fail("dry-run 不应执行命令"))

    code, stdout, stderr = _run("package", "upgrade", str(root), "--dry-run", "--json")

    assert code == 0, stderr
    assert stdout.strip().startswith("{") and stdout.strip().endswith("}")
    payload = json.loads(stdout)
    assert set(payload) == {
        "ok",
        "package_id",
        "from_version",
        "to_version",
        "dry_run",
        "steps",
        "problems",
    }
    assert payload["ok"] is True
    assert payload["package_id"] == "acme-demo"
    assert payload["from_version"] == "1.0.0"
    assert payload["to_version"] == "1.1.0"
    assert payload["dry_run"] is True
    assert payload["problems"] == []
    assert [step["step"] for step in payload["steps"]] == ["validate", "contracts", "migrate", "seeds"]
    assert [step["status"] for step in payload["steps"]] == ["planned"] * 4
    by_step = {step["step"]: step for step in payload["steps"]}
    assert by_step["validate"]["detail"] == "清单字段与宿主/SDK 兼容"
    assert by_step["contracts"]["detail"] == "契约/依赖闭合"
    assert by_step["migrate"]["apps"] == ["acme_demo"]
    assert by_step["seeds"]["paths"] == ["seeds"]


def test_upgrade_missing_installed_record_returns_301(monkeypatch, tmp_path):
    root = _write_package(tmp_path / "acme")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record("other-pkg", apps=("other_app",))])

    code, stdout, stderr = _run("package", "upgrade", str(root), "--dry-run", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["package_id"] == "acme-demo"
    assert payload["from_version"] == ""
    assert payload["to_version"] == "1.1.0"
    assert payload["steps"] == []
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert "XADM-PKG-301" in stderr


def test_upgrade_host_incompatible_returns_206(monkeypatch, tmp_path):
    root = _write_package(tmp_path / "acme", _manifest_payload(host=">=9,<10"))
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record()])
    monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: pytest.fail("校验失败不应执行命令"))

    code, stdout, stderr = _run("package", "upgrade", str(root), "--dry-run", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["steps"] == []
    assert [problem["code"] for problem in payload["problems"]] == ["XADM-PKG-206"]
    assert payload["problems"][0]["package"] == "acme-demo"
    assert "XADM-PKG-206" in stderr


def test_upgrade_dependency_and_contract_problems_203_205(monkeypatch, tmp_path):
    payload = _manifest_payload(
        requires=["ghost-dep>=1"],
        contracts={"requires": [{"name": "GhostContract", "version": "1"}]},
    )
    root = _write_package(tmp_path / "acme", payload)
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record()])
    monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: pytest.fail("校验失败不应执行命令"))

    code, stdout, stderr = _run("package", "upgrade", str(root), "--dry-run", "--json")

    assert code == 1
    result = json.loads(stdout)
    assert result["ok"] is False
    codes = {problem["code"] for problem in result["problems"]}
    assert {"XADM-PKG-203", "XADM-PKG-205"} <= codes
    assert all(problem["package"] == "acme-demo" for problem in result["problems"])
    assert result["steps"] == []
    assert "XADM-PKG-203" in stderr or "XADM-PKG-205" in stderr


def test_upgrade_bad_manifest_returns_101(monkeypatch, tmp_path):
    root = tmp_path / "broken"
    root.mkdir()
    (root / "xadmin.json").write_text("{not json", encoding="utf-8")

    code, stdout, stderr = _run("package", "upgrade", str(root), "--dry-run", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-101"
    assert "XADM-PKG-101" in stderr


def test_upgrade_executes_migrate_and_seeds_with_audit_log(monkeypatch, tmp_path):
    root = _write_package(tmp_path / "acme")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record()])
    calls = []
    monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: calls.append((a, k)))
    fake_logger = _FakeLogger()
    monkeypatch.setattr(lifecycle, "logger", fake_logger)

    code, stdout, stderr = _run("package", "upgrade", str(root), "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["dry_run"] is False
    assert [step["status"] for step in payload["steps"]] == ["done", "done", "done", "done"]
    assert calls == [
        (("migrate", "acme_demo"), {"interactive": False, "verbosity": 0}),
        (("load_init_json",), {"verbosity": 0}),
    ]
    assert len(fake_logger.messages) == 1
    message = fake_logger.messages[0]
    assert "acme-demo" in message and "1.0.0" in message and "1.1.0" in message
    assert "migrate:done" in message and "seeds:done" in message


def test_upgrade_skip_flags_mark_skipped(monkeypatch, tmp_path):
    root = _write_package(tmp_path / "acme")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record()])

    calls = []
    monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: calls.append(a))
    code, stdout, _stderr = _run("package", "upgrade", str(root), "--skip-migrate", "--json")
    assert code == 0
    payload = json.loads(stdout)
    by_step = {step["step"]: step for step in payload["steps"]}
    assert by_step["migrate"]["status"] == "skipped"
    assert by_step["seeds"]["status"] == "done"
    assert calls == [("load_init_json",)]

    calls.clear()
    code, stdout, _stderr = _run("package", "upgrade", str(root), "--skip-seeds", "--json")
    assert code == 0
    payload = json.loads(stdout)
    by_step = {step["step"]: step for step in payload["steps"]}
    assert by_step["migrate"]["status"] == "done"
    assert by_step["seeds"]["status"] == "skipped"
    assert calls == [("migrate", "acme_demo")]


def test_upgrade_without_declared_seeds_skips_seed_step(monkeypatch, tmp_path):
    manifest = _manifest_payload()
    manifest.pop("seeds")
    root = _write_package(tmp_path / "acme", manifest)
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record()])
    calls = []
    monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: calls.append(a))

    code, stdout, _stderr = _run("package", "upgrade", str(root), "--json")

    assert code == 0
    payload = json.loads(stdout)
    by_step = {step["step"]: step for step in payload["steps"]}
    assert by_step["seeds"]["status"] == "skipped"
    assert "未声明 seeds" in by_step["seeds"]["detail"]
    assert calls == [("migrate", "acme_demo")]


@pytest.mark.parametrize("fail_step", ["migrate", "seeds"])
def test_upgrade_call_command_failure_returns_422(monkeypatch, tmp_path, fail_step):
    root = _write_package(tmp_path / "acme")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record()])

    failing_command = {"migrate": "migrate", "seeds": "load_init_json"}[fail_step]

    def fake_call(*args, **kwargs):
        if args[0] == failing_command:
            raise RuntimeError(f"{fail_step} boom")
        return None

    monkeypatch.setattr(lifecycle, "call_command", fake_call)

    code, stdout, stderr = _run("package", "upgrade", str(root), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["dry_run"] is False
    by_step = {step["step"]: step for step in payload["steps"]}
    assert by_step["validate"]["status"] == "done"
    assert by_step["contracts"]["status"] == "done"
    assert by_step[fail_step]["status"] == "failed"
    assert f"{fail_step} boom" in by_step[fail_step]["detail"]
    if fail_step == "migrate":
        assert by_step["seeds"]["status"] == "planned"
    assert payload["problems"][0]["code"] == "XADM-PKG-422"
    assert f"{fail_step} boom" in payload["problems"][0]["message"]
    assert "XADM-PKG-422" in stderr


def test_upgrade_human_summary(monkeypatch, tmp_path):
    root = _write_package(tmp_path / "acme")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record()])
    monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: pytest.fail("dry-run 不应执行命令"))

    code, stdout, _stderr = _run("package", "upgrade", str(root), "--dry-run")

    assert code == 0
    assert "[xadmin package upgrade]" in stdout
    assert "acme-demo" in stdout and "1.0.0" in stdout and "1.1.0" in stdout
    assert "dry-run" in stdout
    assert "步骤" in stdout and "planned" in stdout
    assert "acme_demo" in stdout


# ---------------------------------------------------------------- remove


def test_remove_dry_run_json_does_not_write_config(monkeypatch, tmp_path):
    config = _write_config(
        tmp_path,
        "# 宿主配置\nDEBUG: false\nXADMIN_APPS: [demo, ext_a]  # 保留注释\nSECRET_KEY: keep-me\n",
    )
    before = config.read_text(encoding="utf-8")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_demo_record()])

    code, stdout, stderr = _run("package", "remove", "demo", "--dry-run", "--config", str(config), "--json")

    assert code == 0, stderr
    assert stdout.strip().startswith("{") and stdout.strip().endswith("}")
    payload = json.loads(stdout)
    assert set(payload) == {
        "ok",
        "package_id",
        "dry_run",
        "apps",
        "removed_from_config",
        "retained_data",
        "problems",
    }
    assert payload == {
        "ok": True,
        "package_id": "demo",
        "dry_run": True,
        "apps": ["demo"],
        "removed_from_config": ["demo"],
        "retained_data": True,
        "problems": [],
    }
    assert config.read_text(encoding="utf-8") == before


def test_remove_requires_matching_confirm(monkeypatch, tmp_path):
    config = _write_config(tmp_path, "DEBUG: false\nXADMIN_APPS: [demo, ext_a]\nSECRET_KEY: keep-me\n")
    before = config.read_text(encoding="utf-8")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_demo_record()])

    code, stdout, _stderr = _run("package", "remove", "demo", "--config", str(config), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["removed_from_config"] == ["demo"]
    assert payload["retained_data"] is True
    assert payload["problems"][0]["code"] == "XADM-PKG-407"
    assert config.read_text(encoding="utf-8") == before

    code, stdout, _stderr = _run("package", "remove", "demo", "--confirm", "acme", "--config", str(config), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-407"
    assert config.read_text(encoding="utf-8") == before


def test_remove_confirm_updates_block_config_and_is_idempotent(monkeypatch, tmp_path):
    config = _write_config(
        tmp_path,
        "# 宿主配置\nDEBUG: false\nXADMIN_APPS:\n  - demo\n  - ext_a  # 保留注释\nSECRET_KEY: keep-me\n",
    )
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_demo_record()])

    code, stdout, stderr = _run("package", "remove", "demo", "--confirm", "demo", "--config", str(config), "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["dry_run"] is False
    assert payload["apps"] == ["demo"]
    assert payload["removed_from_config"] == ["demo"]
    assert payload["retained_data"] is True
    assert payload["problems"] == []
    text = config.read_text(encoding="utf-8")
    parsed = yaml.safe_load(text)
    assert parsed["XADMIN_APPS"] == ["ext_a"]
    assert parsed["DEBUG"] is False
    assert parsed["SECRET_KEY"] == "keep-me"
    assert "# 保留注释" in text

    code, stdout, _stderr = _run("package", "remove", "demo", "--confirm", "demo", "--config", str(config), "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["removed_from_config"] == []
    assert config.read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    "text",
    [
        "# 注释\nDEBUG: false\nXADMIN_APPS: [demo]  # 说明\nEXTRA: 1\n",
        "# 注释\nDEBUG: false\nXADMIN_APPS:\n  - demo\nEXTRA: 1\n",
    ],
)
def test_remove_last_app_keeps_empty_list(monkeypatch, tmp_path, text):
    config = _write_config(tmp_path, text)
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_demo_record()])

    code, stdout, _stderr = _run("package", "remove", "demo", "--confirm", "demo", "--config", str(config), "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["removed_from_config"] == ["demo"]
    parsed = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert parsed["XADMIN_APPS"] == []
    assert parsed["DEBUG"] is False
    assert parsed["EXTRA"] == 1


def test_remove_matches_dotted_app_config_entry(monkeypatch, tmp_path):
    config = _write_config(
        tmp_path,
        "DEBUG: false\nXADMIN_APPS: [demo.apps.DemoConfig, ext_a]\nSECRET_KEY: keep-me\n",
    )
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_demo_record()])

    code, stdout, _stderr = _run("package", "remove", "demo", "--confirm", "demo", "--config", str(config), "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["removed_from_config"] == ["demo.apps.DemoConfig"]
    parsed = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert parsed["XADMIN_APPS"] == ["ext_a"]
    assert parsed["SECRET_KEY"] == "keep-me"


def test_remove_resolves_app_label_to_package_id(monkeypatch, tmp_path):
    config = _write_config(tmp_path, "XADMIN_APPS: [demo_app, ext_a]\nDEBUG: false\n")
    record = _record(package_id="demo-pkg", apps=("demo_app",), name="演示插件")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [record])

    code, stdout, _stderr = _run("package", "remove", "demo_app", "--dry-run", "--config", str(config), "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["package_id"] == "demo-pkg"
    assert payload["apps"] == ["demo_app"]
    assert payload["removed_from_config"] == ["demo_app"]


def test_remove_unknown_package_returns_301(monkeypatch, tmp_path):
    config = _write_config(tmp_path, "XADMIN_APPS: [demo]\n")
    before = config.read_text(encoding="utf-8")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_demo_record()])

    code, stdout, stderr = _run("package", "remove", "ghost", "--dry-run", "--config", str(config), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["package_id"] == "ghost"
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert "XADM-PKG-301" in stderr
    assert config.read_text(encoding="utf-8") == before


def test_remove_explicit_config_missing_returns_001(monkeypatch, tmp_path):
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_demo_record()])
    missing = tmp_path / "missing.yml"

    code, stdout, stderr = _run("package", "remove", "demo", "--dry-run", "--config", str(missing), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert str(missing) in payload["problems"][0]["message"]
    assert "XADM-PKG-001" in stderr


def test_remove_default_config_missing_returns_001_with_hint(monkeypatch):
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_demo_record()])
    monkeypatch.setattr(lifecycle, "find_default_config", lambda: None)

    code, stdout, _stderr = _run("package", "remove", "demo", "--dry-run", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "config_example.yml" in payload["problems"][0]["message"]


def test_remove_human_output(monkeypatch, tmp_path):
    config = _write_config(tmp_path, "DEBUG: false\nXADMIN_APPS: [demo, ext_a]\n")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_demo_record()])

    code, stdout, _stderr = _run("package", "remove", "demo", "--dry-run", "--config", str(config))
    assert code == 0
    assert "[xadmin package remove]" in stdout
    assert "demo" in stdout
    assert "将从 XADMIN_APPS 移除" in stdout
    assert "retained_data=true" in stdout
    assert str(config) in stdout
    assert "xadmin package purge demo --dry-run" in stdout
    assert "--confirm demo" in stdout

    code, stdout, _stderr = _run("package", "remove", "demo", "--confirm", "demo", "--config", str(config))
    assert code == 0
    assert "已从 XADMIN_APPS 移除" in stdout
    assert "保留" in stdout
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["XADMIN_APPS"] == ["ext_a"]


def test_remove_writes_tombstone_for_purge_locator(monkeypatch, tmp_path):
    """非 dry-run remove 把可定位墓碑写入持久化插件目录（purge/upgrade_check 据此识别）。"""

    from django.conf import settings

    from common.core.package import load_package_manifest
    from common.core.package.removed import find_removed_package, removed_root

    config = _write_config(tmp_path, "DEBUG: false\nXADMIN_APPS: [acme_demo, ext_a]\n")
    root = _write_package(tmp_path / "acme", _manifest_payload())
    (tmp_path / "plugins").mkdir()
    monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))
    manifest = load_package_manifest(root)
    record = PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry="acme-demo",
        manifest_path=str(root / "xadmin.json"),
        registered=True,
    )
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [record])

    code, stdout, stderr = _run(
        "package",
        "remove",
        "acme-demo",
        "--confirm",
        "acme-demo",
        "--config",
        str(config),
        "--json",
    )

    assert code == 0, stderr
    assert json.loads(stdout)["ok"] is True
    tombstone = find_removed_package("acme-demo")
    assert tombstone is not None
    assert tombstone.apps == ("acme_demo",)
    assert tombstone.code_root == root
    assert (removed_root() / "acme-demo" / "xadmin.json").is_file()
    assert (removed_root() / "acme-demo" / "tombstone.json").is_file()


# ---------------------------------------------------------------- 不可导入插件移除（PM-46）


def test_remove_unimportable_app_from_config_with_tombstone_archive(monkeypatch, tmp_path):
    from django.conf import settings

    from common.core.package import load_package_manifest
    from common.core.package.removed import find_removed_package, removed_root

    config = _write_config(tmp_path, "DEBUG: false\nXADMIN_APPS: [ghost_plugin, ext_a]\nSECRET_KEY: keep-me\n")
    root = _write_package(
        tmp_path / "plugins" / "ghost-plugin",
        _manifest_payload(id="ghost-plugin", backend={"apps": ["ghost_plugin"]}),
    )
    monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))
    # 等价 app 不可导入：discover_package_records 发现不到任何包
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [])

    code, stdout, stderr = _run(
        "package", "remove", "ghost-plugin", "--confirm", "ghost-plugin", "--config", str(config), "--json"
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["package_id"] == "ghost-plugin"
    assert payload["apps"] == ["ghost_plugin"]
    assert payload["removed_from_config"] == ["ghost_plugin"]
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["XADMIN_APPS"] == ["ext_a"]
    # 既有归档 / 墓碑行为保留：清单副本落地，可被 purge 定位
    tombstone = find_removed_package("ghost-plugin")
    assert tombstone is not None
    assert tombstone.apps == ("ghost_plugin",)
    assert tombstone.code_root == root
    assert (removed_root() / "ghost-plugin" / "xadmin.json").is_file()
    assert load_package_manifest(root).id == "ghost-plugin"

    # 重复 remove 幂等：从墓碑定位，配置不再变化
    code, stdout, _stderr = _run(
        "package", "remove", "ghost-plugin", "--confirm", "ghost-plugin", "--config", str(config), "--json"
    )
    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["removed_from_config"] == []
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["XADMIN_APPS"] == ["ext_a"]


def test_remove_unimportable_app_config_only_fallback(monkeypatch, tmp_path):
    config = _write_config(tmp_path, "XADMIN_APPS: [ghost_plugin, ext_a]\nDEBUG: false\n")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [])
    monkeypatch.setattr(lifecycle, "find_default_config", lambda: config)

    code, stdout, stderr = _run("package", "remove", "ghost_plugin", "--confirm", "ghost_plugin", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["package_id"] == "ghost_plugin"
    assert payload["apps"] == ["ghost_plugin"]
    assert payload["removed_from_config"] == ["ghost_plugin"]
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["XADMIN_APPS"] == ["ext_a"]


def test_remove_unimportable_app_still_requires_confirm(monkeypatch, tmp_path):
    config = _write_config(tmp_path, "XADMIN_APPS: [ghost_plugin]\nDEBUG: false\n")
    before = config.read_text(encoding="utf-8")
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [])

    code, stdout, _stderr = _run("package", "remove", "ghost_plugin", "--config", str(config), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-407"
    assert config.read_text(encoding="utf-8") == before


def test_upgrade_rejects_downgrade_until_allow_flag(monkeypatch, tmp_path):
    root = _write_package(tmp_path / "acme", _manifest_payload(version="1.0.0"))
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record(version="1.2.0")])
    monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: pytest.fail("downgrade 不应执行命令"))

    code, stdout, stderr = _run("package", "upgrade", str(root), "--dry-run", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-426"
    assert "--allow-downgrade" in payload["problems"][0]["message"]
    assert "XADM-PKG-426" in stderr

    code, stdout, stderr = _run("package", "upgrade", str(root), "--dry-run", "--allow-downgrade", "--json")
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["from_version"] == "1.2.0"
    assert payload["to_version"] == "1.0.0"


def test_upgrade_same_version_is_not_downgrade(monkeypatch, tmp_path):
    root = _write_package(tmp_path / "acme", _manifest_payload(version="1.0.0"))
    monkeypatch.setattr(lifecycle, "discover_package_records", lambda: [_record(version="1.0.0")])
    monkeypatch.setattr(lifecycle, "call_command", lambda *a, **k: pytest.fail("dry-run 不应执行命令"))

    code, stdout, stderr = _run("package", "upgrade", str(root), "--dry-run", "--json")
    assert code == 0, stderr
    assert json.loads(stdout)["ok"] is True
