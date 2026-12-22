# -*- coding: utf-8 -*-
"""``xadmin package adopt`` 单测：清单派生、写盘与问题码。"""

import io
import json
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from packaging.version import Version

from common.core.package import load_package_manifest, validate_package_manifest
from common.plugin_sdk import PLUGIN_SDK_VERSION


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
