# -*- coding: utf-8 -*-
"""插件清单列举（plugin_list）单测：发现结果 / 注册标记 / JSON / 空清单 / 坏输入容错。

不依赖数据库：发现源（installed apps 与 entry points）按需替换为临时目录里的真实清单。
"""

import importlib.metadata
import io
import json
from pathlib import Path
from types import SimpleNamespace

from django.core.management import call_command

VALID_MANIFEST = {
    "id": "my_plugin",
    "name": "我的插件",
    "version": "0.1.0",
    "host": ">=5.1,<6",
    "apps": ["my_plugin"],
    "frontend": {"extensions": "my-plugin"},
}


def _write_plugin(root: Path, package: str, **overrides) -> Path:
    """在临时目录写插件包（含清单），返回清单文件路径。"""
    directory = root / package
    directory.mkdir(parents=True, exist_ok=True)
    payload = {**VALID_MANIFEST, "id": package, "apps": [package], "name": f"{package} 名称", **overrides}
    manifest_file = directory / "plugin.json"
    manifest_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return manifest_file


def _patch_discovery(monkeypatch, installed=(), entries=()):
    """替换发现源：installed = [(label, 清单文件)]，entries = [(name, loader)]。"""
    from django.apps import apps as django_apps

    configs = [SimpleNamespace(label=label, path=str(Path(manifest_file).parent)) for label, manifest_file in installed]
    monkeypatch.setattr(django_apps, "get_app_configs", lambda: configs)
    points = [SimpleNamespace(name=name, load=loader) for name, loader in entries]
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kwargs: points)


def _run(*args):
    out, err = io.StringIO(), io.StringIO()
    call_command("plugin_list", *args, stdout=out, stderr=err)
    return out.getvalue(), err.getvalue()


def test_lists_discovered_plugins_with_registration_flag(tmp_path, monkeypatch, settings):
    registered_manifest = _write_plugin(tmp_path, "registered_probe", frontend={"extensions": "registered-probe"})
    unregistered_manifest = _write_plugin(tmp_path, "unregistered_probe")
    _patch_discovery(
        monkeypatch,
        installed=[("registered_probe", registered_manifest)],
        entries=[("unregistered_probe", lambda: unregistered_manifest)],
    )
    settings.XADMIN_APPS = ["registered_probe"]

    stdout, _stderr = _run()

    assert "registered_probe" in stdout
    assert "unregistered_probe" in stdout
    assert str(registered_manifest) in stdout
    assert str(unregistered_manifest) in stdout
    registered_line = next(line for line in stdout.splitlines() if "registered_probe" in line)
    unregistered_line = next(line for line in stdout.splitlines() if "unregistered_probe" in line)
    assert "是" in registered_line
    assert "否" in unregistered_line
    assert "registered-probe" in registered_line


def test_json_output_is_pure_and_parseable(tmp_path, monkeypatch, settings):
    manifest_file = _write_plugin(tmp_path, "json_probe_plugin")
    _patch_discovery(monkeypatch, entries=[("json_probe_plugin", lambda: manifest_file)])
    settings.XADMIN_APPS = ["json_probe_plugin"]

    stdout, _stderr = _run("--json")

    payload = json.loads(stdout)
    assert payload["count"] == 1
    plugin = payload["plugins"][0]
    assert plugin["id"] == "json_probe_plugin"
    assert plugin["name"] == "json_probe_plugin 名称"
    assert plugin["version"] == "0.1.0"
    assert plugin["host"] == ">=5.1,<6"
    assert plugin["apps"] == ["json_probe_plugin"]
    assert plugin["registered"] is True
    assert plugin["path"] == str(manifest_file)
    assert payload["errors"] == []


def test_empty_discovery_prints_friendly_hint(monkeypatch):
    _patch_discovery(monkeypatch)

    stdout, _stderr = _run()

    assert "未发现插件" in stdout
    assert "plugin_create" in stdout


def test_empty_discovery_json_reports_zero(monkeypatch):
    _patch_discovery(monkeypatch)

    stdout, _stderr = _run("--json")

    payload = json.loads(stdout)
    assert payload == {"count": 0, "plugins": [], "errors": []}


def test_deprecation_notice_on_stderr_with_pure_json_stdout(tmp_path, monkeypatch, settings):
    manifest_file = _write_plugin(tmp_path, "deprecated_probe")
    _patch_discovery(monkeypatch, entries=[("deprecated_probe", lambda: manifest_file)])
    settings.XADMIN_APPS = ["deprecated_probe"]

    stdout, stderr = _run("--json")

    assert "[deprecated]" in stderr
    assert "[deprecated]" not in stdout
    payload = json.loads(stdout)
    assert payload["count"] == 1


def test_bad_manifest_is_reported_and_skipped(tmp_path, monkeypatch):
    broken = _write_plugin(tmp_path, "broken_probe")
    broken.write_text("{not json", encoding="utf-8")
    valid = _write_plugin(tmp_path, "healthy_probe")
    _patch_discovery(monkeypatch, installed=[("broken_probe", broken), ("healthy_probe", valid)])

    stdout, stderr = _run("--json")

    payload = json.loads(stdout)
    assert payload["count"] == 1
    assert [plugin["id"] for plugin in payload["plugins"]] == ["healthy_probe"]
    assert len(payload["errors"]) == 1
    assert "broken_probe" in payload["errors"][0]["path"]
    assert "broken_probe" in stderr


def test_bad_entry_point_does_not_crash(tmp_path, monkeypatch):
    valid = _write_plugin(tmp_path, "entry_ok_probe")

    def raise_import_error():
        raise ImportError("broken plugin entry point")

    _patch_discovery(
        monkeypatch,
        entries=[
            ("broken_probe", raise_import_error),
            ("missing_probe", lambda: tmp_path / "missing" / "plugin.json"),
            ("entry_ok_probe", lambda: valid),
        ],
    )

    stdout, _stderr = _run("--json")

    payload = json.loads(stdout)
    assert [plugin["id"] for plugin in payload["plugins"]] == ["entry_ok_probe"]
    assert payload["count"] == 1


def test_partially_registered_apps_mark_unregistered(tmp_path, monkeypatch, settings):
    manifest_file = _write_plugin(tmp_path, "multi_app_probe", apps=["primary_probe", "secondary_probe"])
    _patch_discovery(monkeypatch, installed=[("primary_probe", manifest_file)])
    settings.XADMIN_APPS = ["primary_probe"]

    stdout, _stderr = _run()

    line = next(line for line in stdout.splitlines() if "multi_app_probe" in line)
    assert "否" in line
