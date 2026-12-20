# -*- coding: utf-8 -*-
"""插件控制面单测：授权 / 安装记录 / 生命周期事件 / 激活单写 / 动态信任 / CLI."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.management import call_command

from common.core.package import load_package_manifest
from common.core.package.trust import TrustLevel
from common.core.plugin.lifecycle import PluginState
from common.core.plugin.permissions import PermissionPolicy
from devtools.models import (
    PackageInstallation,
    PackageLifecycleEvent,
    PackagePermissionGrant,
    RuntimePluginControl,
    RuntimePluginState,
)
from devtools.services import plugin_control_plane as control
from devtools.services import plugin_control_plane as control_module
from devtools.services.plugin_control_plane import (
    claim_activation_state as claim_state_under_test,
)
from devtools.services.plugin_control_plane import (
    commit_activation as commit_activation_under_test,
)
from devtools.services.plugin_control_plane import (
    rollback_activation_claim as rollback_claim_under_test,
)
from devtools.services.plugin_runtime_control import (
    build_runtime_permission_policy,
    claim_activation,
    get_installation,
    grant_permissions,
    host_trust_resolver,
    list_grants,
    package_granted_permissions,
    record_installation,
    record_lifecycle_event,
    reset_activation,
    revoke_permissions,
    runtime_strict_security_enabled,
    update_installation,
    upsert_installation,
)
from devtools.services.plugin_runtime_host import RuntimePluginHost
from tests.unit.devtools._plugin_runtime_helpers import (
    build_plugin_archive,
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    write_plugin,
)

POLICY_ENV = "XADMIN_PACKAGE_SIGNATURE_POLICY"
STRICT_ENV = "XADMIN_PLUGIN_STRICT_SECURITY"


def _run(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _write_keypair(root: Path, prefix: str = "key") -> tuple[Path, bytes]:
    private = Ed25519PrivateKey.generate()
    private_path = root / f"{prefix}.priv"
    private_path.write_bytes(
        private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_path, public_pem


def _archive(tmp_path: Path, package_id: str, *, signed_with: Path | None = None) -> Path:
    staging = tmp_path / f"staging-{package_id}"
    plugin_dir = write_plugin(staging, package_id, version="1.0.0", source="VALUE = 'v1'\n")
    archive = tmp_path / "archives" / f"{package_id}.xadminpkg"
    return build_plugin_archive(plugin_dir, archive, sign_key=signed_with)


def _activation_source(counter: Path, *, raise_error: bool = False) -> str:
    body = (
        "raise RuntimeError('activate boom')"
        if raise_error
        else f"Path({str(counter)!r}).open('a', encoding='utf-8').write('1')"
    )
    return (
        f"from pathlib import Path\n\ndef on_activate(ctx):\n    {body}\n\ndef on_deactivate(ctx):\n    return None\n"
    )


class TestControlPlaneServices:
    @pytest.mark.django_db
    def test_installation_upsert_update_and_get(self):
        assert get_installation("acme") is None
        record_installation("acme", version="1.0.0", trust_level="unverified", path="/tmp/acme")
        row = get_installation("acme")
        assert row is not None
        assert row["version"] == "1.0.0"
        assert row["enabled"] is False
        assert row["trust_level"] == "unverified"

        assert upsert_installation("acme", version="1.0.0", enabled=True) is not None
        assert get_installation("acme")["enabled"] is True
        assert update_installation("acme", last_error="boom") is True
        assert get_installation("acme")["last_error"] == "boom"
        assert get_installation("acme")["enabled"] is True
        assert update_installation("ghost", last_error="nope") is False
        assert get_installation("ghost") is None
        # 运行中的已启用记录：失败信息不覆盖 last_error（失败通过返回值与审计传递）
        before_error = get_installation("acme")["last_error"]
        assert control.record_archive_install_failure("acme", "install failed") is False
        assert get_installation("acme")["last_error"] == before_error
        assert upsert_installation("acme", enabled=False) is not None
        assert control.record_archive_install_failure("acme", "install failed") is True
        assert get_installation("acme")["last_error"] == "install failed"

    @pytest.mark.django_db
    def test_grant_revoke_list_and_resolver(self):
        assert package_granted_permissions("acme") is None
        upsert_installation("acme", version="1.0.0")
        assert package_granted_permissions("acme") == frozenset()

        grants = grant_permissions(
            "acme",
            ["data.read", "network.outbound"],
            actor="admin",
            reason="review",
        )
        assert [item["permission"] for item in grants] == ["data.read", "network.outbound"]
        assert grants[0]["granted_by"] == "admin"
        assert grants[0]["reason"] == "review"
        assert package_granted_permissions("acme") == frozenset({"data.read", "network.outbound"})
        assert PackagePermissionGrant.objects.filter(package_id="acme").count() == 2
        event = PackageLifecycleEvent.objects.filter(package_id="acme", action="grant").first()
        assert event is not None and event.payload["permissions"] == ["data.read", "network.outbound"]

        remaining = revoke_permissions("acme", ["data.read"])
        assert [item["permission"] for item in remaining] == ["network.outbound"]
        assert list_grants("acme") == remaining
        assert PackageLifecycleEvent.objects.filter(package_id="acme", action="revoke").exists()

        with pytest.raises(ValueError):
            grant_permissions("acme", ["*"])
        with pytest.raises(ValueError):
            grant_permissions("acme", ["Bad.Perm"])
        assert grant_permissions("acme", ["events.*"])  # 命名空间通配允许

    @pytest.mark.django_db
    def test_record_lifecycle_event_writes_structured_row(self):
        assert record_lifecycle_event("acme", "install", from_state="", to_state="installed", payload={"v": 1})
        event = PackageLifecycleEvent.objects.filter(package_id="acme", action="install").first()
        assert event is not None
        assert event.to_state == "installed"
        assert event.payload == {"v": 1}

    @pytest.mark.django_db
    def test_permission_policy_enforces_grant_ledger(self):
        manifest = SimpleNamespace(id="acme", permissions=("data.read", "settings.write"))
        policy = PermissionPolicy(grant_resolver=package_granted_permissions)
        assert policy.effective_permissions(manifest) == frozenset({"data.read", "settings.write"})

        upsert_installation("acme", version="1.0.0")
        assert policy.effective_permissions(manifest) == frozenset()
        grant_permissions("acme", ["data.read"])
        effective = policy.effective_permissions(manifest)
        assert "data.read" in effective
        assert "settings.write" not in effective

        # 未托管包保持 legacy 语义（声明即生效）
        other = SimpleNamespace(id="legacy_pkg", permissions=("data.read",))
        assert policy.effective_permissions(other) == frozenset({"data.read"})

    @pytest.mark.django_db
    def test_claim_activation_single_writer_and_reset(self):
        assert claim_activation("acme", 1) is True
        assert claim_activation("acme", 1) is False
        assert claim_activation("acme", 2) is True
        assert reset_activation("acme") is True
        row = RuntimePluginState.objects.get(package_id="acme")
        assert row.activated_generation == -1
        assert row.activation_claim_generation == -1
        assert row.activation_claim_owner == ""
        assert row.activation_claim_at is None
        assert claim_activation("acme", 2) is True
        row.refresh_from_db()
        assert row.activated_generation == 2
        assert row.activation_claim_generation == -1
        assert row.activation_claim_at is None

    @pytest.mark.django_db
    def test_claim_activation_state_and_conditional_rollback(self):
        assert claim_state_under_test("acme", 1, owner="a") == (True, -1)
        assert claim_state_under_test("acme", 1, owner="b") == (False, -1)
        assert claim_state_under_test("acme", 2, owner="b") == (True, -1)
        row = RuntimePluginState.objects.get(package_id="acme")
        assert row.activated_generation == -1
        assert row.activation_claim_generation == 2
        assert row.activation_claim_owner == "b"
        assert row.activation_claim_at is not None
        assert rollback_claim_under_test("acme", 1, -1, owner="a") is False
        assert commit_activation_under_test("acme", 1, owner="a") is False
        assert rollback_claim_under_test("acme", 2, -1, owner="a") is False
        assert commit_activation_under_test("acme", 2, owner="a") is False
        assert rollback_claim_under_test("acme", 2, -1, owner="b") is True
        row.refresh_from_db()
        assert row.activated_generation == -1
        assert row.activation_claim_generation == -1
        assert row.activation_claim_owner == ""
        assert row.activation_claim_at is None
        assert claim_state_under_test("acme", 2, owner="b") == (True, -1)
        assert commit_activation_under_test("acme", 2, owner="b") is True
        row.refresh_from_db()
        assert row.activated_generation == 2
        assert row.activation_claim_generation == -1
        assert row.activation_claim_owner == ""
        assert row.activation_claim_at is None
        assert claim_state_under_test("acme", 2, owner="b") == (False, 2)
        assert claim_state_under_test("acme", 3, owner="b") == (True, 2)

    @pytest.mark.django_db
    def test_activation_claim_lease_blocks_and_expired_claim_can_be_taken_over(self):
        from datetime import timedelta

        from django.utils import timezone

        assert claim_state_under_test("acme", 1, owner="a", ttl_seconds=60) == (True, -1)
        assert claim_state_under_test("acme", 1, owner="b", ttl_seconds=60) == (False, -1)
        RuntimePluginState.objects.filter(package_id="acme").update(
            activation_claim_at=timezone.now() - timedelta(seconds=120)
        )
        assert claim_state_under_test("acme", 1, owner="b", ttl_seconds=60) == (True, -1)
        row = RuntimePluginState.objects.get(package_id="acme")
        assert row.activation_claim_owner == "b"
        assert commit_activation_under_test("acme", 1, owner="a") is False
        assert rollback_claim_under_test("acme", 1, previous=-1, owner="a") is False
        assert commit_activation_under_test("acme", 1, owner="b") is True
        row.refresh_from_db()
        assert row.activated_generation == 1
        assert row.activation_claim_generation == -1
        assert row.activation_claim_owner == ""
        assert row.activation_claim_at is None

    @pytest.mark.django_db
    def test_activation_claim_zero_ttl_allows_immediate_takeover(self):
        assert claim_state_under_test("acme", 1, owner="a", ttl_seconds=0) == (True, -1)
        assert claim_state_under_test("acme", 1, owner="b", ttl_seconds=0) == (True, -1)
        assert commit_activation_under_test("acme", 1, owner="a") is False
        assert commit_activation_under_test("acme", 1, owner="b") is True

    def test_activation_claim_window_ttl_env_override_and_invalid_fallback(self, monkeypatch):
        from devtools.services.plugin_runtime_activation import activation_claim_window

        monkeypatch.setenv("XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS", "5.5")
        now, ttl = activation_claim_window()
        assert ttl == 5.5
        assert now.tzinfo is not None and now.utcoffset().total_seconds() == 0
        monkeypatch.setenv("XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS", "not-a-number")
        assert activation_claim_window()[1] == 120.0
        assert activation_claim_window(ttl_seconds=0)[1] == 0.0
        assert activation_claim_window(ttl_seconds=-1)[1] == 120.0

    @pytest.mark.django_db
    def test_package_granted_permissions_read_error_warns_and_returns_none(self, monkeypatch, caplog):
        upsert_installation("acme", version="1.0.0")

        class _BrokenManager:
            def filter(self, *args, **kwargs):
                raise RuntimeError("grant ledger unavailable")

        monkeypatch.setattr(PackagePermissionGrant, "objects", _BrokenManager())
        with caplog.at_level("WARNING"):
            assert package_granted_permissions("acme") is None
        assert "grant ledger unavailable" in caplog.text
        assert "acme" in caplog.text

    @pytest.mark.django_db
    def test_build_runtime_permission_policy_uses_host_resolver(self, monkeypatch):
        monkeypatch.delenv(STRICT_ENV, raising=False)
        policy = build_runtime_permission_policy()
        from devtools.services.plugin_trust_policy import DynamicTrustResolver

        assert isinstance(policy.trust_resolver, DynamicTrustResolver)
        assert policy.effective_permissions(SimpleNamespace(id="official_x", permissions=("data.read",))) is not None

    def test_strict_security_env_and_pytest_default(self, monkeypatch):
        monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/unit/devtools/test (call)")
        monkeypatch.delenv(STRICT_ENV, raising=False)
        assert runtime_strict_security_enabled() is False
        monkeypatch.setenv(STRICT_ENV, "1")
        assert runtime_strict_security_enabled() is True
        monkeypatch.setenv(STRICT_ENV, "false")
        assert runtime_strict_security_enabled() is False
        monkeypatch.delenv(STRICT_ENV, raising=False)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr("devtools.services.plugin_trust_policy._settings_debug_enabled", lambda: False)
        assert runtime_strict_security_enabled() is True
        monkeypatch.setattr("devtools.services.plugin_trust_policy._settings_debug_enabled", lambda: True)
        assert runtime_strict_security_enabled() is False


class TestInstallRecordsAndTrust:
    @pytest.mark.django_db
    def test_signed_archive_records_verified_trust_and_dynamic_resolver(self, tmp_path, monkeypatch):
        monkeypatch.delenv(POLICY_ENV, raising=False)
        private, public_pem = _write_keypair(tmp_path, prefix="release")
        keys_dir = tmp_path / "keys"
        keys_dir.mkdir()
        (keys_dir / "release.pub").write_bytes(public_pem)
        archive = _archive(tmp_path, "acme_signed", signed_with=private)
        runtime_root = tmp_path / "runtime"
        host = RuntimePluginHost(runtime_root)

        result = host.install_archive(archive, trusted_keys=keys_dir)
        assert result["ok"] is True, result
        row = get_installation("acme_signed")
        assert row is not None
        assert row["trust_level"] == "verified"
        assert row["signature_algorithm"] == "ed25519"
        assert row["signer_key_id"] == "release"
        assert len(row["artifact_sha256"]) == 64
        assert row["source"] == "runtime_archive"

        manifest = load_package_manifest(runtime_root / "acme_signed")
        assert host_trust_resolver().resolve(manifest) is TrustLevel.VERIFIED
        assert host.manager.permission_policy.trust_resolver.resolve(manifest) is TrustLevel.VERIFIED
        strict_policy = PermissionPolicy(
            trust_resolver=host_trust_resolver(),
            grant_resolver=package_granted_permissions,
            enforce_trust=True,
            enforce_grants=True,
        )
        # 签名可信 ≠ 执行信任：verified 默认仍不得 inprocess（需管理员逐包 opt-in）
        denial = strict_policy.execution_denial(manifest)
        assert denial is not None
        assert "inprocess" in denial

    @pytest.mark.django_db
    def test_unsigned_archive_records_unverified_and_strict_denies_inprocess(self, tmp_path, monkeypatch):
        monkeypatch.delenv(POLICY_ENV, raising=False)
        archive = _archive(tmp_path, "acme_unsigned")
        runtime_root = tmp_path / "runtime"
        host = RuntimePluginHost(runtime_root)

        result = host.install_archive(archive, policy="allow-unsigned")
        assert result["ok"] is True, result
        row = get_installation("acme_unsigned")
        assert row is not None
        assert row["trust_level"] == "unverified"
        assert row["signature_algorithm"] == ""
        assert row["signer_key_id"] is None
        manifest = load_package_manifest(runtime_root / "acme_unsigned")
        assert host_trust_resolver().resolve(manifest) is TrustLevel.UNVERIFIED
        strict_policy = PermissionPolicy(
            trust_resolver=host_trust_resolver(),
            grant_resolver=package_granted_permissions,
            enforce_trust=True,
            enforce_grants=True,
        )
        assert strict_policy.execution_denial(manifest) is not None

    @pytest.mark.django_db
    def test_install_failure_updates_existing_last_error(self, tmp_path, monkeypatch):
        monkeypatch.delenv(POLICY_ENV, raising=False)
        private_a, public_a = _write_keypair(tmp_path, "a")
        _private_b, public_b = _write_keypair(tmp_path, "b")
        keys_a = tmp_path / "keys_a"
        keys_a.mkdir()
        (keys_a / "a.pub").write_bytes(public_a)
        keys_b = tmp_path / "keys_b"
        keys_b.mkdir()
        (keys_b / "b.pub").write_bytes(public_b)
        archive = _archive(tmp_path, "acme_signed", signed_with=private_a)
        host = RuntimePluginHost(tmp_path / "runtime")
        assert host.install_archive(archive, trusted_keys=keys_a, policy="signed-only")["ok"] is True

        rejected = host.install_archive(archive, trusted_keys=keys_b, policy="signed-only")
        assert rejected["ok"] is False
        row = get_installation("acme_signed")
        assert row is not None and row["last_error"]


class TestHostActivationAndEvents:
    @pytest.mark.django_db
    def test_db_activation_single_writer_and_disable_reset(self, tmp_path):
        counter = tmp_path / "activate.count"
        write_plugin(tmp_path / "runtime", "acme_act", source=_activation_source(counter))
        root = tmp_path / "runtime"
        first = RuntimePluginHost(root, state_backend="db")
        second = RuntimePluginHost(root, state_backend="db")

        from devtools.services.plugin_runtime_control import db_write_state

        db_write_state(["acme_act"])
        first.sync()
        assert counter.read_text(encoding="utf-8") == "1"
        second.sync()
        assert counter.read_text(encoding="utf-8") == "1"
        assert PackageLifecycleEvent.objects.filter(package_id="acme_act", action="activate").exists()

        state = RuntimePluginState.objects.get(package_id="acme_act")
        assert state.activated_generation == 1
        disabled = first.disable("acme_act")
        assert disabled["ok"] is True
        state.refresh_from_db()
        assert state.activated_generation == -1
        assert first.manager.get("acme_act").state is not PluginState.ENABLED

        enabled = first.enable("acme_act")
        assert enabled["ok"] is True
        assert counter.read_text(encoding="utf-8") == "11"

    @pytest.mark.django_db
    def test_on_activate_failure_keeps_plugin_enabled(self, tmp_path):
        counter = tmp_path / "unused.count"
        write_plugin(tmp_path / "runtime", "acme_bad_act", source=_activation_source(counter, raise_error=True))
        host = RuntimePluginHost(tmp_path / "runtime", state_backend="db")

        result = host.enable("acme_bad_act")
        assert result["ok"] is True
        assert host.manager.get("acme_bad_act").state is PluginState.ENABLED
        state = RuntimePluginState.objects.get(package_id="acme_bad_act")
        assert state.activated_generation == -1
        assert state.activation_claim_generation == -1
        assert state.activation_claim_owner == ""
        assert state.activation_claim_at is None
        event = PackageLifecycleEvent.objects.filter(package_id="acme_bad_act", action="activate").first()
        assert event is not None and event.payload["ok"] is False

    @pytest.mark.django_db
    def test_enable_disable_emit_lifecycle_events(self, tmp_path):
        write_plugin(tmp_path, "acme_p", source="VALUE = 'v1'\ndef on_activate(ctx):\n    pass\n")
        host = RuntimePluginHost(tmp_path, state_backend="db")
        enabled = host.enable("acme_p")
        assert enabled["ok"] is True
        assert PackageLifecycleEvent.objects.filter(package_id="acme_p", action="enable").exists()
        disabled = host.disable("acme_p")
        assert disabled["ok"] is True
        assert PackageLifecycleEvent.objects.filter(package_id="acme_p", action="disable").exists()


class TestCliGrantsAndStrictValidate:
    @pytest.mark.django_db
    def test_cli_grant_grants_revoke_json(self):
        upsert_installation("acme", version="1.0.0")
        code, stdout, stderr = _run(
            "package",
            "grant",
            "acme",
            "data.read",
            "--actor",
            "admin",
            "--reason",
            "review",
            "--json",
        )
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["granted_permissions"] == ["data.read"]

        code, stdout, _ = _run("package", "grants", "acme", "--json")
        assert code == 0 and json.loads(stdout)["granted_permissions"] == ["data.read"]

        code, stdout, _ = _run("package", "revoke", "acme", "data.read", "--json")
        assert code == 0 and json.loads(stdout)["granted"] == []

        code, stdout, _ = _run("package", "grant", "missing_pkg", "data.read", "--json")
        assert code == 1
        assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-301"

        code, stdout, _ = _run("package", "grant", "acme", "*", "--json")
        assert code == 1
        assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-103"
        assert PackageLifecycleEvent.objects.filter(package_id="acme", action="grant").exists()
        assert not PackageInstallation.objects.filter(package_id="missing_pkg").exists()

    def test_cli_validate_strict_flag_is_forwarded(self, tmp_path):
        plugin_dir = write_plugin(tmp_path, "acme_strict", source="VALUE = 'v1'\n")
        code, stdout, stderr = _run("package", "validate", str(plugin_dir), "--strict", "--json")
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["deep"] is True


_ROUTE_SOURCE = (
    "def register(ctx):\n"
    "    ctx.register_route(\n"
    "        r'^/api/xadmin-ext/acme_perm/ping$',\n"
    "        lambda request: 'pong',\n"
    "        methods=('GET',),\n"
    "        name='ping',\n"
    "    )\n"
)


class TestPermissionGenerationConvergence:
    @pytest.mark.django_db
    def test_grant_and_revoke_bump_permission_generation_without_activation_bump(self):
        upsert_installation("acme_gen", version="1.0.0")
        RuntimePluginState.objects.create(package_id="acme_gen", enabled=True, generation=0)
        control_before = RuntimePluginControl.objects.filter(pk=1).first()
        before = control_before.permission_generation if control_before else 0
        activation_before = control_before.generation if control_before else 0

        grant_permissions("acme_gen", ["data.read"], actor="admin", reason="review")
        control = RuntimePluginControl.objects.get(pk=1)
        after_grant = control.permission_generation
        assert after_grant == before + 1
        assert control.generation == activation_before
        install = PackageInstallation.objects.get(package_id="acme_gen")
        state = RuntimePluginState.objects.get(package_id="acme_gen")
        assert install.permission_generation == after_grant
        assert state.permission_generation == after_grant
        assert install.generation == 0 and state.generation == 0
        event = PackageLifecycleEvent.objects.filter(package_id="acme_gen", action="grant").first()
        assert event is not None and event.payload["permission_generation"] == after_grant

        revoke_permissions("acme_gen", ["data.read"])
        control.refresh_from_db()
        after_revoke = control.permission_generation
        assert after_revoke == after_grant + 1
        assert control.generation == activation_before
        install.refresh_from_db()
        state.refresh_from_db()
        assert install.permission_generation == after_revoke
        assert state.permission_generation == after_revoke
        revoke_event = PackageLifecycleEvent.objects.filter(package_id="acme_gen", action="revoke").first()
        assert revoke_event is not None and revoke_event.payload["permission_generation"] == after_revoke

    @pytest.mark.django_db
    def test_revoke_permission_reloads_enabled_plugin_and_removes_route(self, tmp_path, monkeypatch):
        from common.core.plugin.routes import get_runtime_route_registry, reset_runtime_routes

        monkeypatch.setenv(STRICT_ENV, "1")
        reset_runtime_routes()
        try:
            write_plugin(tmp_path, "acme_perm", source=_ROUTE_SOURCE, permissions=("route.register",))
            host = RuntimePluginHost(tmp_path, state_backend="db")
            upsert_installation("acme_perm", version="1.0.0", trust_level="verified")
            from devtools.services.plugin_inprocess_opt_in import grant_inprocess_opt_in

            assert grant_inprocess_opt_in("acme_perm", actor="admin", reason="test") is True
            grant_permissions("acme_perm", ["route.register"])
            enabled = host.enable("acme_perm")
            assert enabled["ok"] is True, enabled
            registry = get_runtime_route_registry()
            assert registry.match("/api/xadmin-ext/acme_perm/ping", "GET") is not None

            revoke_permissions("acme_perm", ["route.register"])
            summary = host.sync()

            assert summary["ok"] is False, summary
            assert registry.match("/api/xadmin-ext/acme_perm/ping", "GET") is None
            assert host.manager.get("acme_perm").state is not PluginState.ENABLED

            grant_permissions("acme_perm", ["route.register"])
            recovered = host.sync()

            assert recovered["ok"] is True, recovered
            assert registry.match("/api/xadmin-ext/acme_perm/ping", "GET") is not None
            assert host.manager.get("acme_perm").state is PluginState.ENABLED
        finally:
            reset_runtime_routes()

    @pytest.mark.django_db
    def test_generation_change_reload_does_not_repeat_on_activate(self, tmp_path):
        counter = tmp_path / "activate.count"
        source = (
            "from pathlib import Path\n"
            "def register(ctx):\n"
            "    ctx.provide_service(f'{ctx.package_id}.greeter', lambda: 'v1', replace=True)\n"
            "def on_activate(ctx):\n"
            f"    Path({str(counter)!r}).open('a', encoding='utf-8').write('1')\n"
        )
        write_plugin(
            tmp_path,
            "acme_act_perm",
            source=source,
            permissions=("service.register", "data.read"),
        )
        host = RuntimePluginHost(tmp_path, state_backend="db")
        upsert_installation("acme_act_perm", version="1.0.0")
        grant_permissions("acme_act_perm", ["service.register"])
        assert host.enable("acme_act_perm")["ok"] is True
        assert counter.read_text(encoding="utf-8") == "1"
        before_restart = host.manager.get("acme_act_perm").restart_count

        grant_permissions("acme_act_perm", ["data.read"])
        summary = host.sync()

        assert summary["ok"] is True, summary
        assert "acme_act_perm" in summary["reloaded"]
        status = host.manager.get("acme_act_perm")
        assert status is not None and status.state is PluginState.ENABLED
        assert status.restart_count == before_restart + 1
        assert counter.read_text(encoding="utf-8") == "1"


class TestPermissionGrantAtomicity:
    @pytest.mark.django_db
    def test_grant_event_failure_rolls_back_permission_and_generation(self, monkeypatch):
        upsert_installation("acme_atomic", version="1.0.0")
        initial = RuntimePluginControl.objects.filter(pk=1).first()
        before = initial.permission_generation if initial else 0

        def _event_fails(*args, **kwargs):
            raise RuntimeError("lifecycle event write failed")

        monkeypatch.setattr(PackageLifecycleEvent, "save", _event_fails)
        with pytest.raises(RuntimeError, match="lifecycle event write failed"):
            grant_permissions("acme_atomic", ["data.read"])

        assert not PackagePermissionGrant.objects.filter(package_id="acme_atomic").exists()
        assert not PackageLifecycleEvent.objects.filter(package_id="acme_atomic").exists()
        control = RuntimePluginControl.objects.filter(pk=1).first()
        assert control is None or control.permission_generation == before
        install = PackageInstallation.objects.get(package_id="acme_atomic")
        assert install.permission_generation == 0

    @pytest.mark.django_db
    def test_revoke_generation_failure_keeps_grant_and_previous_event(self, monkeypatch):
        upsert_installation("acme_atomic", version="1.0.0")
        grant_permissions("acme_atomic", ["data.read"])
        control = RuntimePluginControl.objects.get(pk=1)
        before_generation = control.permission_generation
        before_events = PackageLifecycleEvent.objects.filter(package_id="acme_atomic").count()

        def _bump_fails(package_id):
            raise RuntimeError("permission generation bump failed")

        monkeypatch.setattr(control_module, "_bump_generation_after_permission_change", _bump_fails)
        with pytest.raises(RuntimeError, match="permission generation bump failed"):
            revoke_permissions("acme_atomic", ["data.read"])

        assert PackagePermissionGrant.objects.filter(package_id="acme_atomic", permission="data.read").exists()
        control.refresh_from_db()
        assert control.permission_generation == before_generation
        assert PackageLifecycleEvent.objects.filter(package_id="acme_atomic").count() == before_events
        assert not PackageLifecycleEvent.objects.filter(package_id="acme_atomic", action="revoke").exists()


@pytest.mark.django_db
class TestInstallRecordsSignerAndSyncScope:
    def test_install_records_distinct_signer_key_ids(self, tmp_path, monkeypatch):
        monkeypatch.delenv(POLICY_ENV, raising=False)
        key_a, public_a = _write_keypair(tmp_path, "a")
        key_b, public_b = _write_keypair(tmp_path, "b")
        keys = tmp_path / "keys"
        keys.mkdir()
        (keys / "a.pub").write_bytes(public_a)
        (keys / "b.pub").write_bytes(public_b)
        archive_a = _archive(tmp_path / "pkg_a", "acme_a", signed_with=key_a)
        archive_b = _archive(tmp_path / "pkg_b", "acme_b", signed_with=key_b)
        host = RuntimePluginHost(tmp_path / "runtime")

        assert host.install_archive(archive_a, trusted_keys=keys, policy="signed-only")["ok"] is True
        assert host.install_archive(archive_b, trusted_keys=keys, policy="signed-only")["ok"] is True
        row_a = get_installation("acme_a")
        row_b = get_installation("acme_b")
        assert row_a is not None and row_a["signer_key_id"] == "a"
        assert row_b is not None and row_b["signer_key_id"] == "b"
        assert row_a["signer_key_id"] != row_b["signer_key_id"]

    def test_failed_install_does_not_write_last_error_to_enabled_record(self, tmp_path, monkeypatch):
        monkeypatch.delenv(POLICY_ENV, raising=False)
        key_a, public_a = _write_keypair(tmp_path, "a")
        _key_b, public_b = _write_keypair(tmp_path, "b")
        keys_a = tmp_path / "keys_a"
        keys_a.mkdir()
        (keys_a / "a.pub").write_bytes(public_a)
        keys_b = tmp_path / "keys_b"
        keys_b.mkdir()
        (keys_b / "b.pub").write_bytes(public_b)
        archive = _archive(tmp_path, "acme_active", signed_with=key_a)
        host = RuntimePluginHost(tmp_path / "runtime")
        installed = host.install_archive(archive, trusted_keys=keys_a, policy="signed-only", enable=True)
        assert installed["ok"] is True, installed
        assert get_installation("acme_active")["enabled"] is True

        rejected = host.install_archive(archive, trusted_keys=keys_b, policy="signed-only")
        assert rejected["ok"] is False
        assert rejected["error"]
        row = get_installation("acme_active")
        assert row is not None
        assert row["enabled"] is True
        assert row["last_error"] == ""

    def test_sync_installations_filters_by_root(self, tmp_path):
        from devtools.services.plugin_archive_records import sync_installations

        PackageInstallation.objects.create(package_id="pkg_a", version="1.0.0", path="/runtime-a/pkg_a", enabled=True)
        PackageInstallation.objects.create(package_id="pkg_b", version="1.0.0", path="/runtime-b/pkg_b", enabled=True)

        updated = sync_installations({"pkg_a"}, 7, {"pkg_a": "boom"}, root="/runtime-a", known_ids=set())

        assert updated == 1
        row_a = PackageInstallation.objects.get(package_id="pkg_a")
        row_b = PackageInstallation.objects.get(package_id="pkg_b")
        assert row_a.enabled is True
        assert row_a.generation == 7
        assert row_a.last_error == "boom"
        assert row_b.generation == 0
        assert row_b.last_error == ""
        assert row_b.enabled is True


@pytest.mark.django_db
def test_blocking_codes_carry_duplicate_app_and_package_cycle_not_dead_202():
    from devtools.services.plugin_runtime_host import _BLOCKING_CODES

    assert "XADM-PKG-202" not in _BLOCKING_CODES
    assert "XADM-PKG-208" in _BLOCKING_CODES
    assert "XADM-PKG-213" in _BLOCKING_CODES
    assert "XADM-PKG-207" in _BLOCKING_CODES


@pytest.mark.django_db
def test_dynamic_trust_resolver_caches_verified_ids_until_trust_change():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from devtools.services.plugin_trust_policy import DynamicTrustResolver, reset_trust_resolver_cache

    upsert_installation("acme_trust", version="1.0.0", trust_level="verified")
    reset_trust_resolver_cache()
    resolver = DynamicTrustResolver()
    with CaptureQueriesContext(connection) as first:
        assert "acme_trust" in resolver.verified_ids
        assert first.captured_queries
    with CaptureQueriesContext(connection) as second:
        assert "acme_trust" in resolver.verified_ids
        assert resolver.resolve(SimpleNamespace(id="acme_trust")) is TrustLevel.VERIFIED
    assert second.captured_queries == []

    update_installation("acme_trust", trust_level="unverified")
    assert "acme_trust" not in resolver.verified_ids
    assert resolver.resolve(SimpleNamespace(id="acme_trust")) is TrustLevel.UNVERIFIED
