# -*- coding: utf-8 -*-
"""运行时插件大规模基准 / 真实流量浸泡脚本的参数、纯函数与清理逻辑测试."""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _load(name: str, filename: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


traffic_common = _load("plugin_runtime_traffic_common_under_test", "plugin_runtime_traffic_common.py")
scale_bench = _load("plugin_runtime_scale_bench_under_test", "plugin_runtime_scale_bench.py")
traffic_soak = _load("plugin_runtime_traffic_soak_under_test", "plugin_runtime_traffic_soak.py")


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


class TestScaleBench:
    def test_parser_defaults_and_validation(self):
        _parser, args = scale_bench._parse_args([])
        assert args.plugins == 100
        assert args.files_per_plugin == 9
        assert args.enable_plugins == 0
        assert args.duration == 20.0
        assert args.interval == 0.05
        with pytest.raises(SystemExit):
            scale_bench._parse_args(["--plugins", "0"])
        with pytest.raises(SystemExit):
            scale_bench._parse_args(["--plugins", "3", "--enable-plugins", "4"])
        with pytest.raises(SystemExit):
            scale_bench._parse_args(["--interval", "0"])

    def test_plugin_generation_and_atomic_version_write(self, tmp_path):
        package_id = scale_bench.write_plugin_dir(tmp_path, 3, 2)
        plugin_dir = tmp_path / package_id
        assert package_id == "scale_plugin_003"
        assert (plugin_dir / "xadmin.json").is_file()
        assert (plugin_dir / "plugin.py").is_file()
        resources = sorted((plugin_dir / "resources").iterdir())
        assert [item.name for item in resources] == ["res_00.json", "res_01.json"]
        manifest = json.loads((plugin_dir / "xadmin.json").read_text(encoding="utf-8"))
        assert manifest["id"] == package_id
        assert manifest["sandbox"]["mode"] == "inprocess"
        source = (plugin_dir / "plugin.py").read_text(encoding="utf-8")
        assert "VALUE = 'v0'" in source
        assert "register_extension" in source

        scale_bench.write_plugin_version(tmp_path, plugin_dir, package_id, "v9")
        updated = (plugin_dir / "plugin.py").read_text(encoding="utf-8")
        assert "VALUE = 'v9'" in updated
        assert not (tmp_path / scale_bench.HOT_TMP_FILENAME).exists()

    def test_prepare_root_enables_subset(self, tmp_path):
        args = SimpleNamespace(plugins=3, files_per_plugin=1, enable_plugins=2)
        ids, enabled, plugin_dir = scale_bench.prepare_root(tmp_path, args)
        assert len(ids) == 3
        assert enabled == ids[:2]
        assert plugin_dir == tmp_path / ids[0]
        state = json.loads((tmp_path / scale_bench.STATE_FILENAME).read_text(encoding="utf-8"))
        assert state["enabled"] == ids[:2]

    def test_percentile(self):
        assert scale_bench.percentile([], 0.5) == 0.0
        values = [5.0, 1.0, 3.0, 2.0, 4.0]
        assert scale_bench.percentile(values, 0.0) == 1.0
        assert scale_bench.percentile(values, 0.5) == 3.0
        assert scale_bench.percentile(values, 1.0) == 5.0

    def test_cleanup_auto_and_explicit_dir(self, tmp_path):
        auto_root = tmp_path / "auto"
        auto_root.mkdir()
        assert scale_bench._cleanup(auto_root, True) is True
        assert not auto_root.exists()

        explicit = tmp_path / "explicit"
        explicit.mkdir()
        scale_bench.write_plugin_dir(explicit, 0, 1)
        (explicit / scale_bench.STATE_FILENAME).write_text("{}", encoding="utf-8")
        (explicit / scale_bench.HOT_TMP_FILENAME).write_text("tmp", encoding="utf-8")
        (explicit / "keep.txt").write_text("keep", encoding="utf-8")
        assert scale_bench._cleanup(explicit, False) is True
        assert explicit.is_dir()
        assert (explicit / "keep.txt").is_file()
        assert not (explicit / "scale_plugin_000").exists()
        assert not (explicit / scale_bench.STATE_FILENAME).exists()
        assert not (explicit / scale_bench.HOT_TMP_FILENAME).exists()

    def test_is_ok_requires_convergence_and_clean_state(self):
        base: dict[str, Any] = {
            "ok": False,
            "failures": 0,
            "plugins": 2,
            "plugins_available": 2,
            "plugins_enabled": 2,
            "expected_enabled": 2,
            "polls": 3,
            "hot_update_converged": True,
            "watcher_alive": True,
            "module_count": 2,
            "module_growth": 0,
            "watcher_threads_after_stop": 0,
            "cleanup": True,
        }
        assert scale_bench._is_ok(base) is True
        assert scale_bench._is_ok({**base, "failures": 1}) is False
        assert scale_bench._is_ok({**base, "hot_update_converged": False}) is False
        assert scale_bench._is_ok({**base, "module_growth": 1}) is False
        assert scale_bench._is_ok({**base, "watcher_threads_after_stop": 1}) is False
        assert scale_bench._is_ok({**base, "cleanup": False}) is False

    def test_isolate_environment_merges_overrides(self, monkeypatch):
        monkeypatch.setenv("XADMIN_CONFIG_OVERRIDES", '{"FOO": "bar", "DB_ENGINE": "postgresql"}')
        monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        monkeypatch.setenv("XADMIN_PROCESS_ROLE", "web")
        scale_bench._isolate_environment()
        import os

        assert os.environ["XADMIN_PROCESS_ROLE"] == "cli"
        assert "PYTEST_XDIST_WORKER" in os.environ
        overrides = json.loads(os.environ["XADMIN_CONFIG_OVERRIDES"])
        assert overrides["FOO"] == "bar"
        assert overrides["DB_ENGINE"] == "postgresql"
        assert overrides["DB_DATABASE"] == ":memory:"
        assert overrides["LOG_LEVEL"] == "CRITICAL"

    def test_script_small_scale_subprocess_json(self):
        import subprocess

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "plugin_runtime_scale_bench.py"),
                "--plugins",
                "2",
                "--files-per-plugin",
                "1",
                "--duration",
                "0.5",
                "--interval",
                "0.05",
                "--json",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=90.0,
        )
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        assert payload["ok"] is True
        assert payload["plugins"] == 2
        assert payload["plugins_available"] == 2
        assert payload["plugins_enabled"] == 2
        assert payload["files_total"] == 7
        assert payload["hot_update_converged"] is True
        assert payload["reloads_delta"] == 1
        assert payload["module_count"] == 2 and payload["module_growth"] == 0
        assert payload["watcher_threads_after_stop"] == 0
        assert payload["polls"] > 0
        assert payload["cleanup"] is True
        assert not Path(payload["root"]).exists()


class TestTrafficCommon:
    def test_plugin_source_and_manifest(self):
        source = traffic_common.plugin_source("v7")
        assert "VALUE = 'v7'" in source
        assert "register_route" in source
        assert "core.search.provider" in source
        assert "register_menu" in source
        assert "JsonResponse" in source
        manifest = traffic_common.manifest_data()
        assert manifest["id"] == traffic_common.PLUGIN_ID
        assert "route.register" in manifest["permissions"]
        assert "extension.register" in manifest["permissions"]
        assert manifest["sandbox"]["mode"] == "inprocess"

    def test_prepare_root_and_write_version(self, tmp_path):
        plugin_dir = traffic_common.prepare_root(tmp_path)
        assert plugin_dir == tmp_path / traffic_common.PLUGIN_ID
        assert (plugin_dir / "xadmin.json").is_file()
        assert "VALUE = 'v0'" in (plugin_dir / "plugin.py").read_text(encoding="utf-8")
        state = json.loads((tmp_path / traffic_common.STATE_FILENAME).read_text(encoding="utf-8"))
        assert state == {"enabled": [traffic_common.PLUGIN_ID]}
        traffic_common.write_version(tmp_path, plugin_dir, "v1")
        assert "VALUE = 'v1'" in (plugin_dir / "plugin.py").read_text(encoding="utf-8")
        assert not (tmp_path / traffic_common.HOT_TMP_FILENAME).exists()

    def test_build_env_sets_runtime_flags_and_overrides(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XADMIN_CONFIG_OVERRIDES", '{"DEBUG": true, "CUSTOM_KEY": "x"}')
        env = traffic_common.build_env(tmp_path, {"DB_PORT": 1234})
        assert env["XADMIN_PLUGIN_RUNTIME_DIR"] == str(tmp_path)
        assert env["XADMIN_PROCESS_ROLE"] == "web"
        assert env["XADMIN_PLUGIN_RUNTIME_WATCH"] == "1"
        assert env["XADMIN_PLUGIN_RUNTIME_WATCH_JITTER"] == "0"
        assert env["XADMIN_PLUGIN_RUNTIME_STATE_BACKEND"] == "file"
        enabled_points = env[traffic_common.SENSITIVE_EXTENSION_POINTS_ENV].split()
        assert traffic_common.MENU_PROVIDER_POINT in enabled_points
        overrides = json.loads(env["XADMIN_CONFIG_OVERRIDES"])
        assert overrides["CUSTOM_KEY"] == "x"
        assert overrides["DB_PORT"] == 1234
        assert overrides["DB_HOST"] == "127.0.0.1"
        assert overrides["REDIS_PORT"] == 56379

    def test_pick_port_avoids_occupied_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            occupied = int(sock.getsockname()[1])
            sock.listen(1)
            picked = traffic_common.pick_port(occupied)
            assert picked != occupied
            assert 0 < picked < 65536

    def test_summarize_load_classifies_reload_window(self):
        stats: dict[str, Any] = {
            "responses": 5,
            "connection_errors": 1,
            "latencies": [1.0, 2.0, 3.0, 4.0, 5.0],
            "status_counts": {"200": 2, "404": 2, "500": 1},
            "records": [(0.5, 404), (1.5, 200), (2.0, 404), (2.5, 200), (3.0, 500), (4.0, 0)],
            "error_samples": ["sample"],
        }
        summary = traffic_common.summarize_load(stats, (0.0, 1.0))
        assert summary["requests_total"] == 6
        assert summary["requests_ok"] == 2
        assert summary["requests_failed"] == 4
        assert summary["connection_errors"] == 1
        assert summary["server_errors"] == 1
        assert summary["client_errors"] == 2
        assert summary["reload_window_errors"] == 1
        assert summary["outside_errors"] == 3
        assert summary["latency_ms"]["p50"] == 3.0

    def test_scan_log_separates_errors_and_watcher_lines(self, tmp_path):
        log = tmp_path / "host.log"
        log.write_text(
            "\n".join(
                [
                    "[ WARN] serializer without request context",
                    "Traceback (most recent call last):",
                    "[ERROR] boom",
                    "[ WARN] 运行时插件热重载失败（已隔离）",
                    "[ INFO] 运行时插件 watcher 正常摘要",
                ]
            ),
            encoding="utf-8",
        )
        errors, watcher_lines = traffic_common.scan_log(log)
        assert len(errors) == 2
        assert any("Traceback" in item for item in errors)
        assert len(watcher_lines) == 1
        assert "热重载失败" in watcher_lines[0]

    def test_scan_log_only_flags_alert_level_watcher_failures(self, tmp_path):
        log = tmp_path / "host.log"
        log.write_text(
            "\n".join(
                [
                    "2026-12-19 10:00:00.001 [abc INFO] [SYSTEM] [devtools.services.plugin_runtime_watch.tick:1] 运行时插件 watcher 正常",
                    '{"time": "2026-12-19T10:00:00.002+08:00", "level": "INFO", "message": "运行时插件 watcher 正常"}',
                    "2026-12-19 10:00:00.003 [ WARN] [SYSTEM] [devtools.services.plugin_runtime_watch._poll_once:414] 运行时插件热重载失败（已隔离）：package=soak error=boom",
                    '{"level": "ERROR", "logger": "devtools.services.plugin_runtime_watch", "message": "运行时插件热重载轮询失败（已隔离）"}',
                ]
            ),
            encoding="utf-8",
        )
        _errors, watcher_lines = traffic_common.scan_log(log)
        assert len(watcher_lines) == 2
        assert any("热重载失败" in item for item in watcher_lines)
        assert any("热重载轮询失败" in item for item in watcher_lines)
        assert not any("正常" in item for item in watcher_lines)


class TestTrafficSoak:
    def test_parser_defaults_and_validation(self):
        _parser, args = traffic_soak._parse_args([])
        assert args.port == 18993
        assert args.duration == 20.0
        assert args.threads == 6
        assert args.overrides == {}
        _parser, args = traffic_soak._parse_args(["--config-overrides", '{"DEBUG": false}'])
        assert args.overrides == {"DEBUG": False}
        with pytest.raises(SystemExit):
            traffic_soak._parse_args(["--config-overrides", "{bad"])
        with pytest.raises(SystemExit):
            traffic_soak._parse_args(["--config-overrides", "[1, 2]"])
        with pytest.raises(SystemExit):
            traffic_soak._parse_args(["--threads", "0"])
        with pytest.raises(SystemExit):
            traffic_soak._parse_args(["--port", "70000"])

    def test_cleanup_removes_generated_artifacts_only(self, tmp_path):
        traffic_common.prepare_root(tmp_path)
        (tmp_path / traffic_common.LOG_FILENAME).write_text("log", encoding="utf-8")
        (tmp_path / "keep.txt").write_text("keep", encoding="utf-8")
        assert traffic_soak._cleanup(tmp_path, False) is True
        assert (tmp_path / "keep.txt").is_file()
        assert not (tmp_path / traffic_common.PLUGIN_ID).exists()
        assert not (tmp_path / traffic_common.STATE_FILENAME).exists()
        assert not (tmp_path / traffic_common.LOG_FILENAME).exists()

        auto_root = tmp_path / "auto"
        auto_root.mkdir()
        assert traffic_soak._cleanup(auto_root, True) is True
        assert not auto_root.exists()

    def test_is_ok_allows_reload_window_errors_only(self):
        base: dict[str, Any] = {
            "ok": False,
            "failures": 0,
            "requests_ok": 10,
            "server_errors": 0,
            "connection_errors": 0,
            "outside_errors": 0,
            "reload_window_errors": 2,
            "reload_converged": True,
            "host_log_errors": [],
            "watcher_log_lines": [],
            "port_released": True,
            "process_exit_code": -15,
            "cleanup": True,
        }
        assert traffic_soak._is_ok(base) is True
        assert traffic_soak._is_ok({**base, "requests_ok": 0}) is False
        assert traffic_soak._is_ok({**base, "server_errors": 1}) is False
        assert traffic_soak._is_ok({**base, "connection_errors": 1}) is False
        assert traffic_soak._is_ok({**base, "outside_errors": 1}) is False
        assert traffic_soak._is_ok({**base, "host_log_errors": ["err"]}) is False
        assert traffic_soak._is_ok({**base, "watcher_log_lines": ["warn"]}) is False
        assert traffic_soak._is_ok({**base, "port_released": False}) is False
        assert traffic_soak._is_ok({**base, "cleanup": False}) is False

    # 子进程以独立连接向当前测试库提交插件生命周期审计（OperationLog / PackageLifecycleEvent），
    # 普通 django_db 的事务回滚看不到这些已提交行，会污染后续按操作日志计数的用例；
    # transaction=True 让用例结束 flush 全表，把子进程写入一并清掉。
    @pytest.mark.django_db(transaction=True)
    @pytest.mark.skipif(
        not (_port_open(55433) and _port_open(56379)),
        reason="本地测试栈（PG 55433 / Redis 56379）未启动",
    )
    def test_script_short_traffic_subprocess_json(self):
        import subprocess

        from django.conf import settings

        # 子进程宿主不能依赖基础库 xadmin_realtest 的预置状态（全新测试栈未迁移）：
        # 显式指向当前 worker 已迁移的测试库，并同步连接参数，保持用例自洽可独立运行。
        db = settings.DATABASES["default"]
        db_overrides = {
            "DB_DATABASE": db["NAME"],
            "DB_HOST": db["HOST"],
            "DB_PORT": int(db["PORT"]),
            "DB_USER": db["USER"],
            "DB_PASSWORD": db["PASSWORD"],
        }
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "plugin_runtime_traffic_soak.py"),
                "--duration",
                "1.5",
                "--threads",
                "2",
                "--json",
                "--config-overrides",
                json.dumps(db_overrides),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=90.0,
        )
        assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
        payload = json.loads(result.stdout)
        assert payload["ok"] is True
        assert payload["requests_ok"] > 0
        assert payload["server_errors"] == 0
        assert payload["connection_errors"] == 0
        assert payload["outside_errors"] == 0
        assert payload["reload_converged"] is True
        assert payload["port_released"] is True
        assert payload["cleanup"] is True
        assert not Path(payload["root"]).exists()
