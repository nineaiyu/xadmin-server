# -*- coding: utf-8 -*-
"""多节点制品分发单测：归档制品入库 / 节点 B 自动拉取 / 缺失与损坏诊断 / 大小上限 / 卸载清理."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import pytest

from common.core.plugin.lifecycle import PluginState
from devtools.models import PackageArtifact, PackageInstallation
from devtools.services.plugin_artifact_store import (
    DEFAULT_ARTIFACT_MAX_BYTES,
    artifact_max_bytes,
    delete_package_artifacts,
    fetch_package_artifact,
    list_package_artifacts,
    store_package_artifact,
)
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.views.plugin_runtime_upload import DEFAULT_UPLOAD_MAX_BYTES
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    build_plugin_archive,
    clean_runtime_globals,
    plugin_source,
    write_plugin,
)

SIZE_ENV = "XADMIN_PLUGIN_ARTIFACT_MAX_BYTES"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _activation_source(counter: Path, value: str = "v1") -> str:
    return (
        "from pathlib import Path\n"
        f"VALUE = {value!r}\n"
        "def register(ctx):\n"
        "    ctx.provide_service(f'{ctx.package_id}.greeter', lambda: VALUE, replace=True)\n"
        "def on_activate(ctx):\n"
        f"    Path({str(counter)!r}).open('a', encoding='utf-8').write('1')\n"
    )


def _build_archive(
    tmp_path: Path,
    package_id: str,
    *,
    version: str = "0.1.0",
    value: str = "v1",
    counter: Path | None = None,
) -> Path:
    staging = tmp_path / f"staging-{package_id}-{version}-{value}"
    source = _activation_source(counter, value) if counter is not None else plugin_source(value)
    plugin_dir = write_plugin(staging, package_id, version=version, source=source)
    archive = tmp_path / "archives" / f"{package_id}-{version}-{value}.xadminpkg"
    return build_plugin_archive(plugin_dir, archive)


class TestPackageArtifactStore:
    @pytest.mark.django_db
    def test_store_fetch_list_delete_and_max_bytes(self, tmp_path, monkeypatch):
        archive = tmp_path / "demo.xadminpkg"
        archive.write_bytes(b"demo-bytes")
        sha = hashlib.sha256(b"demo-bytes").hexdigest()

        stored = store_package_artifact("demo_pkg", "1.0.0", sha, archive)
        assert stored == {
            "package_id": "demo_pkg",
            "version": "1.0.0",
            "artifact_sha256": sha,
            "size": 10,
        }
        assert fetch_package_artifact("demo_pkg", sha) == b"demo-bytes"
        records = list_package_artifacts("demo_pkg")
        assert len(records) == 1
        assert records[0]["artifact_sha256"] == sha
        assert "content" not in records[0]

        assert store_package_artifact("demo_pkg", "1.0.0", "0" * 64, archive) is None
        monkeypatch.setenv(SIZE_ENV, "5")
        assert artifact_max_bytes() == 5
        assert store_package_artifact("demo_pkg", "1.0.1", sha, archive) is None
        monkeypatch.setenv(SIZE_ENV, "not-an-int")
        assert artifact_max_bytes() == DEFAULT_ARTIFACT_MAX_BYTES

        assert delete_package_artifacts("demo_pkg") == 1
        assert fetch_package_artifact("demo_pkg", sha) is None
        assert list_package_artifacts("demo_pkg") == []

    def test_max_bytes_outside_django_returns_default(self, monkeypatch):
        monkeypatch.delenv(SIZE_ENV, raising=False)
        assert artifact_max_bytes() == DEFAULT_ARTIFACT_MAX_BYTES


class TestArtifactDistribution:
    @pytest.mark.django_db
    def test_node_a_install_records_artifact_and_installation_sha(self, tmp_path):
        archive = _build_archive(tmp_path, "acme_store", version="0.1.0", value="v1")
        runtime_root = tmp_path / "node_a"
        host = RuntimePluginHost(runtime_root, state_backend="db")

        installed = host.install_archive(archive, enable=True, policy="allow-unsigned")

        assert installed["ok"] is True, installed
        sha = _sha256(archive)
        row = PackageInstallation.objects.get(package_id="acme_store")
        assert row.artifact_sha256 == sha
        assert row.path == str(runtime_root / "acme_store")
        artifact = PackageArtifact.objects.get(package_id="acme_store", artifact_sha256=sha)
        assert artifact.version == "0.1.0"
        assert artifact.size == archive.stat().st_size
        assert bytes(artifact.content) == archive.read_bytes()

    @pytest.mark.django_db
    def test_node_b_sync_pulls_artifact_enables_and_keeps_installer_path(self, tmp_path):
        counter = tmp_path / "activate.count"
        archive = _build_archive(tmp_path, "acme_dist", version="0.1.0", value="v1", counter=counter)
        root_a = tmp_path / "node_a"
        host_a = RuntimePluginHost(root_a, state_backend="db")
        assert host_a.install_archive(archive, enable=True, policy="allow-unsigned")["ok"] is True
        assert counter.read_text(encoding="utf-8") == "1"
        row = PackageInstallation.objects.get(package_id="acme_dist")
        loader_path = row.path
        assert loader_path == str(root_a / "acme_dist")

        root_b = tmp_path / "node_b"
        host_b = RuntimePluginHost(root_b, state_backend="db")
        summary = host_b.sync()

        assert summary["ok"] is True, summary
        assert (root_b / "acme_dist" / "xadmin.json").is_file()
        status = host_b.manager.get("acme_dist")
        assert status is not None and status.state is PluginState.ENABLED
        assert counter.read_text(encoding="utf-8") == "1"
        row.refresh_from_db()
        assert row.path == loader_path
        assert row.enabled is True
        assert not [item.name for item in root_b.iterdir() if item.name.startswith(".artifact-")]

    @pytest.mark.django_db
    def test_missing_artifact_reports_problem_without_blocking_other_plugins(self, tmp_path):
        missing_archive = _build_archive(tmp_path, "acme_missing", version="0.1.0", value="a")
        ok_archive = _build_archive(tmp_path, "acme_ok", version="0.1.0", value="ok")
        host_a = RuntimePluginHost(tmp_path / "node_a", state_backend="db")
        assert host_a.install_archive(missing_archive, enable=True, policy="allow-unsigned")["ok"] is True
        assert host_a.install_archive(ok_archive, enable=True, policy="allow-unsigned")["ok"] is True
        PackageArtifact.objects.filter(package_id="acme_missing").delete()

        root_c = tmp_path / "node_c"
        host_c = RuntimePluginHost(root_c, state_backend="db")
        summary = host_c.sync()

        assert not (root_c / "acme_missing").exists()
        assert host_c.manager.get("acme_missing") is None
        assert (root_c / "acme_ok" / "xadmin.json").is_file()
        ok_status = host_c.manager.get("acme_ok")
        assert ok_status is not None and ok_status.state is PluginState.ENABLED
        assert any(
            item["code"] == "XADM-PKG-404" and item.get("package") == "acme_missing" for item in summary["problems"]
        )

    def test_artifact_default_limit_matches_upload_default(self):
        assert DEFAULT_ARTIFACT_MAX_BYTES == 20 * 1024 * 1024
        assert DEFAULT_ARTIFACT_MAX_BYTES == DEFAULT_UPLOAD_MAX_BYTES

    @pytest.mark.django_db
    def test_artifact_size_limit_blocks_install_with_427_and_hint(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv(SIZE_ENV, "16")
        monkeypatch.delenv("XADMIN_PLUGIN_ARTIFACT_DIR", raising=False)
        archive = _build_archive(tmp_path, "acme_large", version="0.1.0", value="v1")
        host = RuntimePluginHost(tmp_path / "node_a", state_backend="db")

        with caplog.at_level(logging.WARNING):
            result = host.install_archive(archive, enable=True, policy="allow-unsigned")

        assert result["ok"] is False, result
        assert result["problems"][0]["code"] == "XADM-PKG-427"
        message = result["problems"][0]["message"]
        assert "上限" in message and "完整性锚点" in message
        assert "XADMIN_PLUGIN_ARTIFACT_MAX_BYTES" in message
        assert "XADMIN_PLUGIN_ARTIFACT_DIR" in message
        assert not PackageInstallation.objects.filter(package_id="acme_large").exists()
        assert not PackageArtifact.objects.filter(package_id="acme_large").exists()
        assert not (tmp_path / "node_a" / "acme_large").exists()
        assert any("安装节点自身最先" in record.getMessage() for record in caplog.records)

    @pytest.mark.django_db
    def test_upgrade_keeps_latest_two_and_remove_cleans_artifacts(self, tmp_path):
        archive_v1 = _build_archive(tmp_path, "acme_up", version="0.1.0", value="v1")
        archive_v2 = _build_archive(tmp_path, "acme_up", version="0.2.0", value="v2")
        root = tmp_path / "node"
        host = RuntimePluginHost(root, state_backend="db")
        assert host.install_archive(archive_v1, enable=True, policy="allow-unsigned")["ok"] is True
        sha_v1 = _sha256(archive_v1)
        assert PackageArtifact.objects.filter(package_id="acme_up", artifact_sha256=sha_v1).exists()

        upgraded = host.upgrade_archive(archive_v2, policy="allow-unsigned")
        assert upgraded["ok"] is True, upgraded
        sha_v2 = _sha256(archive_v2)
        assert sha_v2 != sha_v1
        shas = set(PackageArtifact.objects.filter(package_id="acme_up").values_list("artifact_sha256", flat=True))
        assert shas == {sha_v1, sha_v2}
        assert PackageInstallation.objects.get(package_id="acme_up").artifact_sha256 == sha_v2

        removed = host.remove_archive("acme_up")
        assert removed["ok"] is True, removed
        assert not (root / "acme_up").exists()
        assert not PackageArtifact.objects.filter(package_id="acme_up").exists()
        assert not PackageInstallation.objects.filter(package_id="acme_up").exists()
        assert host.manager.get("acme_up") is None

        unknown = host.remove_archive("ghost")
        assert unknown["ok"] is False
        assert unknown["problems"][0]["code"] == "XADM-PKG-301"

    @pytest.mark.django_db
    def test_corrupted_artifact_fails_digest_check_and_reports_problem(self, tmp_path):
        archive = _build_archive(tmp_path, "acme_bad", version="0.1.0", value="v1")
        host_a = RuntimePluginHost(tmp_path / "node_a", state_backend="db")
        assert host_a.install_archive(archive, enable=True, policy="allow-unsigned")["ok"] is True
        sha = _sha256(archive)
        artifact = PackageArtifact.objects.get(package_id="acme_bad", artifact_sha256=sha)
        artifact.content = b"tampered-bytes"
        artifact.size = len(b"tampered-bytes")
        artifact.save(update_fields=["content", "size", "updated_at"])

        root_d = tmp_path / "node_d"
        host_d = RuntimePluginHost(root_d, state_backend="db")
        summary = host_d.sync()

        assert not (root_d / "acme_bad").exists()
        assert host_d.manager.get("acme_bad") is None
        assert any(item["code"] == "XADM-PKG-402" for item in summary["problems"])
        assert not root_d.exists() or not [item.name for item in root_d.iterdir() if item.name.startswith(".artifact-")]
