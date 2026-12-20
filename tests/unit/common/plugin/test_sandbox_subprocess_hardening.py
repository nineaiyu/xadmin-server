# -*- coding: utf-8 -*-
"""一次性子进程沙箱加固：最小环境白名单、宿主模块导入拦截、隔离包装与进程组回收。"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from common.core.plugin import lifecycle_worker_env, sandbox_subprocess, sandbox_worker
from common.core.plugin.lifecycle_worker_env import (
    HOST_BLOCKED_MODULES_ENV,
    HOST_BLOCKED_ROOTS_ENV,
    WORKER_ISOLATION_ENV,
    WORKER_WRAPPER_ENV,
)
from common.core.plugin.lifecycle_worker_server import _BLOCKED_HOST_MODULES
from common.core.plugin.sandbox import SandboxPolicy, SubprocessSandbox
from common.core.plugin.sandbox_subprocess import _WORKER_SCRIPT

TARGET_MODULE = "tests.unit.common.plugin._sandbox_targets"


def _target(name: str) -> str:
    return f"{TARGET_MODULE}:{name}"


def _write_plugin(root: Path, source: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    entry = root / "plugin.py"
    entry.write_text(source, encoding="utf-8")
    return entry


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """默认关闭隔离包装，避免宿主环境变量影响基础命令路径的用例。"""
    monkeypatch.delenv(WORKER_WRAPPER_ENV, raising=False)
    monkeypatch.setenv(WORKER_ISOLATION_ENV, "off")
    yield


class TestMinimalWorkerEnvironment:
    def test_worker_env_whitelist_excludes_host_secrets_and_pythonpath(self, monkeypatch):
        monkeypatch.setenv("XADMIN_SANDBOX_SECRET_TOKEN", "top-secret")
        monkeypatch.setenv("SECRET_KEY", "host-secret")
        monkeypatch.setenv("PYTHONPATH", "/host/only/pythonpath")
        monkeypatch.setenv("LANG", "zh_CN.UTF-8")

        env = sandbox_subprocess._worker_env(None)

        assert "XADMIN_SANDBOX_SECRET_TOKEN" not in env
        assert "SECRET_KEY" not in env
        assert "/host/only/pythonpath" not in env["PYTHONPATH"]
        assert env["PYTHONIOENCODING"] == "utf-8"
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"
        assert env["PYTHONUNBUFFERED"] == "1"
        assert env["LANG"] == "zh_CN.UTF-8"
        assert env["PATH"]
        path_entries = env["PYTHONPATH"].split(os.pathsep)
        assert all(entry for entry in path_entries)
        assert any(entry in sys.path for entry in path_entries)

    def test_worker_env_keeps_explicit_extra_env(self):
        env = sandbox_subprocess._worker_env({"XADMIN_SANDBOX_EXTRA": "explicit"})
        assert env["XADMIN_SANDBOX_EXTRA"] == "explicit"

    def test_subprocess_target_cannot_see_host_secret_but_sees_extra_env(self, monkeypatch):
        monkeypatch.setenv("XADMIN_SANDBOX_HOST_SECRET", "hidden-value")
        sandbox = SubprocessSandbox()

        hidden = sandbox.execute(_target("env_value"), "XADMIN_SANDBOX_HOST_SECRET", key="env")
        assert hidden.ok is True
        assert hidden.value == ""

        visible = sandbox.execute(
            _target("env_value"),
            "XADMIN_SANDBOX_EXTRA",
            key="env",
            extra_env={"XADMIN_SANDBOX_EXTRA": "visible-value"},
        )
        assert visible.ok is True
        assert visible.value == "visible-value"


class TestHostImportGuard:
    def test_source_plugin_cannot_import_host_modules_but_allows_stdlib_and_tests(self, tmp_path):
        source = (
            "import json\n"
            "\n"
            "\n"
            "def probe(payload=None):\n"
            "    results = {}\n"
            "    for name in ('common', 'common.core.plugin.sandbox', 'system', 'server'):\n"
            "        try:\n"
            "            __import__(name)\n"
            "            results[name] = 'imported'\n"
            "        except ImportError as exc:\n"
            "            results[name] = f'blocked: {exc}'\n"
            "    results['stdlib'] = json.dumps({'ok': True})\n"
            "    try:\n"
            "        from tests.unit.common.plugin._sandbox_targets import add_one\n"
            "        results['tests'] = add_one(1)['value']\n"
            "    except Exception as exc:\n"
            "        results['tests'] = f'{type(exc).__name__}: {exc}'\n"
            "    return results\n"
        )
        root = tmp_path / "probe_pkg"
        entry = _write_plugin(root, source)
        sandbox = SubprocessSandbox()

        result = sandbox.execute("probe", module_file=entry, module_root=root, key="import_guard")

        assert result.ok is True
        value = result.value
        for name in ("common", "common.core.plugin.sandbox", "system", "server"):
            assert value[name].startswith("blocked:"), (name, value[name])
        assert "禁止" in value["common"]
        assert value["stdlib"] == '{"ok": true}'
        assert value["tests"] == 2

    def test_module_target_importing_host_module_fails(self):
        result = SubprocessSandbox().execute(
            "common.core.plugin.sandbox:SubprocessSandbox",
            None,
            key="import_guard",
        )
        assert result.ok is False
        assert result.error_type == "ImportError"
        assert "禁止" in result.error

    def test_blocked_host_modules_match_persistent_worker_set(self):
        from common.core.plugin.host_import_boundary import BLOCKED_HOST_MODULES

        assert sandbox_worker._BLOCKED_HOST_MODULES == _BLOCKED_HOST_MODULES == BLOCKED_HOST_MODULES

    def test_dynamic_host_app_and_source_root_imports_blocked(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from django.apps import apps as django_apps

        billing_dir = tmp_path / "billing"
        billing_dir.mkdir()
        (billing_dir / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
        (billing_dir / "services.py").write_text("X = 2\n", encoding="utf-8")
        sneaky_root = tmp_path / "host_sneaky_root"
        sneaky_root.mkdir()
        (sneaky_root / "sneaky.py").write_text("VALUE = 3\n", encoding="utf-8")
        plugin_root = tmp_path / "plugin_pkg"
        plugin_root.mkdir()
        (plugin_root / "helper.py").write_text("VALUE = 'helper'\n", encoding="utf-8")
        source = (
            "import json\n"
            "import os\n"
            "from .helper import VALUE\n"
            "\n"
            "\n"
            "def probe(payload=None):\n"
            "    results = {'plugin_helper': VALUE, 'stdlib': json.dumps({'ok': True})}\n"
            "    for name in ('common', 'system', 'billing', 'billing.services', 'sneaky'):\n"
            "        try:\n"
            "            __import__(name)\n"
            "            results[name] = 'imported'\n"
            "        except ImportError as exc:\n"
            "            results[name] = f'blocked: {exc}'\n"
            "    try:\n"
            "        from billing.services import X\n"
            "        results['billing_services'] = X\n"
            "    except ImportError as exc:\n"
            "        results['billing_services'] = f'blocked: {exc}'\n"
            "    try:\n"
            "        from tests.unit.common.plugin._sandbox_targets import add_one\n"
            "        results['tests'] = add_one(1)['value']\n"
            "    except Exception as exc:\n"
            "        results['tests'] = f'{type(exc).__name__}: {exc}'\n"
            "    results['blocked_modules_env'] = os.environ.get('XADMIN_SANDBOX_BLOCKED_MODULES', '')\n"
            "    results['blocked_roots_env'] = os.environ.get('XADMIN_SANDBOX_BLOCKED_ROOTS', '')\n"
            "    results['extra_env'] = os.environ.get('XADMIN_SANDBOX_EXTRA', '')\n"
            "    results['host_secret'] = os.environ.get('XADMIN_SANDBOX_HOST_SECRET', '')\n"
            "    return results\n"
        )
        entry = _write_plugin(plugin_root, source)
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.syspath_prepend(str(sneaky_root))
        real_configs = list(django_apps.get_app_configs())
        fakes = [
            SimpleNamespace(name="billing", path=str(billing_dir)),
            SimpleNamespace(name="host_boundary_app", path=str(sneaky_root)),
        ]
        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [*real_configs, *fakes])
        monkeypatch.setenv("XADMIN_SANDBOX_HOST_SECRET", "hidden-value")

        result = SubprocessSandbox().execute(
            "probe",
            module_file=entry,
            module_root=plugin_root,
            key="dynamic_guard",
            extra_env={
                "XADMIN_SANDBOX_EXTRA": "visible",
                HOST_BLOCKED_MODULES_ENV: "spoof",
                HOST_BLOCKED_ROOTS_ENV: "spoof",
            },
        )

        assert result.ok is True, result.error
        value = result.value
        assert value["plugin_helper"] == "helper"
        assert value["stdlib"] == '{"ok": true}'
        assert value["tests"] == 2
        for name in ("common", "system", "billing", "billing.services"):
            assert value[name].startswith("blocked:"), (name, value[name])
        assert value["billing_services"].startswith("blocked:")
        assert "宿主模块" in value["billing"]
        assert value["sneaky"].startswith("blocked:")
        assert "宿主目录" in value["sneaky"]
        assert value["blocked_modules_env"] == ""
        assert value["blocked_roots_env"] == ""
        assert value["extra_env"] == "visible"
        assert value["host_secret"] == ""

    def test_module_target_cannot_import_dynamic_host_app_or_submodule(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from django.apps import apps as django_apps

        billing_dir = tmp_path / "billing"
        billing_dir.mkdir()
        (billing_dir / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
        (billing_dir / "services.py").write_text("X = 2\n", encoding="utf-8")
        monkeypatch.syspath_prepend(str(tmp_path))
        real_configs = list(django_apps.get_app_configs())
        fake = SimpleNamespace(name="billing", path=str(billing_dir))
        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [*real_configs, fake])
        sandbox = SubprocessSandbox()

        for target in ("billing:run", "billing.services:run"):
            result = sandbox.execute(target, key="dynamic_module_target")
            assert result.ok is False, target
            assert result.error_type == "ImportError", (target, result.error)
            assert "禁止" in result.error

    def test_worker_env_boundary_includes_static_and_dynamic_hosts(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        fake = SimpleNamespace(name="acme_billing", path=str(tmp_path / "acme_billing"))
        monkeypatch.setattr(lifecycle_worker_env, "_django_app_configs", lambda: [fake])

        env = sandbox_subprocess._worker_env({HOST_BLOCKED_MODULES_ENV: "spoof", HOST_BLOCKED_ROOTS_ENV: "spoof"})

        modules = set(env[HOST_BLOCKED_MODULES_ENV].split(os.pathsep))
        roots = env[HOST_BLOCKED_ROOTS_ENV].split(os.pathsep)
        assert {"common", "system", "acme_billing"} <= modules
        assert "spoof" not in modules
        assert str(Path(lifecycle_worker_env.__file__).resolve().parents[2]) in roots
        assert str((tmp_path / "acme_billing").resolve()) in roots
        assert "spoof" not in roots

    def test_settings_config_directory_included_for_server_but_not_tests(self, monkeypatch):
        monkeypatch.setenv("DJANGO_SETTINGS_MODULE", "server.settings")
        expected = (Path(lifecycle_worker_env.__file__).resolve().parents[5] / "server" / "settings").resolve()
        assert lifecycle_worker_env._settings_config_directory(()) == str(expected)
        monkeypatch.setenv("DJANGO_SETTINGS_MODULE", "tests.settings_real")
        assert lifecycle_worker_env._settings_config_directory(()) is None

    def test_third_party_generic_names_are_importable_but_host_core_blocked(self, tmp_path, monkeypatch):
        third = tmp_path / "site"
        third.mkdir()
        (third / "dataset.py").write_text("VALUE = 'dataset-thirdparty'\n", encoding="utf-8")
        (third / "ai.py").write_text("VALUE = 'ai-thirdparty'\n", encoding="utf-8")
        plugin_root = tmp_path / "plugin_generic"
        entry = _write_plugin(
            plugin_root,
            "def probe(payload=None):\n"
            "    import dataset\n"
            "    import ai\n"
            "    return {'dataset': dataset.VALUE, 'ai': ai.VALUE}\n",
        )
        monkeypatch.syspath_prepend(str(third))
        result = SubprocessSandbox().execute(
            "probe",
            module_file=entry,
            module_root=plugin_root,
            key="generic_guard",
        )
        assert result.ok is True, result.error
        assert result.value == {"dataset": "dataset-thirdparty", "ai": "ai-thirdparty"}

        host_core = SubprocessSandbox().execute(
            "tests.unit.common.plugin._sandbox_targets:import_host_core",
            None,
            key="host_core",
        )
        assert host_core.ok is False
        assert host_core.error_type == "ImportError"
        assert "禁止" in host_core.error


class TestIsolationWrapperReuse:
    def test_once_worker_applies_wrapper_environment_variable(self, monkeypatch):
        monkeypatch.setenv(WORKER_WRAPPER_ENV, "/usr/bin/env XADMIN_SANDBOX_WRAPPER=1")

        result = SubprocessSandbox().execute(
            _target("env_value"),
            "XADMIN_SANDBOX_WRAPPER",
            key="wrapper",
        )

        assert result.ok is True
        assert result.value == "1"

    def test_once_worker_command_reuses_minimal_bwrap_binds(self, tmp_path, monkeypatch):
        root = tmp_path / "pkg"
        root.mkdir()
        monkeypatch.delenv(WORKER_WRAPPER_ENV, raising=False)
        monkeypatch.setenv(WORKER_ISOLATION_ENV, "auto")
        monkeypatch.setattr(
            lifecycle_worker_env.shutil,
            "which",
            lambda name: "/usr/bin/bwrap" if name == "bwrap" else None,
        )
        monkeypatch.setattr(lifecycle_worker_env, "_bwrap_probe", lambda path: True)

        command = lifecycle_worker_env.worker_command(_WORKER_SCRIPT, root, "once_bwrap")

        assert command[0] == "/usr/bin/bwrap"
        assert "--unshare-all" in command
        assert command[-2:] == [sys.executable, str(_WORKER_SCRIPT)]
        assert ("--tmpfs", "/") in list(zip(command, command[1:], strict=False))
        ro_binds = [(command[i + 1], command[i + 2]) for i, token in enumerate(command) if token == "--ro-bind"]
        assert (str(_WORKER_SCRIPT.parent), str(_WORKER_SCRIPT.parent)) in ro_binds
        resolved_root = str(root.resolve())
        assert (resolved_root, resolved_root) in ro_binds
        assert str(Path.cwd().resolve()) not in command
        data_dir = tmp_path / ".plugin-data" / "once_bwrap"
        assert data_dir.is_dir()
        writable_binds = [(command[i + 1], command[i + 2]) for i, token in enumerate(command) if token == "--bind"]
        assert (str(data_dir), str(data_dir)) in writable_binds
        assert ("--chdir", resolved_root) in list(zip(command, command[1:], strict=False))


class TestProcessGroupReaping:
    def test_basic_success_failure_and_timeout_regression(self):
        sandbox = SubprocessSandbox()

        success = sandbox.execute(_target("add_one"), 41, key="basic")
        assert success.ok is True
        assert success.value == {"value": 42}

        failed = sandbox.execute(_target("always_fail"), "x", key="basic")
        assert failed.ok is False
        assert failed.error_type == "ValueError"
        assert "boom: x" in failed.error

        started = time.perf_counter()
        timed_out = sandbox.execute(
            _target("slow"),
            None,
            policy=SandboxPolicy(timeout_ms=250),
            key="basic",
        )
        elapsed = time.perf_counter() - started
        assert timed_out.ok is False
        assert timed_out.timed_out is True
        assert timed_out.error_type == "TimeoutError"
        assert elapsed < 3.0

    def test_timeout_reaps_worker_process_group(self):
        psutil = pytest.importorskip("psutil")
        sandbox = SubprocessSandbox()
        started = time.perf_counter()

        result = sandbox.execute(
            _target("slow"),
            None,
            policy=SandboxPolicy(timeout_ms=250),
            key="reap",
        )

        assert result.timed_out is True
        assert time.perf_counter() - started < 3.0
        leftovers = [
            child
            for child in psutil.Process(os.getpid()).children(recursive=True)
            if "sandbox_worker" in " ".join(child.cmdline())
        ]
        assert leftovers == []

    @pytest.mark.skipif(os.name != "posix", reason="依赖 POSIX 进程组回收")
    def test_timeout_kills_grandchild_process(self, tmp_path):
        psutil = pytest.importorskip("psutil")
        source = (
            "import os\n"
            "import subprocess\n"
            "import sys\n"
            "import time\n"
            "from pathlib import Path\n"
            "\n"
            "\n"
            "def spawn_grandchild(payload=None):\n"
            "    data_dir = Path(os.environ['XADMIN_PLUGIN_DATA_DIR'])\n"
            "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "    (data_dir / 'grandchild.pid').write_text(str(child.pid), encoding='utf-8')\n"
            "    time.sleep(30)\n"
            "    return 'late'\n"
        )
        root = tmp_path / "plugin_root"
        entry = _write_plugin(root, source)
        sandbox = SubprocessSandbox()
        started = time.perf_counter()

        result = sandbox.execute(
            "spawn_grandchild",
            module_file=entry,
            module_root=root,
            policy=SandboxPolicy(timeout_ms=1500),
            key="grandchild",
        )

        elapsed = time.perf_counter() - started
        assert result.ok is False
        assert result.timed_out is True
        assert result.error_type == "TimeoutError"
        assert elapsed < 3.0
        pid_file = tmp_path / ".plugin-data" / "grandchild" / "grandchild.pid"
        assert pid_file.is_file()
        grandchild_pid = int(pid_file.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 2.0
        grandchild_alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild_pid, 0)
            except ProcessLookupError:
                grandchild_alive = False
                break
            except PermissionError:
                grandchild_alive = True
                break
            else:
                grandchild_alive = True
            time.sleep(0.02)
        assert grandchild_alive is False, f"孙进程 {grandchild_pid} 未被进程组回收"
        leftovers = [
            child
            for child in psutil.Process(os.getpid()).children(recursive=True)
            if "sandbox_worker" in " ".join(child.cmdline())
        ]
        assert leftovers == []
