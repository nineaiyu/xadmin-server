# -*- coding: utf-8 -*-
"""``xadmin package adopt`` / ``migrate-plugin`` 单测：清单派生、v1→v2 映射、写盘与问题码。"""

import io
import json
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from packaging.version import Version

from common.core.package import load_package_manifest, validate_package_manifest
from common.plugin_sdk import PLUGIN_SDK_VERSION

V1_PLUGIN_PAYLOAD = {
    "id": "acme_demo",
    "name": "Acme Demo",
    "version": "0.2.0",
    "description": "v1 示例插件",
    "apps": ["acme_demo"],
    "modules": [
        "acme_demo",
        {
            "id": "acme_report",
            "name": "Acme 报表",
            "level": "standard",
            "depends": ["acme_demo"],
            "routes": ["^/api/acme_demo/report/"],
            "ws": ["^/ws/acme_demo/"],
            "tasks": ["acme_demo.sync"],
            "menus": ["AcmeDemoReport"],
            "permissions": ["api/acme_demo/report"],
            "frontend": {
                "views": ["src/extensions/acme-demo/report/**"],
                "api": [],
                "i18n": ["acmeDemo"],
            },
        },
    ],
    "frontend": {
        "extensions": "acme-demo",
        "mode": "bundled",
        "package": "@acme/demo-ui",
        "i18n": "acmeDemo",
    },
    "contracts": {
        "provides": ["Menu", {"name": "Report", "version": "2"}],
        "requires": [{"name": "Data", "version": "1"}],
    },
    "requires": ["system>=5.0"],
    "seeds": ["seeds"],
    "permissions": ["data.read"],
    "sandbox": {"mode": "subprocess", "timeoutMs": 8000, "maxConcurrency": 2},
    "author": "acme",
}


def _run(*args: str):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _expected_host() -> str:
    release = Version(str(settings.VERSION)).release
    if len(release) >= 2:
        return f">={release[0]}.{release[1]},<{release[0] + 1}"
    return f">={release[0]},<{release[0] + 1}"


def _validate_file(path: Path):
    loaded = load_package_manifest(path)
    problems = validate_package_manifest(
        loaded,
        host_version=str(settings.VERSION),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    assert problems == []
    return loaded


def _make_app(
    tmp_path: Path,
    name: str = "my_demo",
    *,
    verbose_name: str = "My Demo",
    with_apps: bool = True,
    with_models: bool = True,
    with_seeds: bool = True,
) -> Path:
    app_dir = tmp_path / name
    app_dir.mkdir(parents=True)
    (app_dir / "__init__.py").write_text("", encoding="utf-8")
    if with_apps:
        (app_dir / "apps.py").write_text(
            "from django.apps import AppConfig\n\n\n"
            "class DemoConfig(AppConfig):\n"
            f'    name = "{name}"\n'
            f'    verbose_name = "{verbose_name}"\n',
            encoding="utf-8",
        )
    if with_models:
        (app_dir / "models.py").write_text("# models\n", encoding="utf-8")
    if with_seeds:
        (app_dir / "seeds").mkdir()
    return app_dir


def _write_plugin_json(directory: Path, payload: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "plugin.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


# ---------------------------------------------------------------- adopt


def test_adopt_preview_builds_manifest_without_writing(tmp_path):
    app_dir = _make_app(tmp_path)
    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--json")

    assert code == 0, stderr
    assert stderr == ""
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["action"] == "adopt"
    assert payload["target"] == str(app_dir)
    assert payload["package_id"] == "my_demo"
    assert payload["output"] is None
    assert payload["written"] is None
    assert payload["files"] == []
    assert payload["warnings"] == []
    assert payload["problems"] == []

    manifest = payload["manifest"]
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "my_demo"
    assert manifest["name"] == "My Demo"
    assert manifest["version"] == "1.0.0"
    assert manifest["kind"] == "third-party"
    assert manifest["host"] == _expected_host()
    assert manifest["sdk"] == {"backend": ">=2,<3", "frontend": "^1"}
    assert manifest["backend"]["apps"] == ["my_demo"]
    assert manifest["seeds"] == ["seeds"]
    assert manifest["frontend"]["extensions"] == ""
    assert manifest["data"] == {"retention": "keep-on-disable", "purge": "explicit"}
    assert not (app_dir / "xadmin.json").exists()


def test_adopt_human_output_prints_summary_and_next_step(tmp_path):
    app_dir = _make_app(tmp_path)
    code, stdout, stderr = _run("package", "adopt", str(app_dir))

    assert code == 0
    assert stderr == ""
    assert "[xadmin package adopt]" in stdout
    assert "my_demo" in stdout
    assert '"schemaVersion": 2' in stdout
    assert "预览模式" in stdout
    assert "xadmin package validate" in stdout
    assert "--deep" in stdout
    assert not (app_dir / "xadmin.json").exists()


def test_adopt_overrides_id_name_and_version(tmp_path):
    app_dir = _make_app(tmp_path)
    code, stdout, stderr = _run(
        "package",
        "adopt",
        str(app_dir),
        "--id",
        "Custom-Pkg",
        "--name",
        "Custom Name",
        "--version",
        "2.3.4",
        "--json",
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    manifest = payload["manifest"]
    assert payload["package_id"] == "custom_pkg"
    assert manifest["id"] == "custom_pkg"
    assert manifest["name"] == "Custom Name"
    assert manifest["version"] == "2.3.4"
    assert manifest["backend"]["apps"] == ["my_demo"]


def test_adopt_detects_frontend_extension_directory(tmp_path):
    app_dir = _make_app(tmp_path)
    (tmp_path / "src" / "extensions" / "my-demo").mkdir(parents=True)
    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--json")

    assert code == 0, stderr
    assert json.loads(stdout)["manifest"]["frontend"]["extensions"] == "my-demo"


def test_adopt_missing_app_files_warns_but_passes(tmp_path):
    app_dir = _make_app(
        tmp_path,
        name="bare_app",
        with_apps=False,
        with_models=False,
        with_seeds=False,
    )
    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    manifest = payload["manifest"]
    assert manifest["id"] == "bare_app"
    assert manifest["name"] == "bare_app"
    assert manifest["backend"]["apps"] == ["bare_app"]
    assert manifest["seeds"] == []
    warnings = payload["warnings"]
    assert len(warnings) == 2
    assert any("apps.py" in item for item in warnings)
    assert any("models.py" in item for item in warnings)
    assert "[warning]" in stderr


def test_adopt_invalid_id_returns_103(tmp_path):
    app_dir = _make_app(tmp_path)
    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--id", "9bad", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert any(problem["code"] == "XADM-PKG-103" for problem in payload["problems"])
    assert "XADM-PKG-103" in stderr


def test_adopt_missing_target_returns_301(tmp_path):
    target = str(tmp_path / "ghost_app")
    code, stdout, stderr = _run("package", "adopt", target, "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["package_id"] == ""
    assert payload["manifest"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert "XADM-PKG-301" in stderr


def test_adopt_output_writes_and_roundtrips(tmp_path):
    app_dir = _make_app(tmp_path)
    output = tmp_path / "out" / "xadmin.json"
    output.parent.mkdir()
    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--output", str(output), "--json")

    assert code == 0, stderr
    expected_output = str(output.resolve())
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["action"] == "adopt"
    assert payload["output"] == expected_output
    assert payload["written"] == expected_output
    assert payload["files"] == [expected_output]
    assert payload["problems"] == []
    content = output.read_text(encoding="utf-8")
    assert content == json.dumps(payload["manifest"], ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert json.loads(content) == payload["manifest"]
    loaded = _validate_file(output)
    assert loaded.id == "my_demo"
    assert loaded.backend.apps == ("my_demo",)
    assert loaded.seeds == ("seeds",)


def test_adopt_output_rejects_overwrite_until_force(tmp_path):
    app_dir = _make_app(tmp_path)
    output = tmp_path / "xadmin.json"
    code, _stdout, _stderr = _run("package", "adopt", str(app_dir), "--output", str(output), "--json")
    assert code == 0
    before = output.read_text(encoding="utf-8")

    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--output", str(output), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-421"
    assert "XADM-PKG-421" in stderr
    assert output.read_text(encoding="utf-8") == before

    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--output", str(output), "--force", "--json")
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["written"] == str(output.resolve())
    assert json.loads(output.read_text(encoding="utf-8")) == payload["manifest"]


def test_adopt_output_missing_parent_returns_001(tmp_path):
    app_dir = _make_app(tmp_path)
    output = tmp_path / "absent_dir" / "xadmin.json"
    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--output", str(output), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "XADM-PKG-001" in stderr
    assert not output.exists()


def test_adopt_existing_app_manifest_requires_force(tmp_path):
    app_dir = _make_app(tmp_path)
    existing = app_dir / "xadmin.json"
    existing.write_text('{"existing": true}\n', encoding="utf-8")

    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-421"
    assert "XADM-PKG-421" in stderr
    assert existing.read_text(encoding="utf-8") == '{"existing": true}\n'

    code, stdout, stderr = _run("package", "adopt", str(app_dir), "--force", "--json")
    assert code == 0, stderr
    assert json.loads(stdout)["ok"] is True
    assert existing.read_text(encoding="utf-8") == '{"existing": true}\n'


def test_adopt_by_installed_app_label(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    code, stdout, stderr = _run("package", "adopt", "identity", "--force", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["package_id"] == "identity"
    assert payload["manifest"]["backend"]["apps"] == ["identity"]
    assert payload["written"] is None


# ---------------------------------------------------------------- migrate-plugin


def test_migrate_plugin_maps_v1_fields_and_keeps_source(tmp_path):
    plugin_dir = tmp_path / "acme_plugin"
    plugin_path = _write_plugin_json(plugin_dir, V1_PLUGIN_PAYLOAD)
    original = plugin_path.read_text(encoding="utf-8")

    code, stdout, stderr = _run("package", "migrate-plugin", str(plugin_dir), "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["action"] == "migrate-plugin"
    assert payload["source"] == str(plugin_path.resolve())
    assert payload["package_id"] == "acme_demo"
    assert payload["output"] is None
    assert payload["written"] is None
    assert payload["files"] == []
    assert payload["problems"] == []

    manifest = payload["manifest"]
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "acme_demo"
    assert manifest["name"] == "Acme Demo"
    assert manifest["version"] == "0.2.0"
    assert manifest["description"] == "v1 示例插件"
    assert manifest["kind"] == "third-party"
    assert manifest["host"] == _expected_host()
    assert manifest["sdk"] == {"backend": ">=2,<3", "frontend": "^1"}
    assert manifest["backend"] == {
        "apps": ["acme_demo"],
        "settingsSchema": "",
        "appConfigs": [],
        "assembly": "manual",
        "order": 0,
    }
    assert manifest["modules"][0]["id"] == "acme_demo"
    assert manifest["modules"][0]["level"] == "optional"
    report = manifest["modules"][1]
    assert report["id"] == "acme_report"
    assert report["name"] == "Acme 报表"
    assert report["level"] == "standard"
    assert report["depends"] == ["acme_demo"]
    assert report["routes"] == ["^/api/acme_demo/report/"]
    assert report["ws"] == ["^/ws/acme_demo/"]
    assert report["tasks"] == ["acme_demo.sync"]
    assert report["menus"] == ["AcmeDemoReport"]
    assert report["permissions"] == ["api/acme_demo/report"]
    assert report["frontend"] == {
        "views": ["src/extensions/acme-demo/report/**"],
        "api": [],
        "i18n": ["acmeDemo"],
    }
    assert manifest["frontend"] == {
        "package": "@acme/demo-ui",
        "mode": "bundled",
        "i18n": "acmeDemo",
        "contributions": "",
        "extensions": "acme-demo",
    }
    assert manifest["contracts"] == {
        "provides": [
            {"name": "Menu", "version": "1"},
            {"name": "Report", "version": "2"},
        ],
        "requires": [{"name": "Data", "version": "1"}],
    }
    assert manifest["requires"] == ["system>=5.0"]
    assert manifest["seeds"] == ["seeds"]
    assert manifest["permissions"] == ["data.read"]
    assert manifest["sandbox"] == {"mode": "subprocess", "timeoutMs": 8000, "maxConcurrency": 2}

    diff = payload["diff"]
    assert diff["apps"] == "backend.apps"
    assert diff["modules"] == "modules"
    assert diff["frontend"] == "frontend"
    assert diff["contracts"] == "contracts"
    assert diff["seeds"] == "seeds"
    assert diff["author"] == "dropped"
    warnings = payload["warnings"]
    assert any("host" in item for item in warnings)
    assert any("sdk" in item for item in warnings)
    assert any("author" in item for item in warnings)
    assert "[warning]" in stderr
    assert plugin_path.read_text(encoding="utf-8") == original


def test_migrate_plugin_human_output(tmp_path):
    plugin_path = _write_plugin_json(tmp_path / "plugin", V1_PLUGIN_PAYLOAD)
    code, stdout, _stderr = _run("package", "migrate-plugin", str(plugin_path))

    assert code == 0
    assert "[xadmin package migrate-plugin]" in stdout
    assert "字段映射" in stdout
    assert "author → dropped" in stdout
    assert "预览模式" in stdout
    assert "xadmin package validate" in stdout
    assert "--deep" in stdout


def test_migrate_plugin_supports_list_contracts_and_string_frontend(tmp_path):
    payload_v1 = {
        "id": "widget_demo",
        "name": "Widget Demo",
        "version": "1.0.0",
        "host": _expected_host(),
        "sdk": ">=2,<3",
        "backend": {"apps": ["widget_demo"], "settingsSchema": ""},
        "frontend": "widget-demo",
        "contracts": ["Menu"],
        "seeds": [],
    }
    plugin_path = _write_plugin_json(tmp_path / "widget", payload_v1)
    code, stdout, stderr = _run("package", "migrate-plugin", str(plugin_path), "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    manifest = payload["manifest"]
    assert manifest["backend"]["apps"] == ["widget_demo"]
    assert manifest["frontend"]["extensions"] == "widget-demo"
    assert manifest["frontend"]["mode"] == "bundled"
    assert manifest["contracts"] == {
        "provides": [{"name": "Menu", "version": "1"}],
        "requires": [],
    }
    assert manifest["sdk"] == {"backend": ">=2,<3", "frontend": "^1"}
    assert manifest["host"] == _expected_host()
    assert payload["diff"]["contracts"] == "contracts.provides"
    assert payload["diff"]["backend"] == "backend"
    assert any("sdk" in item for item in payload["warnings"])


def test_migrate_plugin_output_writes_and_validates(tmp_path):
    plugin_dir = tmp_path / "acme_plugin"
    plugin_path = _write_plugin_json(plugin_dir, V1_PLUGIN_PAYLOAD)
    original = plugin_path.read_text(encoding="utf-8")
    output = tmp_path / "out" / "xadmin.json"
    output.parent.mkdir()

    code, stdout, stderr = _run(
        "package",
        "migrate-plugin",
        str(plugin_path),
        "--output",
        str(output),
        "--json",
    )

    assert code == 0, stderr
    expected_output = str(output.resolve())
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["output"] == expected_output
    assert payload["written"] == expected_output
    assert payload["files"] == [expected_output]
    content = output.read_text(encoding="utf-8")
    assert content == json.dumps(payload["manifest"], ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    loaded = _validate_file(output)
    assert loaded.id == "acme_demo"
    assert loaded.frontend.extensions == "acme-demo"
    assert [ref.name for ref in loaded.contracts.provides] == ["Menu", "Report"]
    assert plugin_path.read_text(encoding="utf-8") == original


def test_migrate_plugin_output_rejects_overwrite_until_force(tmp_path):
    plugin_path = _write_plugin_json(tmp_path / "v1", V1_PLUGIN_PAYLOAD)
    output = tmp_path / "xadmin.json"
    code, _stdout, _stderr = _run("package", "migrate-plugin", str(plugin_path), "--output", str(output), "--json")
    assert code == 0
    before = output.read_text(encoding="utf-8")

    code, stdout, stderr = _run("package", "migrate-plugin", str(plugin_path), "--output", str(output), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-421"
    assert "XADM-PKG-421" in stderr
    assert output.read_text(encoding="utf-8") == before

    code, stdout, stderr = _run(
        "package",
        "migrate-plugin",
        str(plugin_path),
        "--output",
        str(output),
        "--force",
        "--json",
    )
    assert code == 0, stderr
    assert json.loads(stdout)["ok"] is True


def test_migrate_plugin_refuses_overwriting_source_even_with_force(tmp_path):
    plugin_path = _write_plugin_json(tmp_path / "v1", V1_PLUGIN_PAYLOAD)
    original = plugin_path.read_text(encoding="utf-8")

    code, stdout, stderr = _run(
        "package",
        "migrate-plugin",
        str(plugin_path),
        "--output",
        str(plugin_path),
        "--force",
        "--json",
    )

    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-423"
    assert "XADM-PKG-423" in stderr
    assert plugin_path.read_text(encoding="utf-8") == original


def test_migrate_plugin_output_missing_parent_returns_001(tmp_path):
    plugin_path = _write_plugin_json(tmp_path / "v1", V1_PLUGIN_PAYLOAD)
    output = tmp_path / "absent_dir" / "xadmin.json"
    code, stdout, stderr = _run("package", "migrate-plugin", str(plugin_path), "--output", str(output), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "XADM-PKG-001" in stderr
    assert not output.exists()


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("missing_path", "XADM-PKG-301"),
        ("empty_dir", "XADM-PKG-301"),
        ("bad_json", "XADM-PKG-101"),
        ("missing_id", "XADM-PKG-102"),
        ("bad_apps_type", "XADM-PKG-102"),
        ("bad_id_format", "XADM-PKG-103"),
        ("incompatible_host", "XADM-PKG-206"),
    ],
)
def test_migrate_plugin_error_problems(tmp_path, case, expected):
    if case == "missing_path":
        target = tmp_path / "no_such_plugin.json"
    elif case == "empty_dir":
        target = tmp_path / "empty_plugin_dir"
        target.mkdir()
    elif case == "bad_json":
        target = tmp_path / "broken.json"
        target.write_text("{not json", encoding="utf-8")
    else:
        payloads = {
            "missing_id": {"name": "Acme", "version": "1.0.0"},
            "bad_apps_type": {"id": "acme_demo", "name": "Acme", "version": "1.0.0", "apps": "acme_demo"},
            "bad_id_format": {"id": "Bad Id", "name": "Acme", "version": "1.0.0"},
            "incompatible_host": {
                "id": "acme_demo",
                "name": "Acme",
                "version": "1.0.0",
                "host": ">=9,<10",
            },
        }
        target = tmp_path / f"{case}.json"
        target.write_text(json.dumps(payloads[case]), encoding="utf-8")

    code, stdout, stderr = _run("package", "migrate-plugin", str(target), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    codes = {problem["code"] for problem in payload["problems"]}
    assert expected in codes
    assert expected in stderr


def test_migrate_plugin_warns_default_inprocess_sandbox(tmp_path):
    payload_v1 = {
        "id": "legacy_demo",
        "name": "Legacy Demo",
        "version": "1.0.0",
        "host": _expected_host(),
        "apps": ["legacy_demo"],
    }
    plugin_path = _write_plugin_json(tmp_path / "legacy", payload_v1)
    code, stdout, stderr = _run("package", "migrate-plugin", str(plugin_path), "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    warnings = " ".join(payload["warnings"])
    assert "sandbox" in warnings and "inprocess" in warnings
    assert "inprocess-opt-in" in warnings and "subprocess" in warnings

    missing_mode = _write_plugin_json(
        tmp_path / "no-mode",
        {**payload_v1, "id": "legacy_demo2", "apps": ["legacy_demo2"], "sandbox": {"timeoutMs": 8000}},
    )
    code, stdout, _stderr = _run("package", "migrate-plugin", str(missing_mode), "--json")
    assert code == 0
    assert any("sandbox" in item and "inprocess" in item for item in json.loads(stdout)["warnings"])
