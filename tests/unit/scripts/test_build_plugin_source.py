# -*- coding: utf-8 -*-
"""官方源码插件归档构建脚本测试。"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from tests.unit.devtools.test_xadmin_plugin_cli import _make_workspace

REPO_ROOT = Path(__file__).resolve().parents[3]

OPTIONAL_DISTRIBUTIONS = {
    "xadmin-ai": ("ai", "ai", "ai"),
    "xadmin-approval": ("approval", "approval", "approval"),
    "xadmin-chat": ("message", "message", "message"),
    "xadmin-datamask": ("datamask", "datamask", "datamask"),
    "xadmin-dataset": ("dataset", "dataset", "dataset"),
    "xadmin-integrations": ("integrations", "integrations", ""),
    "xadmin-ldap": ("ldap", "ldap", "ldap"),
    "xadmin-market": ("plugin_market", "plugin_market", "plugin_market"),
    "xadmin-open-platform": ("open_platform", "open_platform", "open_platform"),
    "xadmin-ops": ("ops_monitor", "ops_monitor", "ops_monitor"),
}


def _run_script(*args: str):
    result = subprocess.run(
        [sys.executable, "scripts/build_plugin_source.py", *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, result.stdout, result.stderr


def _run_batch(*args: str):
    result = subprocess.run(
        [sys.executable, "scripts/build_official_plugin_sources.py", *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, result.stdout, result.stderr


def test_build_plugin_source_includes_frontend_and_sha(tmp_path):
    output = tmp_path / "xadmin-market-src.zip"
    code, stdout, stderr = _run_script(
        "--package",
        "packages/xadmin-market",
        "--output",
        str(output),
        "--client-dir",
        str(REPO_ROOT.parent / "xadmin-client"),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["package_id"] == "plugin_market"
    assert payload["frontend_included"] is True
    assert output.is_file() and output.with_name(output.name + ".sha256").is_file()
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
    assert "pyproject.toml" in names
    assert "plugin_market/xadmin.json" in names
    assert "frontend/index.vue" in names
    assert "frontend/api/pluginMarket.ts" in names
    assert all(not name.startswith("/") and ".." not in name.split("/") for name in names)

    # 未加 --force 拒绝覆盖
    code2, stdout2, _stderr2 = _run_script(
        "--package",
        "packages/xadmin-market",
        "--output",
        str(output),
        "--client-dir",
        str(REPO_ROOT.parent / "xadmin-client"),
        "--json",
    )
    assert code2 == 1
    assert json.loads(stdout2)["ok"] is False


@pytest.mark.parametrize(
    ("package_path", "app_name"),
    [
        ("packages/xadmin-ai", "ai"),
        ("packages/xadmin-approval", "approval"),
        ("packages/xadmin-chat", "message"),
        ("packages/xadmin-dataset", "dataset"),
        ("packages/xadmin-open-platform", "open_platform"),
        ("packages/xadmin-ldap", "ldap"),
        ("packages/xadmin-ops", "ops_monitor"),
        ("packages/xadmin-datamask", "datamask"),
    ],
)
def test_build_plugin_source_includes_migrated_official_extension(tmp_path, package_path, app_name):
    output = tmp_path / f"{Path(package_path).name}-src.zip"
    code, stdout, stderr = _run_script(
        "--package",
        package_path,
        "--output",
        str(output),
        "--client-dir",
        str(REPO_ROOT.parent / "xadmin-client"),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["frontend_included"] is True
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
    assert "pyproject.toml" in names
    assert f"{app_name}/xadmin.json" in names
    assert "frontend/.xadmin-source-plugin.json" in names
    assert any(name.startswith("frontend/") and name != "frontend/.xadmin-source-plugin.json" for name in names)


def test_build_plugin_source_tar_gz(tmp_path):
    output = tmp_path / "xadmin-market-src.tar.gz"
    code, stdout, stderr = _run_script(
        "--package",
        "packages/xadmin-market",
        "--output",
        str(output),
        "--client-dir",
        str(REPO_ROOT.parent / "xadmin-client"),
        "--force",
        "--json",
    )
    assert code == 0, stderr
    assert json.loads(stdout)["ok"] is True
    assert output.is_file()


def test_source_archive_installs_into_minimal_workspace_and_removes(tmp_path, monkeypatch):
    from devtools.services.xadmin_cli import plugin_install
    from tests.unit.devtools.test_xadmin_plugin_cli import _fake_ok, _run

    server, client = _make_workspace(tmp_path)
    (server / "packages" / "xadmin-market" / "plugin_market").mkdir(parents=True)
    (server / "packages" / "xadmin-market" / "plugin_market" / "xadmin.json").write_text(
        json.dumps({"schemaVersion": 2, "id": "plugin_market"}), encoding="utf-8"
    )
    archive = tmp_path / "xadmin-market-src.zip"
    code, _stdout, stderr = _run_script(
        "--package",
        "packages/xadmin-market",
        "--output",
        str(archive),
        "--client-dir",
        str(REPO_ROOT.parent / "xadmin-client"),
        "--json",
    )
    assert code == 0, stderr
    calls = []

    def fake_run(cmd, *, cwd, timeout=600, pythonpath=None):
        calls.append(cmd)
        return _fake_ok(cmd, cwd=cwd)

    monkeypatch.setattr(plugin_install, "_run_subprocess", fake_run)
    code, stdout, stderr = _run(
        "plugin",
        "install",
        str(archive),
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["kind"] == "official"
    assert "--no-enable" in calls[0]
    assert (server / "packages" / "xadmin-market" / "plugin_market" / "services" / "catalog.py").is_file()
    assert (client / "src" / "extensions" / "plugin_market" / "index.vue").is_file()
    config = yaml.safe_load((server / "config.yml").read_text(encoding="utf-8"))
    assert "plugin_market" not in config["PACKAGE_DISABLE"]
    assert "plugin_market" in config["MODULE_ENABLE"]

    code, stdout, stderr = _run(
        "plugin",
        "remove",
        "plugin_market",
        "--confirm",
        "plugin_market",
        "--server-dir",
        str(server),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 0, stderr
    assert not (server / "packages" / "xadmin-market" / "plugin_market" / "services").exists()
    stub = json.loads(
        (server / "packages" / "xadmin-market" / "plugin_market" / "xadmin.json").read_text(encoding="utf-8")
    )
    assert stub["id"] == "plugin_market"
    assert all("frontend" not in module for module in stub.get("modules", []))
    config = yaml.safe_load((server / "config.yml").read_text(encoding="utf-8"))
    assert "plugin_market" in config["PACKAGE_DISABLE"]


def test_build_plugin_source_rejects_missing_declared_extension(tmp_path):
    client = tmp_path / "client"
    client.mkdir()
    archive = tmp_path / "xadmin-market-src.zip"
    code, stdout, stderr = _run_script(
        "--package",
        "packages/xadmin-market",
        "--output",
        str(archive),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 1, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert "frontend.extensions=plugin_market" in payload["error"]
    assert not archive.exists()


def test_build_plugin_source_integrations_without_frontend(tmp_path):
    client = tmp_path / "client"
    client.mkdir()
    archive = tmp_path / "xadmin-integrations-src.zip"
    code, stdout, stderr = _run_script(
        "--package",
        "packages/xadmin-integrations",
        "--output",
        str(archive),
        "--client-dir",
        str(client),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["package_id"] == "integrations"
    assert payload["frontend_included"] is False
    with zipfile.ZipFile(archive) as zf:
        names = set(zf.namelist())
    assert "pyproject.toml" in names
    assert "integrations/xadmin.json" in names
    assert all(not name.startswith("frontend/") for name in names)


def test_batch_build_official_plugin_sources_outputs_all_optional_packages(tmp_path):
    output_dir = tmp_path / "official-sources"
    code, stdout, stderr = _run_batch(
        "--output-dir",
        str(output_dir),
        "--client-dir",
        str(REPO_ROOT.parent / "xadmin-client"),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["count"] == 10
    assert payload["format"] == "zip"
    assert payload["host_version"] and payload["sdk_version"]
    index_path = output_dir / "index.json"
    assert Path(payload["index_file"]) == index_path
    index = json.loads(index_path.read_text(encoding="utf-8"))
    assert index["schema_version"] == 1
    assert index["kind"] == "official-source-plugins"
    assert index["count"] == 10
    assert index["packages"] == payload["packages"]
    entries = {entry["dist"]: entry for entry in index["packages"]}
    assert set(entries) == set(OPTIONAL_DISTRIBUTIONS)
    for dist, (package_id, app, extension) in OPTIONAL_DISTRIBUTIONS.items():
        entry = entries[dist]
        assert entry["package_id"] == package_id
        assert entry["version"] == "1.0.0"
        assert entry["app"] == app
        assert entry["member_dir"] == f"packages/{dist}"
        assert entry["format"] == "zip"
        assert entry["host_version"] == payload["host_version"]
        assert entry["sdk_version"] == payload["sdk_version"]
        assert entry["frontend"] == {
            "included": bool(extension),
            "extensions": extension,
            "source": f"src/extensions/{extension}" if extension else "",
        }
        archive = output_dir / entry["path"]
        sidecar = output_dir / entry["sha256_file"]
        assert archive.is_file()
        assert sidecar.is_file()
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        assert entry["sha256"] == digest
        assert sidecar.read_text(encoding="utf-8") == f"{digest}  {archive.name}\n"
        assert entry["archive_bytes"] == archive.stat().st_size
        assert entry["file_count"] > 0
        with zipfile.ZipFile(archive) as zf:
            names = set(zf.namelist())
        assert "pyproject.toml" in names
        assert f"{package_id}/xadmin.json" in names
        assert all(not name.startswith("/") and ".." not in name.split("/") for name in names)
        if extension:
            assert "frontend/.xadmin-source-plugin.json" in names
            assert any(name.startswith("frontend/") for name in names)
        else:
            assert all(not name.startswith("frontend/") for name in names)
