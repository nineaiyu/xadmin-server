# -*- coding: utf-8 -*-
"""运行时插件托管宿主（RuntimePluginHost）单测：发现 / 启停 / 热重载 / 安装升级 / 轮询."""

from __future__ import annotations

import json
import threading
import time

import pytest

from common.core.events import list_event_handlers
from common.core.package import load_package_manifest
from common.core.plugin.extension_points import get_extension_registry
from common.core.plugin.lifecycle import PluginState, get_plugin_manager
from common.core.plugin.permissions import PermissionPolicy
from devtools.services import plugin_runtime_startup
from devtools.services.plugin_runtime_host import (
    RuntimePluginHost,
    get_runtime_host,
    maybe_start_runtime_watch,
    reset_runtime_host,
)
from devtools.services.plugin_runtime_store import read_state, snapshot_files, state_file, write_state
from tests.unit.devtools._plugin_runtime_helpers import (
    PROBE_POINT,
    build_plugin_archive,
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    events_for,
    plugin_source,
    records_for,
    write_plugin,
)

CAPABILITY = "acme.runtime.value"


def _probe_provider():
    contribution = get_extension_registry().get(PROBE_POINT, CAPABILITY)
    return None if contribution is None else contribution.provider


def _wait_until(predicate, timeout: float = 3.0, interval: float = 0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class TestDiscover:
    def test_dependency_order_and_invalid_manifest_isolation(self, tmp_path):
        write_plugin(tmp_path, "plugin_b", version="1.2.0", source=plugin_source("b"))
        write_plugin(
            tmp_path,
            "plugin_a",
            dirname="zeta_dir",
            source=plugin_source("a"),
            requires=("plugin_b>=1",),
        )
        write_plugin(tmp_path, "plugin_c", source=plugin_source("c"))
        bad = tmp_path / "broken"
        bad.mkdir()
        (bad / "xadmin.json").write_text("{not json", encoding="utf-8")

        host = RuntimePluginHost(tmp_path)
        manifests = host.discover()

        ids = [item.id for item in manifests]
        assert ids.index("plugin_b") < ids.index("plugin_a")
        assert set(ids) == {"plugin_a", "plugin_b", "plugin_c"}
        assert "broken" not in ids
        assert any(problem.code == "XADM-PKG-101" for problem in host.errors)
        assert host.order.index("plugin_b") < host.order.index("plugin_a")
        plugins = host.list_plugins()
        invalid = next(item for item in plugins if item["id"] == "broken")
        assert invalid["available"] is False
        assert invalid["state"] == "invalid"
        assert "XADM-PKG-101" in invalid["error"]

    def test_missing_dependency_and_cycle_report_problems_without_crashing(self, tmp_path):
        write_plugin(tmp_path, "needs_ghost", source=plugin_source(), requires=("ghost>=1",))
        write_plugin(tmp_path, "cycle_x", source=plugin_source(), requires=("cycle_y",))
        write_plugin(tmp_path, "cycle_y", source=plugin_source(), requires=("cycle_x",))

        host = RuntimePluginHost(tmp_path)
        host.discover()

        codes = {problem.code for problem in host.problems}
        assert "XADM-PKG-203" in codes
        assert "XADM-PKG-213" in codes
        assert "cycle_x" not in host.order and "cycle_y" not in host.order
        assert host.status("needs_ghost")["available"] is True

    def test_incompatible_host_does_not_break_other_plugins(self, tmp_path):
        write_plugin(tmp_path, "too_new", source=plugin_source(), host=">=9,<10")
        write_plugin(tmp_path, "good", source=plugin_source("ok"))
        write_state(tmp_path, ["too_new", "good"])

        host = RuntimePluginHost(tmp_path)
        summary = host.sync()

        assert summary["ok"] is False
        good = next(item for item in summary["plugins"] if item["id"] == "good")
        bad = next(item for item in summary["plugins"] if item["id"] == "too_new")
        assert good["state"] == "enabled" and not good["error"]
        assert bad["error"]
        assert any(problem["code"] == "XADM-PKG-206" for problem in summary["problems"])

    def test_scaffold_distribution_nested_layout_discovery_and_reload(self, tmp_path):
        """脚手架分发型目录（外层分发根 + 内层包目录）可被发现并触发热重载。"""

        dist = tmp_path / "my-notes"
        package_dir = write_plugin(dist, "my_notes", source=plugin_source("nested"))
        host = RuntimePluginHost(tmp_path)

        manifests = host.discover()
        assert [item.id for item in manifests] == ["my_notes"]
        assert host.enable("my_notes")["ok"] is True
        host.scan_changes()

        (package_dir / "plugin.py").write_text(plugin_source("nested_v2"), encoding="utf-8")
        result = host.reload_changed()

        assert result["changed"] is True
        assert result["changed_ids"] == ["my_notes"]
        assert result["reloaded"] == ["my_notes"]
        assert host.status("my_notes")["state"] == "enabled"


class TestStateAndLifecycle:
    def test_state_file_missing_or_corrupt_falls_back_to_empty(self, tmp_path):
        write_plugin(tmp_path, "acme_p", source=plugin_source())
        assert read_state(tmp_path / "absent") == {"enabled": []}
        state_file(tmp_path).write_text("{broken", encoding="utf-8")
        assert read_state(tmp_path) == {"enabled": []}
        state_file(tmp_path).write_text(json.dumps({"enabled": "bad"}), encoding="utf-8")
        assert read_state(tmp_path) == {"enabled": []}
        state_file(tmp_path).write_text(json.dumps({"enabled": ["acme_p", "acme_p", 1]}), encoding="utf-8")
        assert read_state(tmp_path) == {"enabled": ["acme_p"]}

    def test_unknown_enabled_ids_are_preserved(self, tmp_path):
        write_plugin(tmp_path, "acme_p", source=plugin_source())
        write_state(tmp_path, ["ghost_plugin"])

        host = RuntimePluginHost(tmp_path)
        assert host.enable("acme_p")["ok"] is True
        assert read_state(tmp_path)["enabled"] == ["ghost_plugin", "acme_p"]

        assert host.disable("acme_p")["ok"] is True
        assert read_state(tmp_path)["enabled"] == ["ghost_plugin"]
        assert not any(item["id"] == "ghost_plugin" for item in host.list_plugins())

    def test_enable_disable_persists_state_and_releases_registrations(self, tmp_path):
        write_plugin(
            tmp_path,
            "acme_p",
            source=plugin_source("v1", capability=CAPABILITY, search=True, subscribe=True),
        )
        host = RuntimePluginHost(tmp_path)

        summary = host.sync()
        plugin = next(item for item in summary["plugins"] if item["id"] == "acme_p")
        assert plugin["state"] == "discovered"
        assert plugin["enabled"] is False
        assert events_for("acme_p") == []

        enabled = host.enable("acme_p")
        assert enabled["ok"] is True
        assert enabled["plugin"]["state"] == "enabled"
        assert enabled["plugin"]["enabled"] is True
        assert read_state(tmp_path)["enabled"] == ["acme_p"]
        assert "register" in events_for("acme_p") and "on_enable" in events_for("acme_p")
        assert _probe_provider()() == "v1"
        assert get_extension_registry().get(PROBE_POINT, CAPABILITY).package == "acme_p"
        assert len(list_event_handlers("core.plugin.lifecycle")) == 1
        report = host.manager.extension_registry.call("core.search.provider", "hi")
        assert report.results == ([{"value": "v1:hi"}],)

        status = host.status("acme_p")
        assert status["ok"] is True
        assert status["enabled"] is True
        assert status["service_count"] >= 1
        extension_ids = {item["contribution_id"] for item in status["extensions"]}
        assert {"acme_p.search", CAPABILITY} <= extension_ids
        assert status["extension_counts"] == {"core.data.export_formatter": 1, "core.search.provider": 1}
        assert status["state"] == "enabled"

        disabled = host.disable("acme_p")
        assert disabled["ok"] is True
        assert disabled["plugin"]["enabled"] is False
        assert read_state(tmp_path)["enabled"] == []
        assert _probe_provider() is None
        assert list_event_handlers("core.plugin.lifecycle") == ()
        assert host.manager.get("acme_p").state is PluginState.DISCOVERED
        assert "on_disable" in events_for("acme_p") and "on_unload" in events_for("acme_p")

    def test_enable_unknown_plugin_returns_301_and_keeps_state(self, tmp_path):
        host = RuntimePluginHost(tmp_path)
        result = host.enable("ghost")
        assert result["ok"] is False
        assert result["problems"][0]["code"] == "XADM-PKG-301"
        assert not state_file(tmp_path).exists()

    def test_enable_failure_rolls_back_state_file(self, tmp_path):
        write_plugin(tmp_path, "bad_p", source=plugin_source(raise_in="register"))
        host = RuntimePluginHost(tmp_path)

        result = host.enable("bad_p")

        assert result["ok"] is False
        assert result["error"]
        assert result["plugin"]["enabled"] is False
        assert read_state(tmp_path)["enabled"] == []
        assert host.manager.get("bad_p").state is not PluginState.ENABLED

    def test_sync_failure_isolated_between_plugins(self, tmp_path):
        write_plugin(tmp_path, "bad_p", source=plugin_source(raise_in="on_enable"))
        write_plugin(tmp_path, "good_p", source=plugin_source("ok"))
        write_state(tmp_path, ["bad_p", "good_p"])
        host = RuntimePluginHost(tmp_path)

        summary = host.sync()

        assert summary["ok"] is False
        by_id = {item["id"]: item for item in summary["plugins"]}
        assert by_id["good_p"]["state"] == "enabled" and not by_id["good_p"]["error"]
        assert by_id["bad_p"]["enabled"] is False and by_id["bad_p"]["error"]
        assert host.manager.get("good_p").state is PluginState.ENABLED

    def test_dependency_problem_blocks_enable(self, tmp_path):
        write_plugin(tmp_path, "needs_ghost", source=plugin_source(), requires=("ghost>=1",))
        host = RuntimePluginHost(tmp_path)

        result = host.enable("needs_ghost")

        assert result["ok"] is False
        assert result["problems"][0]["code"] == "XADM-PKG-203"
        assert read_state(tmp_path)["enabled"] == []

    def test_health_and_status_missing(self, tmp_path):
        write_plugin(tmp_path, "acme_p", source=plugin_source())
        host = RuntimePluginHost(tmp_path)
        host.sync()
        health = host.health()
        assert health["root"] == str(tmp_path)
        assert health["counts"]["total"] == 1
        assert health["watching"] is False
        assert "manager" in health
        missing = host.status("ghost")
        assert missing["ok"] is False
        assert missing["problems"][0]["code"] == "XADM-PKG-301"

    def test_custom_permission_policy_is_injected(self, tmp_path):
        write_plugin(
            tmp_path,
            "acme_p",
            source=plugin_source(capability=CAPABILITY),
            permissions=(),
        )
        host = RuntimePluginHost(
            tmp_path,
            policy=PermissionPolicy(trusted_permissions=("service.register", "extension.register")),
        )
        result = host.enable("acme_p")
        assert result["ok"] is True
        assert _probe_provider()() == "v1"


class TestRuntimeDeclarationPayload:
    def test_list_and_status_expose_runtime_capabilities_and_requires_restart(self, tmp_path):
        write_plugin(
            tmp_path,
            "declared_p",
            source=plugin_source(),
            runtime={"capabilities": ["routes", "menus"]},
        )
        write_plugin(tmp_path, "restart_p", source=plugin_source(), runtime={"requiresRestart": True})
        write_plugin(tmp_path, "dual_p", source=plugin_source(), apps=("dual_app",))
        broken = tmp_path / "broken"
        broken.mkdir()
        (broken / "xadmin.json").write_text("{bad", encoding="utf-8")
        host = RuntimePluginHost(tmp_path)

        plugins = {item["id"]: item for item in host.list_plugins()}
        assert plugins["declared_p"]["runtime_capabilities"] == ["routes", "menus"]
        assert plugins["declared_p"]["requires_restart"] is False
        assert plugins["restart_p"]["runtime_capabilities"] == []
        assert plugins["restart_p"]["requires_restart"] is True
        assert plugins["dual_p"]["runtime_capabilities"] == []
        assert plugins["dual_p"]["requires_restart"] is True
        assert plugins["broken"]["runtime_capabilities"] == []
        assert plugins["broken"]["requires_restart"] is False

        status = host.status("declared_p")
        assert status["runtime_capabilities"] == ["routes", "menus"]
        assert status["requires_restart"] is False
        assert status["plugin"]["runtime_capabilities"] == ["routes", "menus"]
        dual_status = host.status("dual_p")
        assert dual_status["runtime_capabilities"] == []
        assert dual_status["requires_restart"] is True


class TestReload:
    def test_reload_picks_up_new_plugin_code_and_keeps_enabled(self, tmp_path):
        plugin_dir = write_plugin(tmp_path, "acme_p", source=plugin_source("v1", search=True))
        host = RuntimePluginHost(tmp_path)
        assert host.enable("acme_p")["ok"] is True

        (plugin_dir / "plugin.py").write_text(plugin_source("v2", search=True), encoding="utf-8")
        result = host.reload("acme_p")

        assert result["ok"] is True
        assert result["state"] == "enabled"
        assert read_state(tmp_path)["enabled"] == ["acme_p"]
        report = host.manager.extension_registry.call("core.search.provider", "q")
        assert report.results == ([{"value": "v2:q"}],)
        assert host.manager.get("acme_p").state is PluginState.ENABLED

    def test_reload_unregistered_plugin_adds_descriptor_only_when_disabled(self, tmp_path):
        plugin_dir = write_plugin(tmp_path, "acme_p", source=plugin_source("v1", search=True))
        host = RuntimePluginHost(tmp_path)
        assert host.reload("acme_p")["ok"] is True
        assert host.manager.get("acme_p").state is PluginState.DISCOVERED

        (plugin_dir / "plugin.py").write_text(plugin_source("v2", search=True), encoding="utf-8")
        assert host.reload("acme_p")["ok"] is True
        assert host.manager.get("acme_p").state is PluginState.DISCOVERED
        assert host.enable("acme_p")["ok"] is True
        report = host.manager.extension_registry.call("core.search.provider", "q")
        assert report.results == ([{"value": "v2:q"}],)

    def test_reload_failure_returns_problem_and_keeps_old_state(self, tmp_path):
        plugin_dir = write_plugin(tmp_path, "acme_p", source=plugin_source("v1", search=True))
        host = RuntimePluginHost(tmp_path)
        assert host.enable("acme_p")["ok"] is True

        (plugin_dir / "plugin.py").write_text(plugin_source(raise_in="register"), encoding="utf-8")
        result = host.reload("acme_p")

        assert result["ok"] is False
        assert result["problems"]
        assert host.manager.get("acme_p").state is PluginState.ENABLED
        report = host.manager.extension_registry.call("core.search.provider", "q")
        assert report.results == ([{"value": "v1:q"}],)

    def test_reload_unknown_returns_301(self, tmp_path):
        host = RuntimePluginHost(tmp_path)
        result = host.reload("ghost")
        assert result["ok"] is False
        assert result["problems"][0]["code"] == "XADM-PKG-301"


class TestArchiveInstall:
    def test_install_enable_conflict_and_upgrade(self, tmp_path):
        staging = tmp_path / "staging"
        v1 = write_plugin(
            staging,
            "acme_pkg",
            version="0.1.0",
            source=plugin_source("v1", search=True),
        )
        archive_v1 = build_plugin_archive(v1, tmp_path / "archives" / "acme_pkg-0.1.0.xadminpkg")
        runtime_root = tmp_path / "runtime"
        host = RuntimePluginHost(runtime_root)

        installed = host.install_archive(archive_v1, enable=True)
        assert installed["ok"] is True, installed
        assert installed["package_id"] == "acme_pkg"
        assert installed["enabled"] is True
        target = runtime_root / "acme_pkg"
        assert (target / "xadmin.json").is_file()
        assert (target / "plugin.py").is_file()
        assert not (target / "manifest.json").exists()
        manifest = load_package_manifest(target)
        assert manifest.id == "acme_pkg" and manifest.version == "0.1.0"
        assert read_state(runtime_root)["enabled"] == ["acme_pkg"]
        report = host.manager.extension_registry.call("core.search.provider", "x")
        assert report.results == ([{"value": "v1:x"}],)

        conflict = host.install_archive(archive_v1)
        assert conflict["ok"] is False
        assert conflict["problems"][0]["code"] == "XADM-PKG-409"

        overwritten = host.install_archive(archive_v1, overwrite=True)
        assert overwritten["ok"] is True

        # v2 升级：保留启用状态并热更新到新版本
        v2 = write_plugin(staging, "acme_pkg_v2", version="0.2.0", source=plugin_source("v2", search=True))
        (v2 / "xadmin.json").write_text(
            (v2 / "xadmin.json").read_text(encoding="utf-8").replace('"acme_pkg_v2"', '"acme_pkg"'),
            encoding="utf-8",
        )
        archive_v2 = build_plugin_archive(v2, tmp_path / "archives" / "acme_pkg-0.2.0.xadminpkg")
        upgraded = host.upgrade_archive(archive_v2)
        assert upgraded["ok"] is True, upgraded
        assert upgraded["version"] == "0.2.0"
        assert upgraded["enabled"] is True
        assert read_state(runtime_root)["enabled"] == ["acme_pkg"]
        assert host.manager.get("acme_pkg").version == "0.2.0"
        report = host.manager.extension_registry.call("core.search.provider", "x")
        assert report.results == ([{"value": "v2:x"}],)

        # 同版本替换源码也要 reload 生效
        (v2 / "plugin.py").write_text(plugin_source("v3", search=True), encoding="utf-8")
        same_version = build_plugin_archive(v2, tmp_path / "archives" / "acme_pkg-0.2.0-same.xadminpkg")
        assert host.upgrade_archive(same_version)["ok"] is True
        report = host.manager.extension_registry.call("core.search.provider", "x")
        assert report.results == ([{"value": "v3:x"}],)

    def test_install_missing_or_corrupt_archive_returns_problem_code(self, tmp_path):
        host = RuntimePluginHost(tmp_path / "runtime")
        missing = host.install_archive(tmp_path / "absent.xadminpkg")
        assert missing["ok"] is False
        assert missing["problems"][0]["code"] == "XADM-PKG-401"
        corrupt = tmp_path / "corrupt.xadminpkg"
        corrupt.write_bytes(b"not a zip")
        result = host.install_archive(corrupt)
        assert result["ok"] is False
        assert result["problems"][0]["code"] == "XADM-PKG-401"

    def test_install_archive_with_signature_requires_key(self, tmp_path):
        cryptography = pytest.importorskip("cryptography")
        del cryptography
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        private_key = Ed25519PrivateKey.generate()
        key_path = tmp_path / "private.key"
        key_path.write_bytes(
            private_key.private_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PrivateFormat.Raw,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
        )
        public_path = tmp_path / "public.key"
        public_path.write_bytes(public_key)
        staging = write_plugin(tmp_path / "staging", "signed_p", source=plugin_source("signed"))
        archive = build_plugin_archive(staging, tmp_path / "signed.xadminpkg", sign_key=key_path)
        host = RuntimePluginHost(tmp_path / "runtime")

        no_key = host.install_archive(archive)
        assert no_key["ok"] is False
        assert no_key["problems"][0]["code"] == "XADM-PKG-403"
        with_key = host.install_archive(archive, key_path=public_path)
        assert with_key["ok"] is True

    def test_upgrade_signed_archive_rejects_wrong_key_and_keeps_version(self, tmp_path):
        pytest.importorskip("cryptography")
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        def keypair(prefix):
            private_key = Ed25519PrivateKey.generate()
            private_path = tmp_path / f"{prefix}.key"
            private_path.write_bytes(
                private_key.private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                )
            )
            public_path = tmp_path / f"{prefix}.pub"
            public_path.write_bytes(
                private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
            )
            return private_path, public_path

        private_a, public_a = keypair("a")
        _private_b, public_b = keypair("b")
        staging = tmp_path / "staging"
        v1 = write_plugin(staging, "signed_p", version="0.1.0", source=plugin_source("v1"))
        archive_v1 = build_plugin_archive(v1, tmp_path / "archives" / "signed_p-0.1.0.xadminpkg", sign_key=private_a)
        host = RuntimePluginHost(tmp_path / "runtime")
        assert host.install_archive(archive_v1, key_path=public_a)["ok"] is True

        v2 = write_plugin(staging, "signed_p_v2", version="0.2.0", source=plugin_source("v2"))
        (v2 / "xadmin.json").write_text(
            (v2 / "xadmin.json").read_text(encoding="utf-8").replace('"signed_p_v2"', '"signed_p"'),
            encoding="utf-8",
        )
        archive_v2 = build_plugin_archive(v2, tmp_path / "archives" / "signed_p-0.2.0.xadminpkg", sign_key=private_a)

        wrong = host.upgrade_archive(archive_v2, key_path=public_b)
        assert wrong["ok"] is False
        assert wrong["problems"][0]["code"] == "XADM-PKG-403"
        missing = host.upgrade_archive(archive_v2)
        assert missing["ok"] is False
        assert missing["problems"][0]["code"] == "XADM-PKG-403"
        assert host.manager.get("signed_p").version == "0.1.0"

        upgraded = host.upgrade_archive(archive_v2, key_path=public_a)
        assert upgraded["ok"] is True
        assert host.manager.get("signed_p").version == "0.2.0"


class TestArchiveRollback:
    def _build(self, tmp_path, package_id: str, version: str, value: str):
        staging = write_plugin(
            tmp_path / "staging", package_id, version=version, source=plugin_source(value, search=True)
        )
        return build_plugin_archive(staging, tmp_path / "archives" / f"{package_id}-{version}-{value}.xadminpkg")

    def _rename(self, staging_dir, target_id: str, source_id: str) -> None:
        manifest = staging_dir / "xadmin.json"
        manifest.write_text(
            manifest.read_text(encoding="utf-8").replace(f'"{source_id}"', f'"{target_id}"'), encoding="utf-8"
        )

    def test_rollback_restores_previous_version_and_prunes_history(self, tmp_path):
        runtime_root = tmp_path / "runtime"
        host = RuntimePluginHost(runtime_root)
        assert host.install_archive(self._build(tmp_path, "acme_pkg", "0.1.0", "v1"), enable=True)["ok"] is True

        v2_dir = write_plugin(
            tmp_path / "staging", "acme_pkg_v2", version="0.2.0", source=plugin_source("v2", search=True)
        )
        self._rename(v2_dir, "acme_pkg", "acme_pkg_v2")
        archive_v2 = build_plugin_archive(v2_dir, tmp_path / "archives" / "acme_pkg-0.2.0.xadminpkg")
        assert host.upgrade_archive(archive_v2)["ok"] is True

        v3_dir = write_plugin(
            tmp_path / "staging", "acme_pkg_v3", version="0.3.0", source=plugin_source("v3", search=True)
        )
        self._rename(v3_dir, "acme_pkg", "acme_pkg_v3")
        archive_v3 = build_plugin_archive(v3_dir, tmp_path / "archives" / "acme_pkg-0.3.0.xadminpkg")
        assert host.upgrade_archive(archive_v3)["ok"] is True
        assert len(list((runtime_root / ".history" / "acme_pkg").iterdir())) == 2
        assert ".history" not in {item.id for item in host.discover()}

        rolled = host.rollback("acme_pkg")

        assert rolled["ok"] is True, rolled
        assert rolled["action"] == "rollback"
        assert rolled["plugin"]["version"] == "0.2.0"
        assert rolled["plugin"]["enabled"] is True
        assert host.manager.get("acme_pkg").version == "0.2.0"
        report = host.manager.extension_registry.call("core.search.provider", "x")
        assert report.results == ([{"value": "v2:x"}],)
        assert read_state(runtime_root)["enabled"] == ["acme_pkg"]
        history_names = sorted(item.name for item in (runtime_root / ".history" / "acme_pkg").iterdir())
        assert len(history_names) == 2
        assert any("0.3.0" in name for name in history_names)

        again = host.rollback("acme_pkg")
        assert again["ok"] is True, again
        assert host.manager.get("acme_pkg").version == "0.3.0"

    def test_rollback_without_history_and_unknown_plugin(self, tmp_path):
        runtime_root = tmp_path / "runtime"
        write_plugin(runtime_root, "acme_pkg", source=plugin_source("v1"))
        host = RuntimePluginHost(runtime_root)

        failed = host.rollback("acme_pkg")

        assert failed["ok"] is False
        assert failed["action"] == "rollback"
        assert failed["problems"][0]["code"] == "XADM-PKG-409"
        assert failed["plugin"]["version"] == "1.0.0"
        assert failed["plugins"] and failed["order"] == ["acme_pkg"]

        missing = host.rollback("ghost")
        assert missing["ok"] is False
        assert missing["problems"][0]["code"] == "XADM-PKG-301"

    def test_rollback_sync_failure_restores_previous_version(self, tmp_path, monkeypatch):
        runtime_root = tmp_path / "runtime"
        host = RuntimePluginHost(runtime_root)
        assert host.install_archive(self._build(tmp_path, "acme_pkg", "0.1.0", "v1"), enable=True)["ok"] is True
        v2_dir = write_plugin(
            tmp_path / "staging", "acme_pkg_v2", version="0.2.0", source=plugin_source("v2", search=True)
        )
        self._rename(v2_dir, "acme_pkg", "acme_pkg_v2")
        archive_v2 = build_plugin_archive(v2_dir, tmp_path / "archives" / "acme_pkg-0.2.0.xadminpkg")
        assert host.upgrade_archive(archive_v2)["ok"] is True

        def boom():
            raise RuntimeError("sync boom")

        monkeypatch.setattr(host, "sync", boom)
        failed = host.rollback("acme_pkg")

        assert failed["ok"] is False
        assert failed["problems"][0]["code"] == "XADM-PKG-409"
        assert "同步失败" in failed["error"]
        manifest = load_package_manifest(runtime_root / "acme_pkg")
        assert manifest.version == "0.2.0"
        history_entries = list((runtime_root / ".history" / "acme_pkg").iterdir())
        assert len(history_entries) == 1
        assert load_package_manifest(history_entries[0]).version == "0.1.0"

    def test_rollback_records_audit(self, tmp_path, monkeypatch):
        from devtools.services import plugin_runtime_ops

        recorded: list[dict] = []

        def capture(action, package_id="", **kwargs):
            recorded.append({"action": action, "package_id": package_id, **kwargs})

        monkeypatch.setattr(plugin_runtime_ops, "record_plugin_audit", capture)
        runtime_root = tmp_path / "runtime"
        host = RuntimePluginHost(runtime_root)
        assert host.install_archive(self._build(tmp_path, "acme_pkg", "0.1.0", "v1"), enable=True)["ok"] is True
        v2_dir = write_plugin(tmp_path / "staging", "acme_pkg_v2", version="0.2.0", source=plugin_source("v2"))
        self._rename(v2_dir, "acme_pkg", "acme_pkg_v2")
        archive_v2 = build_plugin_archive(v2_dir, tmp_path / "archives" / "acme_pkg-0.2.0.xadminpkg")
        assert host.upgrade_archive(archive_v2)["ok"] is True

        rolled = host.rollback("acme_pkg", actor="tester")

        assert rolled["ok"] is True, rolled
        assert recorded[-1]["action"] == "rollback"
        assert recorded[-1]["package_id"] == "acme_pkg"
        assert recorded[-1]["actor"] == "tester"
        assert recorded[-1]["detail"]["ok"] is True


class TestWatcher:
    def test_scan_changes_and_reload_changed_hot_reloads_modified_plugin(self, tmp_path):
        plugin_dir = write_plugin(tmp_path, "acme_p", source=plugin_source("v1", search=True))
        write_state(tmp_path, ["acme_p"])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        host.scan_changes()  # 建立基线
        assert host.scan_changes()["changed"] is False

        (plugin_dir / "plugin.py").write_text(plugin_source("v2", search=True), encoding="utf-8")
        changes = host.scan_changes()
        assert changes["changed"] is True
        assert changes["changed_ids"] == ["acme_p"]
        assert changes["modified"] == ["acme_p"]

        result = host.reload_changed()
        assert result["changed"] is True
        assert result["reloaded"] == ["acme_p"]
        report = host.manager.extension_registry.call("core.search.provider", "q")
        assert report.results == ([{"value": "v2:q"}],)
        assert host.manager.get("acme_p").state is PluginState.ENABLED
        assert host.reload_changed()["changed"] is False

    def test_reload_changed_handles_state_file_add_remove_plugin(self, tmp_path):
        first = write_plugin(tmp_path, "first_p", source=plugin_source("v1", search=True))
        second = write_plugin(tmp_path, "second_p", source=plugin_source("v2"))
        write_state(tmp_path, ["first_p"])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        host.scan_changes()

        write_state(tmp_path, ["first_p", "second_p"])
        added = host.reload_changed()
        assert added["changed"] is True
        assert added["diff"]["state_changed"] is True
        assert host.manager.get("first_p").state is PluginState.ENABLED
        assert host.manager.get("second_p").state is PluginState.ENABLED

        removed_dir = tmp_path.parent / f"{tmp_path.name}-removed-first"
        first.rename(removed_dir)
        removed = host.reload_changed()
        assert removed["changed"] is True
        assert "first_p" in removed["removed_ids"]
        assert host.manager.get("first_p") is None
        assert read_state(tmp_path)["enabled"] == ["first_p", "second_p"]
        assert second.is_dir()

    def test_watcher_thread_reloads_and_stops_cleanly(self, tmp_path):
        plugin_dir = write_plugin(tmp_path, "acme_p", source=plugin_source("v1", search=True))
        write_state(tmp_path, ["acme_p"])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        try:
            assert host.start_watcher(interval=0.02) is True
            assert host.start_watcher(interval=0.02) is False
            assert host.is_watching() is True
            (plugin_dir / "plugin.py").write_text(plugin_source("v2", search=True), encoding="utf-8")
            assert _wait_until(lambda: host.manager.get("acme_p").restart_count >= 1)
            report = host.manager.extension_registry.call("core.search.provider", "q")
            assert report.results == ([{"value": "v2:q"}],)
        finally:
            assert host.stop_watcher() is True
            assert host.stop_watcher() is False
        assert host.is_watching() is False
        assert not any(
            thread.name == "xadmin-plugin-runtime-watcher" and thread.is_alive() for thread in threading.enumerate()
        )

    def test_watcher_multicycle_reload_disable_enable_and_remove(self, tmp_path):
        """连续热更新 / 状态文件停启 / 目录移除的多轮轮询闭环。"""

        plugin_dir = write_plugin(tmp_path, "acme_p", source=plugin_source("v1", search=True))
        write_state(tmp_path, ["acme_p"])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        try:
            assert host.start_watcher(interval=0.02) is True
            for version in ("v2", "v3"):
                (plugin_dir / "plugin.py").write_text(plugin_source(version, search=True), encoding="utf-8")
                assert _wait_until(
                    lambda expected=version: (
                        host.manager.extension_registry.call("core.search.provider", "q").results
                        == ([{"value": f"{expected}:q"}],)
                    )
                )

            write_state(tmp_path, [])
            assert _wait_until(
                lambda: (
                    host.manager.get("acme_p") is not None
                    and host.manager.get("acme_p").state is PluginState.DISCOVERED
                )
            )

            write_state(tmp_path, ["acme_p"])
            assert _wait_until(
                lambda: (
                    host.manager.get("acme_p") is not None and host.manager.get("acme_p").state is PluginState.ENABLED
                )
            )

            plugin_dir.rename(tmp_path.parent / f"{tmp_path.name}-removed-cycle")
            assert _wait_until(lambda: host.manager.get("acme_p") is None)
        finally:
            assert host.stop_watcher() is True
        assert not any(
            thread.name == "xadmin-plugin-runtime-watcher" and thread.is_alive() for thread in threading.enumerate()
        )

    def test_watcher_invalid_interval_raises(self, tmp_path):
        host = RuntimePluginHost(tmp_path)
        with pytest.raises(ValueError):
            host.start_watcher(interval=0)

    def test_reload_changed_version_bump_hot_swaps_once_and_same_version_reloads(self, tmp_path):
        plugin_dir = write_plugin(tmp_path, "acme_p", version="1.0.0", source=plugin_source("v1", search=True))
        write_state(tmp_path, ["acme_p"])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        host.scan_changes()

        manifest_path = plugin_dir / "xadmin.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["version"] = "2.0.0"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        (plugin_dir / "plugin.py").write_text(plugin_source("v2", search=True), encoding="utf-8")
        version_result = host.reload_changed()

        assert version_result["changed"] is True
        assert version_result["reloaded"] == []
        assert host.manager.get("acme_p").version == "2.0.0"
        assert host.manager.get("acme_p").restart_count == 1
        assert [item["value"] for item in records_for("acme_p", "on_load")] == ["v1", "v2"]
        assert [item["value"] for item in records_for("acme_p", "on_enable")] == ["v1", "v2"]

        (plugin_dir / "plugin.py").write_text(plugin_source("v3", search=True), encoding="utf-8")
        same_result = host.reload_changed()

        assert same_result["changed"] is True
        assert same_result["reloaded"] == ["acme_p"]
        assert [item["value"] for item in records_for("acme_p", "on_load")] == ["v1", "v2", "v3"]
        assert [item["value"] for item in records_for("acme_p", "on_enable")] == ["v1", "v2", "v3"]


class TestSnapshotFiles:
    def test_snapshot_files_ignores_cache_symlinks_and_returns_relative_signatures(self, tmp_path):
        plugin_root = tmp_path / "plugin"
        (plugin_root / "sub" / "nested").mkdir(parents=True)
        for ignored_dir in ("__pycache__", ".git", "node_modules"):
            (plugin_root / ignored_dir).mkdir()
            (plugin_root / ignored_dir / "ignored.txt").write_text("x", encoding="utf-8")
        (plugin_root / "plugin.py").write_text("VALUE = 1\n", encoding="utf-8")
        data_file = plugin_root / "sub" / "nested" / "data.json"
        data_file.write_text("{}", encoding="utf-8")
        (plugin_root / ".DS_Store").write_text("x", encoding="utf-8")
        (plugin_root / "cache.pyc").write_text("x", encoding="utf-8")
        (plugin_root / "cache.pyo").write_text("x", encoding="utf-8")
        outside = tmp_path / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        (plugin_root / "link.txt").symlink_to(outside)
        (plugin_root / "dirlink").symlink_to(tmp_path, target_is_directory=True)

        snapshot = snapshot_files(plugin_root)

        assert set(snapshot) == {"plugin.py", "sub/nested/data.json"}
        for relative in ("plugin.py", "sub/nested/data.json"):
            stat = (plugin_root / relative).stat()
            assert snapshot[relative] == [stat.st_mtime_ns, stat.st_size]
        assert snapshot_files(tmp_path / "missing") == {}


class TestStartupAndSingleton:
    def test_get_runtime_host_uses_env_root_and_resets(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        host = get_runtime_host()
        assert host.root == tmp_path.resolve()
        assert get_runtime_host() is host
        other = tmp_path / "other"
        assert get_runtime_host(other).root == other.resolve()
        assert get_runtime_host(other) is not host
        reset_runtime_host()
        assert get_runtime_host(tmp_path) is not host

    def test_singleton_host_registers_its_manager_as_process_default(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        host = get_runtime_host()
        assert get_plugin_manager() is host.manager
        assert get_plugin_manager().permission_policy is host.manager.permission_policy
        reset_runtime_host()
        assert get_plugin_manager() is not host.manager

    def test_default_manager_audit_hook_is_idempotent_on_singleton(self, tmp_path, monkeypatch):
        from devtools.services.plugin_audit import register_plugin_audit_hooks

        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        host = get_runtime_host()
        manager = get_plugin_manager()
        assert manager is host.manager
        assert len(manager._audit_hooks) == 1  # noqa: SLF001 宿主构造期已登记审计回调
        assert register_plugin_audit_hooks() is True
        assert register_plugin_audit_hooks(manager) is True
        assert len(manager._audit_hooks) == 1  # noqa: SLF001 WeakSet 幂等，不重复登记

    def test_singleton_strict_policy_visible_through_default_manager(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        write_plugin(tmp_path, "third_party_x", source=plugin_source(), sandbox={"mode": "inprocess"})
        manifest = load_package_manifest(tmp_path / "third_party_x")
        host = get_runtime_host()
        manager = get_plugin_manager()
        assert manager is host.manager
        denial = manager.permission_policy.execution_denial(manifest)
        assert denial and "默认禁止在宿主进程内执行" in denial

    def test_direct_host_construction_does_not_register_process_default(self, tmp_path):
        direct = RuntimePluginHost(tmp_path)
        assert get_plugin_manager() is not direct.manager
        assert get_plugin_manager().permission_policy is not direct.manager.permission_policy

    def test_maybe_start_runtime_watch_enabled_by_default(self, tmp_path, monkeypatch):
        monkeypatch.delenv("XADMIN_PLUGIN_RUNTIME_WATCH", raising=False)
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)
        host = None
        try:
            host = maybe_start_runtime_watch(["manage.py", "runserver"])
            assert host is not None
            assert host.is_watching() is True
        finally:
            reset_runtime_host()
        if host is not None:
            assert host.is_watching() is False

    def test_maybe_start_runtime_watch_explicit_disable(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "0")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)
        assert maybe_start_runtime_watch(["manage.py", "runserver"]) is None
        assert plugin_runtime_startup._HOST is None

    def test_maybe_start_runtime_watch_skips_when_devtools_module_disabled(self, tmp_path, monkeypatch):
        """devtools 模块被裁剪时不得启动插件宿主 / 文件 watcher。"""

        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "1")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)
        monkeypatch.setattr(plugin_runtime_startup, "runtime_module_enabled", lambda: False)
        assert maybe_start_runtime_watch(["manage.py", "runserver"]) is None
        assert plugin_runtime_startup._HOST is None

    def test_maybe_start_runtime_watch_starts_sync_and_watcher(self, tmp_path, monkeypatch):
        write_plugin(tmp_path, "acme_p", source=plugin_source("v1"))
        write_state(tmp_path, ["acme_p"])
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "1")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)
        host = None
        try:
            host = maybe_start_runtime_watch(["manage.py", "runserver"])
            assert host is not None
            assert host.is_watching() is True
            assert host.manager.get("acme_p").state is PluginState.ENABLED
        finally:
            reset_runtime_host()
        if host is not None:
            assert host.is_watching() is False

    @pytest.mark.parametrize(
        "argv",
        [
            ["manage.py", "migrate"],
            ["manage.py", "load_init_json"],
            ["manage.py", "xadmin", "package", "list"],
            ["xadmin", "runtime", "list"],
            ["pytest", "tests"],
        ],
    )
    def test_maybe_start_runtime_watch_skips_management_commands(self, tmp_path, monkeypatch, argv):
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "true")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)
        assert maybe_start_runtime_watch(argv) is None
        assert plugin_runtime_startup._HOST is None

    def test_maybe_start_runtime_watch_skips_under_pytest(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "1")
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        assert maybe_start_runtime_watch(["manage.py", "runserver"]) is None
        assert plugin_runtime_startup._HOST is None


def test_duplicate_django_app_label_manifest_problem_208_blocks_sync(tmp_path):
    write_plugin(tmp_path, "acme_one", source=plugin_source("v1"), apps=("shared_app",))
    write_plugin(tmp_path, "acme_two", source=plugin_source("v1"), apps=("shared_app",))
    host = RuntimePluginHost(tmp_path)
    summary = host.sync()

    assert summary["ok"] is False
    assert any(item["code"] == "XADM-PKG-208" for item in summary["problems"])
