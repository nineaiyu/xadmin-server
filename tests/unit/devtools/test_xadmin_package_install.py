# -*- coding: utf-8 -*-
"""``xadmin package install`` 委托 plugin_install：参数映射、输出/退出码透传与旧命令兼容。"""

import io
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from devtools.management.commands import plugin_install as plugin_install_module
from devtools.management.commands import xadmin as xadmin_command

PACKAGE_MANIFEST = {
    "schemaVersion": 2,
    "id": "my_package",
    "name": "我的包",
    "version": "1.0.0",
    "host": ">=5.0",
    "backend": {"apps": ["my_package"]},
    "frontend": {"mode": "bundled", "extensions": "my-package"},
    "contracts": {"provides": [{"name": "guarded_models", "version": "1"}]},
    "modules": [{"id": "my_package"}],
    "seeds": ["seeds"],
}


def _run(*args):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except CommandError:
        code = 1
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def package_dir(tmp_path):
    root = tmp_path / "my-package"
    root.mkdir()
    (root / "xadmin.json").write_text(json.dumps(PACKAGE_MANIFEST, ensure_ascii=False), encoding="utf-8")
    return root


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("XADMIN_APPS:\n  - demo\nDEBUG: false\n", encoding="utf-8")
    return path


def test_install_forwards_target_and_all_flags(monkeypatch):
    captured = {}

    def fake_call_command(name, *args, **kwargs):
        captured["name"] = name
        captured["args"] = args
        captured["kwargs"] = kwargs
        kwargs["stdout"].write("inner-stdout")
        kwargs["stderr"].write("inner-stderr")

    monkeypatch.setattr(xadmin_command, "call_command", fake_call_command)
    out, err = io.StringIO(), io.StringIO()

    call_command(
        "xadmin",
        "package",
        "install",
        "/tmp/my-plugin",
        "--no-install",
        "--dry-run",
        "--skip-migrate",
        "--skip-seeds",
        "--no-enable",
        "--json",
        stdout=out,
        stderr=err,
    )

    assert captured["name"] == "plugin_install"
    assert captured["args"] == ("/tmp/my-plugin",)
    kwargs = captured["kwargs"]
    for key in ("no_install", "dry_run", "skip_migrate", "skip_seeds", "no_enable", "json_output"):
        assert kwargs[key] is True, key
    assert out.getvalue() == "inner-stdout\n"
    assert err.getvalue() == "inner-stderr\n"


def test_install_forwards_defaults_as_false(monkeypatch):
    captured = {}
    monkeypatch.setattr(xadmin_command, "call_command", lambda name, *args, **kwargs: captured.update(kwargs=kwargs))

    call_command("xadmin", "package", "install", "my_plugin", stdout=io.StringIO(), stderr=io.StringIO())

    kwargs = captured["kwargs"]
    for key in ("no_install", "dry_run", "skip_migrate", "skip_seeds", "no_enable", "json_output"):
        assert kwargs[key] is False, key


def test_install_passthrough_on_dry_run_json(package_dir, config_file, monkeypatch):
    monkeypatch.setattr(plugin_install_module, "_find_config", lambda: config_file)
    before = config_file.read_text(encoding="utf-8")

    code, stdout, stderr = _run("package", "install", str(package_dir), "--dry-run", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["plugin"] == {
        "id": "my_package",
        "name": "我的包",
        "version": "1.0.0",
        "apps": ["my_package"],
    }
    assert payload["dry_run"] is True
    assert payload["ok"] is True
    assert {step["step"] for step in payload["steps"]} == {"install", "enable", "migrate", "seeds", "selfcheck"}
    assert config_file.read_text(encoding="utf-8") == before, "dry-run 不得写 config"
    assert stdout.strip().startswith("{") and stdout.strip().endswith("}")
    assert "[plugin_install]" in stderr
    assert "[deprecated]" not in stderr, "统一入口委托旧命令时不应转发旧命令弃用提示"


def test_install_failure_returns_exit_code_one(package_dir, config_file, monkeypatch):
    broken = {**PACKAGE_MANIFEST, "host": ">=9,<10"}
    (package_dir / "xadmin.json").write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(plugin_install_module, "_find_config", lambda: config_file)

    code, _stdout, _stderr = _run("package", "install", str(package_dir), "--dry-run", "--json")

    assert code == 1


def test_install_system_exit_propagates(monkeypatch):
    def fake_call_command(*args, **kwargs):
        raise SystemExit(1)

    monkeypatch.setattr(xadmin_command, "call_command", fake_call_command)

    with pytest.raises(SystemExit) as exc:
        call_command(
            "xadmin",
            "package",
            "install",
            "my_plugin",
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )

    assert exc.value.code == 1


def test_legacy_plugin_install_still_available(package_dir, config_file, monkeypatch):
    monkeypatch.setattr(plugin_install_module, "_find_config", lambda: config_file)
    out, err = io.StringIO(), io.StringIO()

    call_command("plugin_install", str(package_dir), "--dry-run", "--json", stdout=out, stderr=err)

    payload = json.loads(out.getvalue())
    assert payload["plugin"]["id"] == "my_package"
    assert payload["ok"] is True
    assert "[deprecated]" in err.getvalue()
    assert "[deprecated]" not in out.getvalue()
