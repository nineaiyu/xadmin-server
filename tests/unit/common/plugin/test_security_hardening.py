# -*- coding: utf-8 -*-
"""插件安全加固守护：权限风险 / 授权账本 / 执行模式 / 路由前缀鉴权 / 扩展执行 / worker 隔离。"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from common.core.capability import reset_capabilities
from common.core.events import reset_event_handlers
from common.core.package import PackageManifest, SandboxDeclaration, TrustResolver
from common.core.plugin import lifecycle_worker_env
from common.core.plugin import permissions as perms
from common.core.plugin.container import reset_container
from common.core.plugin.context import create_plugin_context
from common.core.plugin.extension_points import ExtensionPointRegistry, reset_extension_points
from common.core.plugin.hub import ExtensionHub, disabled_extension_points, get_extension_hub
from common.core.plugin.lifecycle import PluginLoadError, PluginRuntimeManager, PluginState, reset_plugin_manager
from common.core.plugin.lifecycle_loader import unload_plugin_module
from common.core.plugin.lifecycle_subprocess import (
    SUBPROCESS_CALLBACKS,
    defined_subprocess_callbacks,
    stop_record_worker,
)
from common.core.plugin.lifecycle_worker import (
    WORKER_ISOLATION_ENV,
    WORKER_SCRIPT,
    WORKER_WRAPPER_ENV,
    PersistentPluginWorker,
    _worker_command,
    _worker_env,
)
from common.core.plugin.lifecycle_worker_server import CALLBACK_NAMES, _HostImportBlocker
from common.core.plugin.permissions import PermissionPolicy, reset_permission_audit_hooks
from common.core.plugin.routes import RuntimeRouteError, reset_runtime_routes
from common.core.plugin.sandbox import SandboxPolicy, get_sandbox_manager, reset_sandbox_manager
from common.core.plugin.standard_points import MENU_PROVIDER_POINT
from tests.unit.common.plugin._runtime_plugin_fixtures import events_for, reset_recorded, write_plugin

_MANAGERS: list[PluginRuntimeManager] = []


def _manager() -> PluginRuntimeManager:
    manager = PluginRuntimeManager()
    _MANAGERS.append(manager)
    return manager


def _drop_runtime_modules() -> None:
    for name in [item for item in list(sys.modules) if item.startswith("_xadmin_runtime_plugin_")]:
        unload_plugin_module(name)


def _stop_all_workers() -> None:
    for manager in _MANAGERS:
        for record in manager._records.values():  # noqa: SLF001 测试收尾显式停止持久 worker
            stop_record_worker(record, drop=True)
    _MANAGERS.clear()


@pytest.fixture(autouse=True)
def _clean_globals(monkeypatch):
    monkeypatch.delenv("XADMIN_DISABLED_EXTENSION_POINTS", raising=False)
    monkeypatch.delenv("XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS", raising=False)
    monkeypatch.delenv(WORKER_WRAPPER_ENV, raising=False)
    monkeypatch.delenv(WORKER_ISOLATION_ENV, raising=False)
    monkeypatch.delenv("XADMIN_PLUGIN_DATA_DIR_ROOT", raising=False)
    _drop_runtime_modules()
    reset_recorded()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()
    reset_runtime_routes()
    perms.clear_default_grant_resolver()
    yield
    _stop_all_workers()
    _drop_runtime_modules()
    reset_recorded()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()
    reset_runtime_routes()
    perms.clear_default_grant_resolver()


def _manifest(package_id="acme-sec", *, permissions=(), mode="inprocess"):
    return SimpleNamespace(
        id=package_id,
        kind="third-party",
        permissions=tuple(permissions),
        sandbox=SandboxDeclaration(mode=mode),
    )


class TestPermissionRisksAndGrants:
    def test_risk_levels_and_helper(self):
        assert perms.PERMISSION_RISKS["lifecycle.manage"] == "high"
        assert perms.PERMISSION_RISKS["event.publish"] == "medium"
        assert perms.PERMISSION_RISKS["data.read"] == "low"
        assert perms.HIGH_RISK_PERMISSIONS == frozenset(
            {
                "lifecycle.manage",
                "extension.register",
                "capability.register",
                "route.register",
                "settings.write",
                "network.outbound",
                "filesystem.write",
                "sandbox.spawn",
            }
        )
        assert perms.is_high_risk_permission("settings.write") is True
        assert perms.is_high_risk_permission("event.publish") is False
        assert perms.is_high_risk_permission("custom.unknown") is False

    def test_high_risk_permission_requires_grant(self):
        manifest = _manifest(permissions=("extension.register", "data.read"))
        ungranted = PermissionPolicy(grant_resolver=lambda package_id: frozenset({"data.read"}))
        context = ungranted.resolve(manifest)
        assert context.permissions == frozenset({"data.read"})
        assert context.has("extension.register") is False
        assert context.metadata["granted_permissions"] == ["data.read"]
        assert context.metadata["enforced_grants"] is True

        granted = PermissionPolicy(
            grant_resolver=lambda package_id: frozenset({"extension.register", "data.read"})
        ).resolve(manifest)
        assert granted.permissions == frozenset({"extension.register", "data.read"})
        assert granted.metadata["enforced_grants"] is True

    def test_enforce_grants_modes_and_builtin_wildcard(self):
        manifest = _manifest(permissions=("data.read",))
        strict = PermissionPolicy(grant_resolver=lambda package_id: None, enforce_grants=True)
        assert strict.effective_permissions(manifest) == frozenset()

        legacy = PermissionPolicy(grant_resolver=lambda package_id: None)
        assert legacy.effective_permissions(manifest) == frozenset({"data.read"})

        disabled = PermissionPolicy(
            grant_resolver=lambda package_id: frozenset(),
            enforce_grants=False,
        )
        assert disabled.effective_permissions(manifest) == frozenset({"data.read"})

        builtin_policy = PermissionPolicy(
            trust_resolver=TrustResolver(official_ids={"acme-sec"}),
            grant_resolver=lambda package_id: frozenset(),
            enforce_grants=True,
        )
        builtin_context = builtin_policy.resolve(manifest)
        assert builtin_context.trust_level == "builtin"
        assert builtin_context.permissions == frozenset({"*"})

    def test_default_grant_resolver_registry(self):
        resolver = lambda package_id: frozenset({"data.read"})  # noqa: E731
        assert perms.set_default_grant_resolver(resolver) is resolver
        assert perms.get_default_grant_resolver() is resolver
        policy = PermissionPolicy()
        context = policy.resolve(_manifest(permissions=("data.read", "data.write")))
        assert context.permissions == frozenset({"data.read"})
        assert context.metadata["granted_permissions"] == ["data.read"]

        perms.clear_default_grant_resolver()
        assert perms.get_default_grant_resolver() is None
        context = PermissionPolicy().resolve(_manifest(permissions=("data.read", "data.write")))
        assert context.permissions == frozenset({"data.read", "data.write"})

        with pytest.raises(TypeError):
            perms.set_default_grant_resolver("not-callable")  # type: ignore[arg-type]


class TestExecutionModeValidation:
    def test_execution_denial_matrix(self, caplog):
        inprocess = _manifest(permissions=("data.read",))
        subprocess = _manifest(mode="subprocess")

        # 严格 + 未实测到 OS 隔离：第三方 inprocess / subprocess 一律拒绝
        strict_default = PermissionPolicy(trust_resolver=TrustResolver(), enforce_trust=True)
        inprocess_denial = strict_default.execution_denial(inprocess)
        assert inprocess_denial and "inprocess" in inprocess_denial
        subprocess_denial = strict_default.execution_denial(subprocess)
        assert subprocess_denial and "OS 隔离" in subprocess_denial

        # 默认（非严格）与 dev_mode 不拦截
        assert PermissionPolicy(enforce_trust=False).execution_denial(inprocess) is None
        assert PermissionPolicy(enforce_trust=True, dev_mode=True).execution_denial(inprocess) is None

        # verified 只说明签名可信：有 bwrap 时放行 subprocess，inprocess 仍需管理员逐包 opt-in
        verified = PermissionPolicy(
            trust_resolver=TrustResolver(verified_ids={"acme-sec"}),
            enforce_trust=True,
            worker_isolation_resolver=lambda: "bwrap",
        )
        assert "inprocess" in verified.execution_denial(inprocess)
        assert verified.execution_denial(subprocess) is None

        with caplog.at_level("WARNING"):
            opted_in = PermissionPolicy(
                trust_resolver=TrustResolver(verified_ids={"acme-sec"}),
                enforce_trust=True,
                worker_isolation_resolver=lambda: "bwrap",
                inprocess_opt_in_resolver=lambda package_id: package_id == "acme-sec",
            )
            assert opted_in.execution_denial(inprocess) is None
        assert any("inprocess" in record.getMessage() for record in caplog.records)
        # opt-in 是逐包的：其它包仍拒绝
        assert opted_in.execution_denial(_manifest("other-pkg")) is not None

        # unverified 同样必须 subprocess + 隔离；opt-in 不是签名豁免
        unverified = PermissionPolicy(
            trust_resolver=TrustResolver(),
            enforce_trust=True,
            worker_isolation_resolver=lambda: "bwrap",
        )
        assert unverified.execution_denial(subprocess) is None
        assert "inprocess" in unverified.execution_denial(inprocess)

        # builtin（官方）inprocess / subprocess 均放行，无需 opt-in
        builtin = PermissionPolicy(
            trust_resolver=TrustResolver(official_ids={"acme-sec"}),
            enforce_trust=True,
        )
        assert builtin.execution_denial(inprocess) is None
        assert builtin.execution_denial(subprocess) is None

        def boom(*_args, **_kwargs):
            raise RuntimeError("boom")

        # 解析器异常 fail-closed
        failing_opt_in = PermissionPolicy(
            trust_resolver=TrustResolver(),
            enforce_trust=True,
            worker_isolation_resolver=lambda: "bwrap",
            inprocess_opt_in_resolver=boom,
        )
        assert failing_opt_in.execution_denial(inprocess) is not None
        failing_isolation = PermissionPolicy(
            trust_resolver=TrustResolver(),
            enforce_trust=True,
            worker_isolation_resolver=boom,
        )
        assert failing_isolation.execution_denial(subprocess) is not None

    def test_manager_load_rejects_untrusted_inprocess_and_cleanup(self, tmp_path):
        package_id = "strict_inprocess"
        root = tmp_path / "pkg"
        write_plugin(root, package_id, "VALUE = 1\n", sandbox={"mode": "inprocess"})
        manager = PluginRuntimeManager(
            permission_policy=PermissionPolicy(
                trust_resolver=TrustResolver(),
                enforce_trust=True,
                worker_isolation_resolver=lambda: "bwrap",
            )
        )
        _MANAGERS.append(manager)
        manager.register(root)
        with pytest.raises(PluginLoadError) as exc_info:
            manager.load(package_id)
        assert "subprocess" in str(exc_info.value)
        status = manager.get(package_id)
        assert status is not None
        assert status.state is PluginState.FAILED
        assert "subprocess" in status.last_error
        assert status.module_name == ""
        assert status.module_path == ""
        assert status.callbacks == ()

        subprocess_id = "strict_subprocess"
        sub_root = tmp_path / "sub"
        write_plugin(sub_root, subprocess_id, "VALUE = 1\n", sandbox={"mode": "subprocess"})
        manager.register(sub_root)
        assert manager.load(subprocess_id).state is PluginState.LOADED

        non_strict_id = "non_strict"
        non_strict_root = tmp_path / "lenient"
        write_plugin(non_strict_root, non_strict_id, "VALUE = 1\n", sandbox={"mode": "inprocess"})
        lenient = _manager()
        lenient.register(non_strict_root)
        assert lenient.load(non_strict_id).state is PluginState.LOADED

    def test_manager_load_rejects_verified_inprocess_until_admin_opt_in(self, tmp_path):
        package_id = "verified_inprocess"
        root = tmp_path / "pkg"
        write_plugin(root, package_id, "VALUE = 1\n", sandbox={"mode": "inprocess"})
        policy_kwargs = {
            "trust_resolver": TrustResolver(verified_ids={package_id}),
            "enforce_trust": True,
            "worker_isolation_resolver": lambda: "bwrap",
        }
        denied = PluginRuntimeManager(permission_policy=PermissionPolicy(**policy_kwargs))
        _MANAGERS.append(denied)
        denied.register(root)
        with pytest.raises(PluginLoadError) as exc_info:
            denied.load(package_id)
        assert "inprocess" in str(exc_info.value)
        assert denied.get(package_id).state is PluginState.FAILED

        opted_in = PluginRuntimeManager(
            permission_policy=PermissionPolicy(
                **policy_kwargs,
                inprocess_opt_in_resolver=lambda candidate: candidate == package_id,
            )
        )
        _MANAGERS.append(opted_in)
        opted_in.register(root)
        assert opted_in.load(package_id).state is PluginState.LOADED


class TestRuntimeRoutesSecurity:
    def test_context_route_requires_reserved_prefix_and_auth(self):
        context = create_plugin_context(
            PackageManifest(
                id="acme_secure",
                name="Acme Secure",
                version="1.0.0",
                kind="third-party",
                permissions=("route.register",),
                sandbox=SandboxDeclaration(),
            )
        )
        with pytest.raises(RuntimeRouteError, match="宿主保留前缀"):
            context.register_route(r"^/api/other/hello$", lambda request: HttpResponse("x"))
        record = context.register_route(
            r"^/api/xadmin-ext/acme_secure/hello$", lambda request: HttpResponse("ok"), methods=("GET",)
        )
        assert record.metadata["requires_auth"] is True

        from server.middleware import RuntimePluginRouteMiddleware

        middleware = RuntimePluginRouteMiddleware(lambda request: HttpResponse("fallback"))
        request = RequestFactory().get("/api/xadmin-ext/acme_secure/hello")
        assert middleware(request).status_code == 401
        from rest_framework.test import force_authenticate

        force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
        assert middleware(request).content == b"ok"
        context.cleanup()


def _register_point(registry: ExtensionPointRegistry, point_id: str, **kwargs):
    registry.define(point_id, version="1", **kwargs)


class TestHubHardening:
    def test_default_hub_uses_sandbox_executor_and_failure_isolated(self):
        from common.core.plugin.extension_points import get_extension_registry

        point_id = "unit.hardening.hub"
        registry = get_extension_registry()
        _register_point(registry, point_id)

        def boom():
            raise RuntimeError("raw-boom")

        hub = get_extension_hub()
        assert hub._resolve_executor(None, point_id) is not None  # noqa: SLF001 测试核验默认沙箱执行器接线
        hub.register(point_id, "boom", boom)
        report = hub.call(point_id)
        assert report.degraded is True
        assert report.failures and "raw-boom" in report.failures[0].message

        disabled_hub = ExtensionHub(registry=registry, sandbox_manager=None)
        assert disabled_hub._resolve_executor(None, point_id) is None  # noqa: SLF001 显式关闭默认执行器

    def test_default_hub_sandbox_manager_is_singleton(self):
        hub = get_extension_hub()
        assert hub._get_sandbox_manager() is get_sandbox_manager()  # noqa: SLF001 测试核验懒获取默认管理器

    def test_kill_switch_short_circuits_all_call_paths(self, monkeypatch):
        registry = ExtensionPointRegistry()
        _register_point(registry, "unit.hardening.disabled")
        hub = ExtensionHub(registry=registry, sandbox_manager=None)
        calls: list[str] = []
        provider = lambda value=None: calls.append("called") or "value"  # noqa: E731
        hub.register("unit.hardening.disabled", "c1", provider)
        assert hub.call_contribution("unit.hardening.disabled", "c1") == "value"
        calls.clear()

        monkeypatch.setenv("XADMIN_DISABLED_EXTENSION_POINTS", "unit.hardening.disabled, other.point")
        assert disabled_extension_points() == frozenset({"unit.hardening.disabled", "other.point"})
        report = hub.call("unit.hardening.disabled", "arg")
        assert report.results == () and report.failures == ()
        assert hub.call_first("unit.hardening.disabled", default="fallback") == "fallback"
        value, chain_report = hub.chain("unit.hardening.disabled", "initial")
        assert value == "initial" and chain_report.results == ()
        assert hub.call_contribution("unit.hardening.disabled", "c1") is None
        assert calls == []


class TestWorkerHardening:
    def test_worker_command_wrapper_hook(self, monkeypatch):
        monkeypatch.setenv(WORKER_ISOLATION_ENV, "off")
        assert _worker_command() == [sys.executable, str(WORKER_SCRIPT)]
        monkeypatch.setenv(WORKER_WRAPPER_ENV, "/usr/bin/env ISOLATED=1")
        assert _worker_command() == [
            "/usr/bin/env",
            "ISOLATED=1",
            sys.executable,
            str(WORKER_SCRIPT),
        ]
        monkeypatch.setenv(WORKER_WRAPPER_ENV, "/usr/bin/env 'unclosed")
        assert _worker_command() == [sys.executable, str(WORKER_SCRIPT)]
        monkeypatch.setenv(WORKER_WRAPPER_ENV, "   ")
        assert _worker_command() == [sys.executable, str(WORKER_SCRIPT)]

    def test_worker_isolation_mode_parsing(self, monkeypatch, caplog):
        mode = lifecycle_worker_env.worker_isolation_mode
        assert mode() == "auto"
        for value in ("auto", "1", "true", "yes", "on"):
            monkeypatch.setenv(WORKER_ISOLATION_ENV, value)
            assert mode() == "auto"
        monkeypatch.setenv(WORKER_ISOLATION_ENV, "bwrap")
        assert mode() == "bwrap"
        for value in ("0", "off", "false", "no"):
            monkeypatch.setenv(WORKER_ISOLATION_ENV, value)
            assert mode() == "off"
        with caplog.at_level("WARNING"):
            monkeypatch.setenv(WORKER_ISOLATION_ENV, "unknown")
            assert mode() == "off"
        assert any("unknown" in record.getMessage() for record in caplog.records)

    def test_worker_command_builtin_bwrap_isolation(self, tmp_path, monkeypatch):
        module_root = tmp_path / "pkg"
        module_root.mkdir()
        monkeypatch.setattr(lifecycle_worker_env.shutil, "which", lambda name: "/usr/bin/bwrap")
        monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: True)
        monkeypatch.setenv(WORKER_ISOLATION_ENV, "bwrap")
        command = _worker_command(module_root, "acme_iso")
        assert command[0] == "/usr/bin/bwrap"
        for flag in ("--die-with-parent", "--new-session", "--unshare-all", "--ro-bind", "--dev", "--proc", "--tmpfs"):
            assert flag in command
        data_dir = tmp_path / ".plugin-data" / "acme_iso"
        assert data_dir.is_dir()
        assert "--bind" in command
        bind_index = command.index("--bind")
        assert command[bind_index + 1] == str(data_dir)
        assert "--chdir" in command
        assert command[command.index("--chdir") + 1] == str(module_root.resolve())
        assert command[-2:] == [sys.executable, str(WORKER_SCRIPT)]
        # 显式 wrapper 优先于内置隔离
        monkeypatch.setenv(WORKER_WRAPPER_ENV, "/usr/bin/env EXPLICIT=1")
        explicit = _worker_command(module_root, "acme_iso")
        assert explicit[:2] == ["/usr/bin/env", "EXPLICIT=1"]
        assert "bwrap" not in " ".join(explicit)

    def test_bwrap_command_uses_minimal_read_only_binds(self, tmp_path, monkeypatch):
        module_root = tmp_path / "pkg"
        module_root.mkdir()
        monkeypatch.setattr(lifecycle_worker_env.shutil, "which", lambda name: "/usr/bin/bwrap")
        monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: True)
        # 未设置隔离模式时默认 auto：找到 bwrap 即启用
        command = _worker_command(module_root, "acme_min")
        assert command[0] == "/usr/bin/bwrap"
        assert "--unshare-all" in command
        assert ("--tmpfs", "/") in list(zip(command, command[1:], strict=False))
        ro_binds = [(command[i + 1], command[i + 2]) for i, token in enumerate(command) if token == "--ro-bind"]
        assert ro_binds
        assert ("/", "/") not in ro_binds
        assert all(source != "/" for source, _dest in ro_binds)
        resolved_root = str(module_root.resolve())
        assert (resolved_root, resolved_root) in ro_binds
        assert (str(WORKER_SCRIPT.parent), str(WORKER_SCRIPT.parent)) in ro_binds
        assert str(sys.executable) in command
        # 不绑定宿主项目根 / 工作区根 / 整个 /etc
        project_root = Path.cwd().resolve()
        assert str(project_root) not in command
        assert str(project_root.parent) not in command
        assert all(source != "/etc" for source, _dest in ro_binds)
        # 隔离数据目录可写绑定
        data_dir = tmp_path / ".plugin-data" / "acme_min"
        assert data_dir.is_dir()
        writable_binds = [(command[i + 1], command[i + 2]) for i, token in enumerate(command) if token == "--bind"]
        assert (str(data_dir), str(data_dir)) in writable_binds
        assert command[command.index("--chdir") + 1] == resolved_root
        # 显式 wrapper 优先于内置 bwrap（即使默认 auto 找到 bwrap）
        monkeypatch.setenv(WORKER_WRAPPER_ENV, "/usr/bin/env EXPLICIT=1")
        explicit = _worker_command(module_root, "acme_min")
        assert explicit[:2] == ["/usr/bin/env", "EXPLICIT=1"]
        assert "bwrap" not in " ".join(explicit)

    def test_bwrap_skips_paths_covered_by_bound_directory(self, tmp_path, monkeypatch):
        module_root = tmp_path / "pkg"
        module_root.mkdir()
        venv = tmp_path / "venv"
        (venv / "bin").mkdir(parents=True)
        executable = venv / "bin" / "python"
        executable.write_text("", encoding="utf-8")
        # 已绑定目录的子路径（如 venv 内的解释器）不重复绑定，避免 bwrap 挂载到符号链接目标失败
        monkeypatch.setattr(
            lifecycle_worker_env,
            "_python_runtime_paths",
            lambda: [venv, executable, Path("/usr/local")],
        )
        monkeypatch.setattr(lifecycle_worker_env.shutil, "which", lambda name: "/usr/bin/bwrap")
        monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: True)
        command = _worker_command(module_root, "acme_nested")
        ro_binds = [(command[i + 1], command[i + 2]) for i, token in enumerate(command) if token == "--ro-bind"]
        sources = [source for source, _dest in ro_binds]
        assert str(venv) in sources
        assert str(executable) not in sources
        assert "/usr/local" not in sources

    def test_worker_command_bwrap_missing_falls_back(self, tmp_path, monkeypatch):
        module_root = tmp_path / "pkg"
        module_root.mkdir()
        monkeypatch.setattr(lifecycle_worker_env.shutil, "which", lambda name: None)
        monkeypatch.setenv(WORKER_ISOLATION_ENV, "auto")
        assert _worker_command(module_root, "acme_iso") == [sys.executable, str(WORKER_SCRIPT)]
        monkeypatch.setenv(WORKER_ISOLATION_ENV, "off")
        monkeypatch.setattr(lifecycle_worker_env.shutil, "which", lambda name: "/usr/bin/bwrap")
        assert _worker_command(module_root, "acme_iso") == [sys.executable, str(WORKER_SCRIPT)]

    def test_worker_command_default_auto_missing_bwrap_warns(self, tmp_path, monkeypatch, caplog):
        module_root = tmp_path / "pkg"
        module_root.mkdir()
        monkeypatch.setattr(lifecycle_worker_env.shutil, "which", lambda name: None)
        with caplog.at_level("WARNING"):
            command = _worker_command(module_root, "acme_auto")
        assert command == [sys.executable, str(WORKER_SCRIPT)]
        assert any("bwrap" in record.getMessage() for record in caplog.records)

    def test_worker_env_isolated_data_dir_and_home(self, tmp_path, monkeypatch):
        monkeypatch.setenv("SECRET_KEY", "host-secret")
        module_root = tmp_path / "pkg"
        module_root.mkdir()
        env = _worker_env(module_root, "acme_data")
        data_dir = tmp_path / ".plugin-data" / "acme_data"
        assert data_dir.is_dir()
        assert env["XADMIN_PLUGIN_DATA_DIR"] == str(data_dir)
        assert env["HOME"] == str(data_dir)
        assert env["TMPDIR"] == str(data_dir)
        assert "SECRET_KEY" not in env

    def test_worker_data_dir_creation_failure_only_warns(self, tmp_path, monkeypatch):
        monkeypatch.setenv("SECRET_KEY", "host-secret")
        module_root = tmp_path / "pkg"
        module_root.mkdir()
        (tmp_path / ".plugin-data").write_text("block", encoding="utf-8")
        env = _worker_env(module_root, "acme_data")
        assert "XADMIN_PLUGIN_DATA_DIR" not in env
        assert "SECRET_KEY" not in env

    def test_worker_spawn_uses_wrapper_and_isolated_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv(WORKER_WRAPPER_ENV, "/usr/bin/env ISOLATED=1")
        monkeypatch.setenv("SECRET_KEY", "host-secret")
        root = tmp_path / "pkg"
        root.mkdir()
        captured: dict[str, object] = {}

        class _FakeProc:
            pid = 4243
            stdout = None
            stderr = None
            stdin = None

            def poll(self):
                return None

        def fake_popen(args, **kwargs):
            captured["args"] = list(args)
            captured["env"] = dict(kwargs.get("env") or {})
            return _FakeProc()

        def fake_exchange(request, *, timeout_ms):
            return {"ok": True, "value": {"callbacks": []}}

        monkeypatch.setattr("subprocess.Popen", fake_popen)
        worker = PersistentPluginWorker("unit_wrap", SandboxPolicy())
        monkeypatch.setattr(worker, "_start_readers", lambda proc, out_queue: None)
        monkeypatch.setattr(worker, "_exchange", fake_exchange)
        worker._spawn(root / "plugin.py", root)  # noqa: SLF001 测试核验隔离包装与数据目录注入
        assert captured["args"] == ["/usr/bin/env", "ISOLATED=1", sys.executable, str(WORKER_SCRIPT)]
        env = captured["env"]
        data_dir = tmp_path / ".plugin-data" / "unit_wrap"
        assert data_dir.is_dir()
        assert env["XADMIN_PLUGIN_DATA_DIR"] == str(data_dir)
        assert env["HOME"] == str(data_dir)
        assert env["TMPDIR"] == str(data_dir)
        assert "SECRET_KEY" not in env

    def test_worker_env_whitelist_excludes_host_secrets(self, monkeypatch):
        monkeypatch.setenv("SECRET_KEY", "host-secret")
        monkeypatch.setenv("XADMIN_SECRET_TOKEN", "token")
        monkeypatch.setenv("PYTHONPATH", "/host/pythonpath")
        monkeypatch.setenv("LANG", "zh_CN.UTF-8")
        env = _worker_env()
        assert "SECRET_KEY" not in env
        assert "XADMIN_SECRET_TOKEN" not in env
        assert "PYTHONPATH" not in env
        assert env["PYTHONIOENCODING"] == "utf-8"
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"
        assert env["PYTHONUNBUFFERED"] == "1"
        assert env["LANG"] == "zh_CN.UTF-8"

    def test_worker_load_request_passes_zero_limits_by_default(self, tmp_path, monkeypatch):
        worker = PersistentPluginWorker("unit_limits", SandboxPolicy())
        captured: dict[str, object] = {}

        class _FakeProc:
            pid = 4242
            stdout = None
            stderr = None
            stdin = None

            def poll(self):
                return None

        def fake_exchange(request, *, timeout_ms):
            captured.update(request)
            return {"ok": True, "value": {"callbacks": []}}

        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: _FakeProc())
        monkeypatch.setattr(worker, "_start_readers", lambda proc, out_queue: None)
        monkeypatch.setattr(worker, "_exchange", fake_exchange)
        worker._spawn(tmp_path / "plugin.py", tmp_path)  # noqa: SLF001 测试核验 load 请求默认资源上限
        # 0 = 不设限，不再回退 256 MB / 300 秒默认值
        assert captured["memoryMb"] == 0
        assert captured["cpuSeconds"] == 0
        assert worker.callbacks == ()

    def test_worker_load_request_keeps_explicit_limits(self, tmp_path, monkeypatch):
        worker = PersistentPluginWorker("unit_limits_explicit", SandboxPolicy(memory_mb=128, cpu_seconds=5))
        captured: dict[str, object] = {}

        class _FakeProc:
            pid = 4241
            stdout = None
            stderr = None
            stdin = None

            def poll(self):
                return None

        def fake_exchange(request, *, timeout_ms):
            captured.update(request)
            return {"ok": True, "value": {"callbacks": []}}

        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: _FakeProc())
        monkeypatch.setattr(worker, "_start_readers", lambda proc, out_queue: None)
        monkeypatch.setattr(worker, "_exchange", fake_exchange)
        worker._spawn(tmp_path / "plugin.py", tmp_path)  # noqa: SLF001 显式资源上限透传
        assert captured["memoryMb"] == 128
        assert captured["cpuSeconds"] == 5

    def test_persistent_worker_apply_limits_never_sets_rlimit_cpu(self, monkeypatch):
        from common.core.plugin import lifecycle_worker_server

        calls: list[tuple[int, tuple[int, int]]] = []

        class _FakeResource:
            RLIMIT_AS = 9
            RLIMIT_CPU = 0
            RLIM_INFINITY = -1

            @staticmethod
            def getrlimit(kind):
                return (-1, -1)

            @staticmethod
            def setrlimit(kind, values):
                calls.append((kind, values))

        monkeypatch.setattr(lifecycle_worker_server, "_resource", _FakeResource)
        lifecycle_worker_server.apply_limits(0, 300)
        assert calls == []
        lifecycle_worker_server.apply_limits(64, 300)
        assert calls == [(_FakeResource.RLIMIT_AS, (64 * 1024 * 1024, _FakeResource.RLIM_INFINITY))]

    def test_subprocess_activation_callbacks_whitelisted(self, tmp_path):
        assert {"on_activate", "on_deactivate"} <= set(SUBPROCESS_CALLBACKS)
        assert {"on_activate", "on_deactivate"} <= set(CALLBACK_NAMES)
        source = tmp_path / "plugin.py"
        source.write_text(
            "def on_activate(ctx):\n    pass\n\n\ndef on_deactivate():\n    pass\n",
            encoding="utf-8",
        )
        defined = defined_subprocess_callbacks("acme", source)
        assert "on_activate" in defined and "on_deactivate" in defined

    def test_host_import_blocker_blocks_core_by_name_and_generic_by_path(self, tmp_path, monkeypatch):
        monkeypatch.syspath_prepend(str(tmp_path))
        blocker = _HostImportBlocker(blocked_roots=[tmp_path])
        for name in ("common", "common.core.plugin", "server", "server.urls"):
            with pytest.raises(ImportError, match="xadmin_host"):
                blocker.find_spec(name)
        # 宿主目录下的通用名模块按来源路径拦截
        (tmp_path / "dataset").mkdir()
        (tmp_path / "dataset" / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
        with pytest.raises(ImportError, match="宿主目录"):
            blocker.find_spec("dataset", [str(tmp_path)])
        assert blocker.find_spec("settings") is None
        assert blocker.find_spec("plugin_helper") is None

    def test_host_import_blocker_allows_thirdparty_generic_names_outside_host_roots(self, tmp_path):
        # 不在宿主根目录 / 运行时目录的第三方同名包（dataset / ai）不按名误伤
        third = tmp_path / "site"
        third.mkdir()
        (third / "dataset.py").write_text("VALUE = 1\n", encoding="utf-8")
        (third / "ai.py").write_text("VALUE = 2\n", encoding="utf-8")
        host = tmp_path / "host"
        host.mkdir()
        (host / "dataset.py").write_text("HOST = True\n", encoding="utf-8")
        blocker = _HostImportBlocker(blocked_roots=[host])
        assert blocker.find_spec("dataset", [str(third)]) is None
        assert blocker.find_spec("ai", [str(third)]) is None
        with pytest.raises(ImportError, match="宿主目录"):
            blocker.find_spec("dataset", [str(host)])


class TestLifecycleActivationCallbacks:
    def _source(self, *, raise_in=""):
        raise_activate = "raise RuntimeError('on_activate boom')" if raise_in == "on_activate" else ""
        raise_deactivate = "raise RuntimeError('on_deactivate boom')" if raise_in == "on_deactivate" else ""
        return (
            "from tests.unit.common.plugin._runtime_plugin_fixtures import record_event\n\n"
            "def on_load(ctx):\n"
            "    record_event(ctx.package_id, 'on_load')\n\n"
            "def on_enable(ctx):\n"
            "    record_event(ctx.package_id, 'on_enable')\n\n"
            "def on_activate(ctx):\n"
            "    record_event(ctx.package_id, 'on_activate')\n"
            f"    {raise_activate}\n\n"
            "def on_deactivate(ctx):\n"
            "    record_event(ctx.package_id, 'on_deactivate')\n"
            f"    {raise_deactivate}\n"
        )

    def test_activate_deactivate_on_enabled_plugin(self, tmp_path):
        package_id = "activate_plugin"
        root = tmp_path / "pkg"
        write_plugin(root, package_id, self._source())
        manager = _manager()
        manager.register(root)
        manager.load(package_id)
        manager.enable(package_id)
        assert manager.activate(package_id) is True
        assert manager.deactivate(package_id) is True
        assert events_for(package_id)[-2:] == ["on_activate", "on_deactivate"]
        assert manager.get(package_id).state is PluginState.ENABLED

    def test_activate_requires_enabled_and_callback(self, tmp_path):
        package_id = "inactive_plugin"
        root = tmp_path / "pkg"
        write_plugin(root, package_id, self._source())
        manager = _manager()
        manager.register(root)
        manager.load(package_id)
        assert manager.activate(package_id) is False
        assert manager.deactivate(package_id) is False

        manager.enable(package_id)
        no_cb_id = "no_callback_plugin"
        no_cb_root = tmp_path / "no_cb"
        write_plugin(no_cb_root, no_cb_id, "VALUE = 1\n")
        manager.register(no_cb_root)
        manager.load(no_cb_id)
        manager.enable(no_cb_id)
        assert manager.activate(no_cb_id) is False
        assert manager.deactivate(no_cb_id) is False

    def test_activate_failure_is_isolated_and_keeps_enabled(self, tmp_path):
        package_id = "activate_failure"
        root = tmp_path / "pkg"
        write_plugin(root, package_id, self._source(raise_in="on_activate"))
        manager = _manager()
        manager.register(root)
        manager.load(package_id)
        manager.enable(package_id)
        assert manager.activate(package_id) is False
        status = manager.get(package_id)
        assert status.state is PluginState.ENABLED
        assert "on_activate" in status.last_error
        assert events_for(package_id)[-1] == "on_activate"

    def test_menu_point_consumers_still_use_global_hub(self):
        registry = get_extension_hub().registry
        assert registry.get(MENU_PROVIDER_POINT) is not None
