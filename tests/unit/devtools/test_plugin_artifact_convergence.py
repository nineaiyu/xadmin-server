# -*- coding: utf-8 -*-
"""多节点制品分发边界单测：版本强收敛 / rollback 闭环 / 保留最近 2 个制品 / 超大归档目录回退."""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

import pytest

from common.core.package import load_package_manifest
from common.core.plugin.lifecycle import PluginState
from devtools.models import PackageArtifact, PackageInstallation
from devtools.services.plugin_artifact_store import (
    ARTIFACT_DIR_ENV,
    ARTIFACT_SYNC_VERSION_ENV,
    artifact_dir,
    artifact_sync_version_enabled,
    delete_package_artifacts,
    fetch_package_artifact,
    list_package_artifacts,
    prune_package_artifacts,
    store_package_artifact,
)
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_integrity import LOCAL_VERIFY_ENV
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    build_plugin_archive,
    clean_runtime_globals,
    plugin_source,
    write_plugin,
)

SIZE_ENV = "XADMIN_PLUGIN_ARTIFACT_MAX_BYTES"


@pytest.fixture(autouse=True)
def _clean_artifact_env(monkeypatch):
    """隔离制品相关环境变量，避免宿主环境干扰断言。"""

    monkeypatch.delenv(ARTIFACT_DIR_ENV, raising=False)
    monkeypatch.delenv(SIZE_ENV, raising=False)
    monkeypatch.delenv(ARTIFACT_SYNC_VERSION_ENV, raising=False)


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


class TestArtifactEnvHelpers:
    def test_sync_version_env_parsing_default_and_artifact_dir(self, tmp_path, monkeypatch):
        assert artifact_sync_version_enabled() is True
        monkeypatch.setenv(ARTIFACT_SYNC_VERSION_ENV, "0")
        assert artifact_sync_version_enabled() is False
        monkeypatch.setenv(ARTIFACT_SYNC_VERSION_ENV, "no")
        assert artifact_sync_version_enabled() is False
        monkeypatch.setenv(ARTIFACT_SYNC_VERSION_ENV, "yes")
        assert artifact_sync_version_enabled() is True
        monkeypatch.setenv(ARTIFACT_SYNC_VERSION_ENV, "invalid")
        assert artifact_sync_version_enabled() is True

        assert artifact_dir() is None
        monkeypatch.setenv(ARTIFACT_DIR_ENV, str(tmp_path / "artifacts"))
        assert artifact_dir() == tmp_path / "artifacts"
        monkeypatch.setenv(ARTIFACT_DIR_ENV, "")
        assert artifact_dir() is None


class TestArtifactVersionConvergence:
    @pytest.mark.django_db
    def test_node_b_overwrites_local_version_and_keeps_history(self, tmp_path):
        counter = tmp_path / "activate.count"
        archive_v1 = _build_archive(tmp_path, "acme_conv", version="0.1.0", value="v1", counter=counter)
        archive_v2 = _build_archive(tmp_path, "acme_conv", version="0.2.0", value="v2", counter=counter)
        root_a = tmp_path / "node_a"
        root_b = tmp_path / "node_b"
        host_a = RuntimePluginHost(root_a, state_backend="db")
        assert host_a.install_archive(archive_v1, enable=True, policy="allow-unsigned")["ok"] is True
        row = PackageInstallation.objects.get(package_id="acme_conv")
        installer_path = row.path
        assert counter.read_text(encoding="utf-8") == "1"

        host_b = RuntimePluginHost(root_b, state_backend="db")
        first = host_b.sync()
        assert first["ok"] is True, first
        assert load_package_manifest(root_b / "acme_conv").version == "0.1.0"
        assert host_b.manager.get("acme_conv").state is PluginState.ENABLED

        upgraded = host_a.upgrade_archive(archive_v2, policy="allow-unsigned")
        assert upgraded["ok"] is True, upgraded
        sha_v2 = _sha256(archive_v2)
        row.refresh_from_db()
        assert row.version == "0.2.0" and row.artifact_sha256 == sha_v2

        second = host_b.sync()
        assert second["ok"] is True, second
        assert load_package_manifest(root_b / "acme_conv").version == "0.2.0"
        status = host_b.manager.get("acme_conv")
        assert status is not None and status.version == "0.2.0" and status.state is PluginState.ENABLED
        history = list((root_b / ".history" / "acme_conv").iterdir())
        assert history and any(load_package_manifest(item).version == "0.1.0" for item in history)
        # 升级是新激活代次：A 已为 v2 执行一次 on_activate，B 只同步不能再领跑。
        assert counter.read_text(encoding="utf-8") == "11"
        row.refresh_from_db()
        assert row.path == installer_path

    @pytest.mark.django_db
    def test_convergence_disabled_keeps_local_version(self, tmp_path, monkeypatch):
        archive_v1 = _build_archive(tmp_path, "acme_off", version="0.1.0", value="v1")
        archive_v2 = _build_archive(tmp_path, "acme_off", version="0.2.0", value="v2")
        root_a = tmp_path / "node_a"
        root_b = tmp_path / "node_b"
        host_a = RuntimePluginHost(root_a, state_backend="db")
        assert host_a.install_archive(archive_v1, enable=True, policy="allow-unsigned")["ok"] is True
        host_b = RuntimePluginHost(root_b, state_backend="db")
        assert host_b.sync()["ok"] is True
        assert load_package_manifest(root_b / "acme_off").version == "0.1.0"

        monkeypatch.setenv(ARTIFACT_SYNC_VERSION_ENV, "0")
        assert host_a.upgrade_archive(archive_v2, policy="allow-unsigned")["ok"] is True
        summary = host_b.sync()
        assert summary["ok"] is True, summary
        assert load_package_manifest(root_b / "acme_off").version == "0.1.0"
        assert host_b.manager.get("acme_off").version == "0.1.0"

    @pytest.mark.django_db
    def test_rollback_updates_installation_and_converges_other_node(self, tmp_path):
        archive_v1 = _build_archive(tmp_path, "acme_rb", version="0.1.0", value="v1")
        archive_v2 = _build_archive(tmp_path, "acme_rb", version="0.2.0", value="v2")
        sha_v1 = _sha256(archive_v1)
        root_a = tmp_path / "node_a"
        root_b = tmp_path / "node_b"
        host_a = RuntimePluginHost(root_a, state_backend="db")
        assert host_a.install_archive(archive_v1, enable=True, policy="allow-unsigned")["ok"] is True
        row = PackageInstallation.objects.get(package_id="acme_rb")
        installer_path = row.path
        host_b = RuntimePluginHost(root_b, state_backend="db")
        assert host_b.sync()["ok"] is True
        assert host_a.upgrade_archive(archive_v2, policy="allow-unsigned")["ok"] is True
        assert host_b.sync()["ok"] is True
        assert load_package_manifest(root_b / "acme_rb").version == "0.2.0"

        rolled = host_a.rollback("acme_rb")
        assert rolled["ok"] is True, rolled
        assert rolled["plugin"]["version"] == "0.1.0"
        row.refresh_from_db()
        assert row.version == "0.1.0"
        assert row.artifact_sha256 == sha_v1
        assert row.path == installer_path

        summary = host_b.sync()
        assert summary["ok"] is True, summary
        assert load_package_manifest(root_b / "acme_rb").version == "0.1.0"
        status = host_b.manager.get("acme_rb")
        assert status is not None and status.version == "0.1.0" and status.state is PluginState.ENABLED
        row.refresh_from_db()
        assert row.path == installer_path

    @pytest.mark.django_db
    def test_keeps_recent_two_artifacts_and_rollback_pulls_retained_version(self, tmp_path):
        archive_v1 = _build_archive(tmp_path, "acme_keep", version="0.1.0", value="v1")
        archive_v2 = _build_archive(tmp_path, "acme_keep", version="0.2.0", value="v2")
        archive_v3 = _build_archive(tmp_path, "acme_keep", version="0.3.0", value="v3")
        sha_v2 = _sha256(archive_v2)
        sha_v3 = _sha256(archive_v3)
        host_a = RuntimePluginHost(tmp_path / "node_a", state_backend="db")
        assert host_a.install_archive(archive_v1, enable=True, policy="allow-unsigned")["ok"] is True
        assert host_a.upgrade_archive(archive_v2, policy="allow-unsigned")["ok"] is True
        assert host_a.upgrade_archive(archive_v3, policy="allow-unsigned")["ok"] is True
        shas = set(PackageArtifact.objects.filter(package_id="acme_keep").values_list("artifact_sha256", flat=True))
        assert shas == {sha_v2, sha_v3}

        rolled = host_a.rollback("acme_keep")
        assert rolled["ok"] is True, rolled
        assert rolled["plugin"]["version"] == "0.2.0"
        row = PackageInstallation.objects.get(package_id="acme_keep")
        assert row.version == "0.2.0"
        assert row.artifact_sha256 == sha_v2

        root_b = tmp_path / "node_b"
        host_b = RuntimePluginHost(root_b, state_backend="db")
        summary = host_b.sync()
        assert summary["ok"] is True, summary
        assert load_package_manifest(root_b / "acme_keep").version == "0.2.0"
        assert host_b.manager.get("acme_keep").state is PluginState.ENABLED

    @pytest.mark.django_db
    def test_rollback_without_matching_artifact_clears_sha(self, tmp_path, monkeypatch):
        # 安装 / 升级后移除制品锚点，构造历史版本无制品记录的场景；回滚及后续
        # strict 校验仍走默认严格路径，验证旧摘要会被清空且不被误判。
        monkeypatch.setenv(LOCAL_VERIFY_ENV, "off")
        archive_v1 = _build_archive(tmp_path, "acme_nosha", version="0.1.0", value="v1")
        archive_v2 = _build_archive(tmp_path, "acme_nosha", version="0.2.0", value="v2")
        host_a = RuntimePluginHost(tmp_path / "node_a", state_backend="db")
        assert host_a.install_archive(archive_v1, enable=True, policy="allow-unsigned")["ok"] is True
        assert host_a.upgrade_archive(archive_v2, policy="allow-unsigned")["ok"] is True
        PackageArtifact.objects.filter(package_id="acme_nosha").delete()
        assert not PackageArtifact.objects.filter(package_id="acme_nosha").exists()

        monkeypatch.setenv(LOCAL_VERIFY_ENV, "strict")
        blocked = host_a.rollback("acme_nosha")
        assert blocked["ok"] is False, blocked
        assert blocked["problems"][0]["code"] == "XADM-PKG-409"
        assert "XADM-PKG-402" in blocked["error"]
        assert load_package_manifest(host_a.root / "acme_nosha").version == "0.2.0"
        row = PackageInstallation.objects.get(package_id="acme_nosha")
        assert row.version == "0.2.0"
        assert row.artifact_sha256 == _sha256(archive_v2)
        assert host_a.manager.get("acme_nosha").version == "0.2.0"

        # 显式关闭本地复核后允许回滚到无制品锚的历史版本，且不得沿用新版本摘要。
        monkeypatch.setenv(LOCAL_VERIFY_ENV, "off")
        rolled = host_a.rollback("acme_nosha")
        assert rolled["ok"] is True, rolled
        row.refresh_from_db()
        assert row.version == "0.1.0"
        assert row.artifact_sha256 == ""

        root_b = tmp_path / "node_b"
        host_b = RuntimePluginHost(root_b, state_backend="db")
        summary = host_b.sync()
        assert summary["ok"] is True, summary
        assert not (root_b / "acme_nosha").exists()
        assert host_b.manager.get("acme_nosha") is None
        assert not any(item["code"] in {"XADM-PKG-404", "XADM-PKG-402"} for item in summary["problems"])


class TestArtifactDirFallback:
    @pytest.mark.django_db
    def test_large_artifact_stored_in_dir_and_fetched_back(self, tmp_path, monkeypatch):
        monkeypatch.setenv(SIZE_ENV, "10")
        shared = tmp_path / "shared"
        monkeypatch.setenv(ARTIFACT_DIR_ENV, str(shared))
        archive = tmp_path / "big.xadminpkg"
        payload = b"payload-over-limit"
        archive.write_bytes(payload)
        sha = hashlib.sha256(payload).hexdigest()

        stored = store_package_artifact("big_pkg", "1.0.0", sha, archive)
        assert stored is not None
        assert stored["storage"] == "file"
        assert stored["size"] == len(payload)
        file_path = Path(stored["path"])
        assert file_path.is_file() and file_path.read_bytes() == payload
        assert not PackageArtifact.objects.filter(package_id="big_pkg").exists()
        assert fetch_package_artifact("big_pkg", sha) == payload

        records = list_package_artifacts("big_pkg")
        assert any(item.get("storage") == "file" and item["artifact_sha256"] == sha for item in records)
        assert all("content" not in item for item in records)
        assert delete_package_artifacts("big_pkg", sha) == 1
        assert not file_path.exists()
        assert fetch_package_artifact("big_pkg", sha) is None

    @pytest.mark.django_db
    def test_prune_keeps_latest_two_dir_files(self, tmp_path, monkeypatch):
        monkeypatch.setenv(SIZE_ENV, "1")
        shared = tmp_path / "shared"
        monkeypatch.setenv(ARTIFACT_DIR_ENV, str(shared))
        shas: list[str] = []
        paths: list[Path] = []
        for index, version in enumerate(("1.0.0", "2.0.0", "3.0.0")):
            archive = tmp_path / f"big-{index}.xadminpkg"
            payload = f"artifact-payload-{index}".encode()
            archive.write_bytes(payload)
            sha = hashlib.sha256(payload).hexdigest()
            stored = store_package_artifact("big_prune", version, sha, archive)
            assert stored is not None and stored["storage"] == "file"
            path = Path(stored["path"])
            os.utime(path, (1000 + index, 1000 + index))
            shas.append(sha)
            paths.append(path)

        removed = prune_package_artifacts("big_prune", shas[2], keep_count=2)
        assert removed == 1
        assert paths[2].is_file() and paths[1].is_file()
        assert not paths[0].exists()
        assert fetch_package_artifact("big_prune", shas[1]) == b"artifact-payload-1"

    @pytest.mark.django_db
    def test_over_limit_without_dir_still_returns_none(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv(SIZE_ENV, "10")
        archive = tmp_path / "big.xadminpkg"
        payload = b"payload-over-limit"
        archive.write_bytes(payload)
        sha = hashlib.sha256(payload).hexdigest()

        with caplog.at_level(logging.WARNING):
            stored = store_package_artifact("big_none", "1.0.0", sha, archive)

        assert stored is None
        assert not PackageArtifact.objects.filter(package_id="big_none").exists()
        assert any("大小上限" in record.getMessage() for record in caplog.records)

    @pytest.mark.django_db
    def test_node_b_pulls_large_archive_via_shared_dir(self, tmp_path, monkeypatch):
        monkeypatch.setenv(SIZE_ENV, "16")
        shared = tmp_path / "shared"
        monkeypatch.setenv(ARTIFACT_DIR_ENV, str(shared))
        counter = tmp_path / "activate.count"
        archive = _build_archive(tmp_path, "acme_shared", version="0.1.0", value="v1", counter=counter)
        root_a = tmp_path / "node_a"
        root_b = tmp_path / "node_b"
        host_a = RuntimePluginHost(root_a, state_backend="db")
        installed = host_a.install_archive(archive, enable=True, policy="allow-unsigned")
        assert installed["ok"] is True, installed
        assert not PackageArtifact.objects.filter(package_id="acme_shared").exists()
        sha = _sha256(archive)
        files = list((shared / "acme_shared").glob("*.xadminpkg"))
        assert [item.stem for item in files] == [sha]
        assert fetch_package_artifact("acme_shared", sha) == archive.read_bytes()

        host_b = RuntimePluginHost(root_b, state_backend="db")
        summary = host_b.sync()
        assert summary["ok"] is True, summary
        assert (root_b / "acme_shared" / "xadmin.json").is_file()
        assert load_package_manifest(root_b / "acme_shared").version == "0.1.0"
        assert host_b.manager.get("acme_shared").state is PluginState.ENABLED
        assert counter.read_text(encoding="utf-8") == "1"
        row = PackageInstallation.objects.get(package_id="acme_shared")
        assert row.path == str(root_a / "acme_shared")
