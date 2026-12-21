# -*- coding: utf-8 -*-
"""``xadmin plugin`` 源码插件安装器单测：来源解包 / 安装 / 台账 / 卸载 / 配置编辑。"""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml
from django.core.management import call_command

from devtools.services.xadmin_cli import plugin_install
from devtools.services.xadmin_cli.plugin_config import update_list_key
from devtools.services.xadmin_cli.plugin_source import PluginSourceError, resolve_source


def _run(*args: str):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _manifest(
    package_id: str,
    modules: list[dict],
    *,
    kind: str = "official",
    assembly: str = "core",
    requires: list[str] | None = None,
) -> dict:
    return {
        "schemaVersion": 2,
        "id": package_id,
        "name": package_id,
        "version": "1.0.0",
        "kind": kind,
        "requires": list(requires or []),
        "modules": modules,
        "backend": {
            "apps": [package_id],
            "appConfigs": [f"{package_id}.apps.AppConfig"],
            "assembly": assembly,
        },
    }


def _module(module_id: str, level: str = "optional", depends: list[str] | None = None) -> dict:
    return {"id": module_id, "name": module_id, "level": level, "depends": list(depends or [])}


def _write_real_package(server: Path, relative: str, payload: dict) -> Path:
    package_dir = server / relative
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "xadmin.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (package_dir / "apps.py").write_text("# fixture source package\n", encoding="utf-8")
    return package_dir


def _write_core_fixtures(server: Path) -> None:
    core: dict[str, list[tuple[str, str, list[str]]]] = {
        "identity": [
            ("core_auth", "core", ["core_config", "core_rbac"]),
            ("core_rbac", "core", []),
        ],
        "system": [("core_config", "core", ["core_rbac"])],
        "file": [("core_file", "core", ["core_rbac"])],
        "notifications": [("core_notify", "core", ["core_file", "core_rbac"])],
        "audit": [("core_log", "core", ["core_auth", "core_notify", "core_rbac"])],
        "task": [("task_center", "standard", ["core_file", "core_notify", "core_rbac"])],
    }
    for package_id, modules in core.items():
        payload = _manifest(package_id, [_module(*item) for item in modules])
        _write_real_package(server, package_id, payload)
    devtools = _manifest(
        "devtools",
        [
            _module("devtools", "optional", ["core_rbac"]),
            _module("plugin_runtime", "standard", ["core_rbac"]),
        ],
    )
    _write_real_package(server, "packages/xadmin-devtools/devtools", devtools)


def _write_approval_package(server: Path, *, real: bool) -> Path:
    payload = _manifest(
        "approval",
        [
            _module("approval", "standard", ["core_auth", "core_notify", "core_rbac"]),
            _module(
                "approval_flow",
                "optional",
                ["approval", "core_auth", "core_file", "core_notify", "core_rbac"],
            ),
        ],
        kind="official",
        assembly="optional",
    )
    package_dir = server / "packages" / "xadmin-approval" / "approval"
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "xadmin.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if real:
        (package_dir / "models.py").write_text("# fixture approval package\n", encoding="utf-8")
    return package_dir


def _set_package_disable(server: Path, package_ids: list[str]) -> None:
    config_path = server / "config.yml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["PACKAGE_DISABLE"] = list(package_ids)
    config_path.write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _set_plugin_depends(plugin_root: Path, depends: list[str]) -> None:
    manifest_path = next(plugin_root.rglob("xadmin.json"))
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["modules"]
    data["modules"][0]["depends"] = list(depends)
    manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _make_workspace(tmp_path: Path):
    server = tmp_path / "xadmin-server"
    (server / "server").mkdir(parents=True)
    (server / "manage.py").write_text("#!/usr/bin/env python\n", encoding="utf-8")
    (server / "server" / "const.py").write_text('VERSION = "6.0.0"\n', encoding="utf-8")
    (server / "config.yml").write_text(
        "MODULE_PRESET: core\n"
        "XADMIN_APPS: []\n"
        "MODULE_ENABLE: []\n"
        "MODULE_DISABLE: []\n"
        "PACKAGE_DISABLE: [ai, plugin_market]\n",
        encoding="utf-8",
    )
    _write_core_fixtures(server)
    client = tmp_path / "xadmin-client"
    client.mkdir()
    (client / "package.json").write_text('{"name": "xadmin-client"}\n', encoding="utf-8")
    return server, client


def _create_plugin(server: Path, *extra: str) -> Path:
    package_root = server / "plugins-src" / "my-plugin"
    code, _stdout, stderr = _run(
        "package",
        "create",
        "my-plugin",
        "--path",
        str(package_root),
        "--with-demo-model",
        *extra,
        "--json",
    )
    assert code == 0, stderr
    return package_root


def _fake_ok(cmd, *, cwd, timeout=600, pythonpath=None):
    return subprocess.CompletedProcess(
        cmd,
        0,
        stdout=json.dumps({"ok": True, "steps": [{"step": "install", "status": "done"}], "problems": []}),
        stderr="",
    )


def test_update_list_key_preserves_comments_and_other_keys(tmp_path):
    config = tmp_path / "config.yml"
    config.write_text(
        "# top comment\n"
        "MODULE_PRESET: core\n"
        "MODULE_ENABLE: []  # keep me\n"
        "MODULE_DISABLE:\n"
        "  - chat\n"
        "PACKAGE_DISABLE: [ai]\n",
        encoding="utf-8",
    )
    update_list_key(config, "MODULE_ENABLE", add=["my_plugin"])
    text = config.read_text(encoding="utf-8")
    assert "# top comment" in text and "# keep me" in text
    parsed = yaml.safe_load(text)
    assert parsed["MODULE_ENABLE"] == ["my_plugin"]
    assert parsed["MODULE_DISABLE"] == ["chat"]
    assert parsed["PACKAGE_DISABLE"] == ["ai"]

    update_list_key(config, "MODULE_DISABLE", remove=["chat"])
    update_list_key(config, "PACKAGE_DISABLE", add=["plugin_market"])
    parsed = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert parsed["MODULE_DISABLE"] == []
    assert parsed["PACKAGE_DISABLE"] == ["ai", "plugin_market"]


def test_resolve_source_directory_and_archive(tmp_path):
    server, _client = _make_workspace(tmp_path)
    source = _create_plugin(server)
    with resolve_source(str(source)) as resolved:
        assert resolved.kind == "dir"
        assert (resolved.root / "pyproject.toml").is_file()
        assert (resolved.root / "frontend" / "index.vue").is_file()

    archive = tmp_path / "my-plugin.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                handle.write(path, path.relative_to(source).as_posix())
    with resolve_source(str(archive)) as resolved:
        assert resolved.kind == "archive"
        assert (resolved.root / "frontend" / "index.vue").is_file()
        assert resolved.source["sha256"]


def test_resolve_source_rejects_path_traversal_archive(tmp_path):
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("../outside.txt", "x")
    with pytest.raises(PluginSourceError):
        with resolve_source(str(archive)):
            pass


def test_plugin_install_dry_run_does_not_copy(tmp_path, monkeypatch):
    server, client = _make_workspace(tmp_path)
    source = _create_plugin(server)
    called = []
    monkeypatch.setattr(
        plugin_install, "_run_subprocess", lambda *a, **k: called.append(a) or _fake_ok(a[0], cwd=k["cwd"])
    )
    code, stdout, stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--dry-run",
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True and payload["dry_run"] is True
    assert not (server / "plugins" / "my_plugin").exists()
    assert not (client / "src" / "extensions" / "my-plugin").exists()
    assert called == []


def test_plugin_install_copies_frontend_backend_and_writes_ledger(tmp_path, monkeypatch):
    server, client = _make_workspace(tmp_path)
    source = _create_plugin(server)
    calls = []
    pythonpaths = []

    def fake_run(cmd, *, cwd, timeout=600, pythonpath=None):
        calls.append((cmd, cwd))
        pythonpaths.append(pythonpath)
        return _fake_ok(cmd, cwd=cwd)

    monkeypatch.setattr(plugin_install, "_run_subprocess", fake_run)
    code, stdout, stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert (server / "plugins" / "my_plugin" / "pyproject.toml").is_file()
    assert (server / "plugins" / "my_plugin" / "my_plugin" / "xadmin.json").is_file()
    assert (client / "src" / "extensions" / "my-plugin" / "index.vue").is_file()
    assert calls and calls[0][1] == server
    assert pythonpaths and pythonpaths[0] == server / "plugins" / "my_plugin"
    assert calls[0][0][-4:-1] == ["xadmin", "package", "install"] or "package" in calls[0][0]
    config = yaml.safe_load((server / "config.yml").read_text(encoding="utf-8"))
    assert "my_plugin" in config["MODULE_ENABLE"]
    ledger = json.loads((server / "plugins" / ".xadmin-plugins.json").read_text(encoding="utf-8"))
    record = ledger["plugins"]["my_plugin"]
    assert record["backend_path"] == "plugins/my_plugin"
    assert record["frontend_path"] == "src/extensions/my-plugin"
    assert record["backend_files"]
    assert record["frontend_files"]


def test_plugin_install_failure_rolls_back_files(tmp_path, monkeypatch):
    server, client = _make_workspace(tmp_path)
    source = _create_plugin(server)

    def fake_fail(cmd, *, cwd, timeout=600, pythonpath=None):
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout=json.dumps({"ok": False, "problems": [{"code": "XADM-PKG-206", "message": "host 不匹配"}]}),
            stderr="",
        )

    monkeypatch.setattr(plugin_install, "_run_subprocess", fake_fail)
    code, stdout, _stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-206"
    assert not (server / "plugins" / "my_plugin").exists()
    assert not (client / "src" / "extensions" / "my-plugin").exists()
    assert (server / "config.yml").read_text(encoding="utf-8") == (
        "MODULE_PRESET: core\nXADMIN_APPS: []\nMODULE_ENABLE: []\nMODULE_DISABLE: []\nPACKAGE_DISABLE: [ai, plugin_market]\n"
    )


def test_plugin_install_child_failure_keeps_diagnostics(tmp_path, monkeypatch):
    server, client = _make_workspace(tmp_path)
    source = _create_plugin(server)

    def fake_fail(cmd, *, cwd, timeout=600, pythonpath=None):
        return subprocess.CompletedProcess(cmd, 1, stdout="plain human output\n", stderr="Traceback: boom\n")

    monkeypatch.setattr(plugin_install, "_run_subprocess", fake_fail)
    code, stdout, _stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["backend_result"]["stderr_tail"] == "Traceback: boom"
    assert payload["backend_result"]["stdout_tail"] == "plain human output"
    assert payload["backend_result"]["exit_code"] == 1
    assert "Traceback: boom" in payload["error"]


def test_resolve_source_file_url_git_and_subprocess_pythonpath(tmp_path, monkeypatch):
    import os

    from devtools.services.xadmin_cli import plugin_source
    from devtools.services.xadmin_cli.plugin_paths import PluginCommandError  # noqa: F401

    source_root = tmp_path / "repo"
    source_root.mkdir()
    (source_root / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1.0.0"\n', encoding="utf-8")
    (source_root / "xadmin.json").write_text(
        json.dumps({"schemaVersion": 2, "id": "demo", "name": "Demo", "version": "1.0.0", "backend": {"apps": []}}),
        encoding="utf-8",
    )

    def fake_clone(url: str, ref: str, dest: Path) -> str:
        assert url.startswith("file://")
        assert ref == "main"
        dest.mkdir(parents=True, exist_ok=True)
        for item in source_root.iterdir():
            (dest / item.name).write_text(item.read_text(encoding="utf-8"), encoding="utf-8")
        return "deadbeef"

    monkeypatch.setattr(plugin_source, "_clone_git", fake_clone)
    with resolve_source("file:///tmp/demo-repo", ref="main") as resolved:
        assert resolved.kind == "git"
        assert resolved.source["type"] == "git"
        assert resolved.source["ref"] == "main"
        assert resolved.source["revision"] == "deadbeef"

    captured = {}

    def fake_subprocess_run(cmd, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(plugin_install.subprocess, "run", fake_subprocess_run)
    plugin_install._run_subprocess(["python", "manage.py"], cwd=tmp_path, pythonpath=tmp_path / "plugin-root")
    assert captured["env"]["PYTHONPATH"].split(os.pathsep)[0] == str(tmp_path / "plugin-root")


def test_plugin_list_and_remove(tmp_path, monkeypatch):
    server, client = _make_workspace(tmp_path)
    source = _create_plugin(server)
    monkeypatch.setattr(plugin_install, "_run_subprocess", _fake_ok)
    code, _stdout, stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 0, stderr
    code, stdout, _stderr = _run("plugin", "list", "--server-dir", str(server), "--json")
    assert code == 0
    listed = json.loads(stdout)
    assert listed["total"] == 1 and listed["plugins"][0]["id"] == "my_plugin"

    bad = _run("plugin", "remove", "my_plugin", "--confirm", "wrong", "--server-dir", str(server), "--json")
    assert bad[0] == 1
    assert json.loads(bad[1])["problems"][0]["code"] == "XADM-PKG-407"

    code, stdout, stderr = _run(
        "plugin",
        "remove",
        "my_plugin",
        "--confirm",
        "my_plugin",
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert not (server / "plugins" / "my_plugin").exists()
    assert not (client / "src" / "extensions" / "my-plugin").exists()
    assert (
        "my_plugin"
        not in json.loads((server / "plugins" / ".xadmin-plugins.json").read_text(encoding="utf-8"))["plugins"]
    )


def test_plugin_install_enables_transitive_dependency_modules(tmp_path, monkeypatch):
    server, client = _make_workspace(tmp_path)
    source = _create_plugin(server)
    _set_plugin_depends(source, ["task_center"])
    called: list[list[str]] = []
    monkeypatch.setattr(
        plugin_install,
        "_run_subprocess",
        lambda cmd, *, cwd, timeout=600, pythonpath=None: called.append(cmd) or _fake_ok(cmd, cwd=cwd),
    )
    code, stdout, stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--dry-run",
        "--json",
    )
    assert code == 0, stderr
    plan_payload = json.loads(stdout)
    assert plan_payload["ok"] is True and plan_payload["dry_run"] is True
    plan = plan_payload["plan"]
    assert "task_center" in plan["required_modules"]
    assert "task_center" in plan["dependency_modules"]
    assert "task" in plan["required_packages"]
    assert "task_center" in plan_payload["required_modules"]
    assert not (server / "plugins" / "my_plugin").exists()
    assert called == []

    code, stdout, stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    config = yaml.safe_load((server / "config.yml").read_text(encoding="utf-8"))
    assert "my_plugin" in config["MODULE_ENABLE"]
    assert "task_center" in config["MODULE_ENABLE"]
    assert "task_center" in payload["config_changes"]["dependency_modules"]["enabled"]
    assert any(step["step"] == "dependencies" for step in payload["steps"])
    ledger = json.loads((server / "plugins" / ".xadmin-plugins.json").read_text(encoding="utf-8"))
    record = ledger["plugins"]["my_plugin"]
    assert record["modules"] == ["my_plugin"]
    assert "task_center" in record["dependency_modules"]


def test_plugin_install_rejects_stub_dependency_package_without_side_effects(tmp_path, monkeypatch):
    server, client = _make_workspace(tmp_path)
    _write_approval_package(server, real=False)
    _set_package_disable(server, ["ai", "plugin_market", "approval"])
    source = _create_plugin(server)
    _set_plugin_depends(source, ["approval"])
    called: list[list[str]] = []
    monkeypatch.setattr(
        plugin_install,
        "_run_subprocess",
        lambda cmd, *, cwd, timeout=600, pythonpath=None: called.append(cmd) or _fake_ok(cmd, cwd=cwd),
    )
    before_config = (server / "config.yml").read_text(encoding="utf-8")

    code, stdout, _stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--dry-run",
        "--json",
    )
    assert code == 1
    dry_payload = json.loads(stdout)
    assert dry_payload["ok"] is False
    assert dry_payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "approval" in dry_payload["problems"][0]["message"]
    assert "approval" in dry_payload["plan"]["missing_packages"]
    assert not (server / "plugins" / "my_plugin").exists()

    code, stdout, _stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "approval" in payload["problems"][0]["message"]
    assert payload["missing_packages"] == ["approval"]
    assert not (server / "plugins" / "my_plugin").exists()
    assert not (client / "src" / "extensions" / "my-plugin").exists()
    assert (server / "config.yml").read_text(encoding="utf-8") == before_config
    assert called == []


@pytest.mark.parametrize("pre_disabled", [False, True])
def test_plugin_install_real_dependency_package_enables_package_and_module(tmp_path, monkeypatch, pre_disabled):
    server, client = _make_workspace(tmp_path)
    _write_approval_package(server, real=True)
    disabled = ["ai", "plugin_market"]
    if pre_disabled:
        disabled.append("approval")
    _set_package_disable(server, disabled)
    source = _create_plugin(server)
    _set_plugin_depends(source, ["approval"])
    monkeypatch.setattr(
        plugin_install,
        "_run_subprocess",
        lambda cmd, *, cwd, timeout=600, pythonpath=None: _fake_ok(cmd, cwd=cwd),
    )
    code, stdout, stderr = _run(
        "plugin",
        "install",
        str(source),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    config = yaml.safe_load((server / "config.yml").read_text(encoding="utf-8"))
    assert "my_plugin" in config["MODULE_ENABLE"]
    assert "approval" in config["MODULE_ENABLE"]
    assert "approval" not in config["PACKAGE_DISABLE"]
    if pre_disabled:
        assert payload["dependency_packages"] == ["approval"]
        assert payload["config_changes"]["dependency_packages"]
        assert "approval" in payload["config_changes"]["dependency_packages"][0]["removed_from_disable"]
    else:
        assert payload["dependency_packages"] == []
        assert payload["config_changes"]["dependency_packages"] == []
    ledger = json.loads((server / "plugins" / ".xadmin-plugins.json").read_text(encoding="utf-8"))
    record = ledger["plugins"]["my_plugin"]
    assert record["modules"] == ["my_plugin"]
    assert "approval" in record["dependency_modules"]
