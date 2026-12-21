# -*- coding: utf-8 -*-
"""内部 worker / sandbox RPC 协议 JSON 键统一为 snake_case 的守护用例。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from common.core.plugin import (
    lifecycle_host_protocol,
    lifecycle_worker,
    lifecycle_worker_server,
    sandbox_subprocess,
    sandbox_worker,
)
from common.core.plugin.lifecycle_worker import PersistentPluginWorker
from common.core.plugin.sandbox import SandboxPolicy, SubprocessSandbox

#: 大版本 6.0.0 起禁止再出现的旧 camelCase RPC 协议键
LEGACY_CAMEL_KEYS = (
    "moduleFile",
    "moduleSource",
    "moduleRoot",
    "adaptArity",
    "memoryMb",
    "cpuSeconds",
    "errorType",
)


def _assert_no_legacy_keys(payload: dict[str, object]) -> None:
    for key in LEGACY_CAMEL_KEYS:
        assert key not in payload, f"旧 camelCase 协议键仍存在：{key}"


def test_sandbox_request_encoding_uses_snake_case_keys(tmp_path):
    request = sandbox_subprocess._encode_request(  # noqa: SLF001 协议编码入口守护
        "on_load",
        None,
        ["ctx"],
        None,
        SandboxPolicy(memory_mb=64, cpu_seconds=2),
        module_file=tmp_path / "plugin.py",
        module_source="def on_load(ctx):\n    return ctx\n",
        module_root=tmp_path,
        adapt_arity=True,
    )
    body = json.loads(request)
    assert body["module_file"] == str(tmp_path / "plugin.py")
    assert body["module_source"] == "def on_load(ctx):\n    return ctx\n"
    assert body["module_root"] == str(tmp_path)
    assert body["adapt_arity"] is True
    assert body["memory_mb"] == 64
    assert body["cpu_seconds"] == 2
    _assert_no_legacy_keys(body)


def test_sandbox_worker_accepts_snake_case_and_ignores_legacy_keys(tmp_path):
    assert sandbox_worker._loads_from_request({"moduleFile": str(tmp_path / "x.py")}) is False  # noqa: SLF001
    assert sandbox_worker._loads_from_request({"module_file": str(tmp_path / "x.py")}) is True  # noqa: SLF001
    assert sandbox_worker._loads_from_request({"module_source": "VALUE = 1\n"}) is True  # noqa: SLF001
    response = sandbox_worker.run_request(
        {"target": "builtins:len", "args": [[1, 2, 3]], "adapt_arity": True, "memory_mb": 0, "cpu_seconds": 0}
    )
    assert response == {"ok": True, "value": 3}


def test_sandbox_worker_subprocess_roundtrip_uses_error_type():
    completed = subprocess.run(
        [sys.executable, str(sandbox_subprocess._WORKER_SCRIPT)],  # noqa: SLF001
        input=json.dumps({"target": "builtins:len", "args": [], "memory_mb": 0, "cpu_seconds": 0}),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    response = json.loads(completed.stdout)
    assert response["ok"] is False
    assert response["error_type"] == "TypeError"
    _assert_no_legacy_keys(response)


def test_sandbox_parse_output_reads_error_type_without_legacy_alias():
    sandbox = SubprocessSandbox()
    start = time.perf_counter()
    current = sandbox._parse_output(  # noqa: SLF001 响应解码入口守护
        json.dumps({"ok": False, "error": "boom", "error_type": "ValueError"}).encode("utf-8"),
        b"",
        0,
        "key",
        start,
        None,
    )
    assert current.error_type == "ValueError"
    legacy = sandbox._parse_output(  # noqa: SLF001 旧字段不再兼容
        json.dumps({"ok": False, "error": "boom", "errorType": "ValueError"}).encode("utf-8"),
        b"",
        0,
        "key",
        start,
        None,
    )
    assert legacy.error_type == "SandboxWorkerError"


def test_persistent_worker_requests_use_snake_case_keys(tmp_path, monkeypatch):
    worker = PersistentPluginWorker(
        "snake_protocol",
        SandboxPolicy(memory_mb=128, cpu_seconds=5),
    )
    requests: list[dict[str, object]] = []

    class _FakeProc:
        pid = 4242
        stdout = None
        stderr = None
        stdin = None

        def poll(self):
            return None

    def fake_exchange(request, *, timeout_ms):
        requests.append(dict(request))
        if request.get("op") == "load":
            return {"ok": True, "value": {"callbacks": ["on_load"]}}
        return {"ok": False, "error": "boom", "error_type": "WorkerCallbackError"}

    monkeypatch.setattr(lifecycle_worker, "_worker_command", lambda *args, **kwargs: [sys.executable, "worker"])
    monkeypatch.setattr(lifecycle_worker, "_worker_env", lambda *args, **kwargs: {})
    monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: _FakeProc())
    monkeypatch.setattr(worker, "_start_readers", lambda proc, out_queue: None)
    monkeypatch.setattr(worker, "_exchange", fake_exchange)

    worker._spawn(tmp_path / "plugin.py", tmp_path)  # noqa: SLF001 协议请求守护
    load_request = requests[0]
    assert load_request["op"] == "load"
    assert load_request["module_file"] == str(tmp_path / "plugin.py")
    assert load_request["module_root"] == str(tmp_path)
    assert load_request["memory_mb"] == 128
    assert load_request["cpu_seconds"] == 5
    _assert_no_legacy_keys(load_request)

    result = worker.call("on_load", ["ctx"], adapt_arity=True)
    call_request = requests[1]
    assert call_request["adapt_arity"] is True
    _assert_no_legacy_keys(call_request)
    assert result.ok is False
    assert result.error_type == "WorkerCallbackError"


def test_worker_server_handles_snake_case_requests_and_error_type(tmp_path, monkeypatch):
    root = tmp_path / "pkg"
    root.mkdir()
    entry = root / "plugin.py"
    entry.write_text(
        "def on_load(ctx):\n    return 'loaded'\n\ndef add(left, right):\n    return left + right\n",
        encoding="utf-8",
    )
    original_cwd = os.getcwd()
    original_path = list(sys.path)
    original_module = lifecycle_worker_server._MODULE  # noqa: SLF001 测试结束恢复全局状态
    try:
        load = lifecycle_worker_server.handle_request(
            {
                "id": 1,
                "op": "load",
                "module_file": str(entry),
                "module_root": str(root),
                "memory_mb": 0,
                "cpu_seconds": 0,
            }
        )
        assert load["ok"] is True
        assert "on_load" in load["value"]["callbacks"]
        call = lifecycle_worker_server.handle_request(
            {"id": 2, "op": "call", "name": "on_load", "args": [{}], "adapt_arity": True}
        )
        assert call == {"id": 2, "ok": True, "value": "loaded"}
        invoke = lifecycle_worker_server.handle_request(
            {"id": 3, "op": "invoke", "function": "add", "args": [2, 3], "kwargs": {}}
        )
        assert invoke == {"id": 3, "ok": True, "value": 5}
        try:
            lifecycle_worker_server.handle_request({"id": 4, "op": "call", "name": "missing", "args": []})
        except ValueError as exc:
            error = lifecycle_worker_server._error_response(4, exc)  # noqa: SLF001 错误响应信封守护
        else:  # pragma: no cover - 未命中异常分支直接失败
            raise AssertionError("未知回调名应抛出 ValueError")
        assert error["ok"] is False
        assert error["error_type"] == "ValueError"
        _assert_no_legacy_keys(error)
    finally:
        os.chdir(original_cwd)
        sys.path[:] = original_path
        lifecycle_worker_server._MODULE = original_module  # noqa: SLF001 恢复全局模块缓存


def test_host_call_response_envelope_uses_error_type():
    success = lifecycle_host_protocol.build_host_call_response(
        lambda method, params: {"method": method, "params": params},
        {"id": 1, "method": "emit_event", "params": {"name": "demo"}},
    )
    assert success["ok"] is True
    assert success["value"] == {"method": "emit_event", "params": {"name": "demo"}}

    failed = lifecycle_host_protocol.build_host_call_response(None, {"id": 2, "method": "emit_event", "params": {}})
    assert failed["ok"] is False
    assert failed["error_type"] == "RuntimeError"
    _assert_no_legacy_keys(failed)
    encoded = lifecycle_host_protocol.encode_host_call_response(failed)
    assert json.loads(encoded)["error_type"] == "RuntimeError"
    assert "errorType" not in encoded
