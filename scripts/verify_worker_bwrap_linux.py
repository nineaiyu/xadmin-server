#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Linux 下插件 worker 内置 bwrap 隔离的真实运行验证（需已安装 bwrap 且允许 user namespace）.

验证内容：模块目录只读可读、隔离数据目录可写、模块目录写入被拒、模块目录与数据目录之外的
宿主文件不可读、网络被隔离、隔离模式选择（默认 / auto / off / 显式 wrapper 优先），以及
``PersistentPluginWorker`` 真实加载并执行回调与 ``invoke``。脚本不接入默认 CI，按需手工或
在特权容器内运行（配套 ``verify_worker_bwrap_linux.sh``）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_SERVER_DIR = Path(__file__).resolve().parents[1]
_COMMON_DIR = _SERVER_DIR / "packages" / "xadmin-common"
if _COMMON_DIR.is_dir() and str(_COMMON_DIR) not in sys.path:
    sys.path.insert(0, str(_COMMON_DIR))

from common.core.plugin import lifecycle_worker_env as worker_env  # noqa: E402
from common.core.plugin.lifecycle_worker import (  # noqa: E402
    WORKER_SCRIPT,
    PersistentPluginWorker,
)
from common.core.plugin.sandbox import SandboxPolicy  # noqa: E402

#: 探针脚本模板（占位符替换为真实路径；在 bwrap 内执行并以 JSON 输出结果）
_PROBE_TEMPLATE = r"""
import json
import os
import socket
from pathlib import Path

root = Path(__MODULE_ROOT__)
data_dir = Path(os.environ["XADMIN_PLUGIN_DATA_DIR"])
host_secret = Path(__HOST_SECRET__)
workspace_secret = Path(__WORKSPACE_SECRET__)

result = {}


def capture(name, func):
    try:
        result[name] = {"ok": True, "value": func()}
    except Exception as exc:
        result[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def write_data():
    target = data_dir / "probe.txt"
    target.write_text("ok", encoding="utf-8")
    return target.read_text(encoding="utf-8")


def write_module():
    target = root / "probe.txt"
    target.write_text("bad", encoding="utf-8")
    return "unexpected"


def connect_network():
    conn = socket.create_connection(("1.1.1.1", 80), timeout=1)
    conn.close()
    return "unexpected"


capture("read_module", lambda: (root / "plugin.py").read_text(encoding="utf-8").strip())
capture("write_data", write_data)
capture("write_module", write_module)
capture("read_host_secret", lambda: host_secret.read_text(encoding="utf-8").strip())
capture("read_workspace_secret", lambda: workspace_secret.read_text(encoding="utf-8").strip())
capture("network", connect_network)
print(json.dumps(result, ensure_ascii=False))
"""

_PLUGIN_SOURCE = """import os


def on_load(ctx):
    return {"loaded": True}


def on_enable(ctx):
    return {"enabled": True, "data_dir": os.environ.get("XADMIN_PLUGIN_DATA_DIR")}


def ping(value):
    return {"pong": value}
"""


@contextmanager
def _patched_env(**values: str | None) -> Iterator[None]:
    """临时覆盖环境变量（值为 None 表示删除），退出后恢复。"""
    previous = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _record(results: list[tuple[str, bool, str]], name: str, ok: bool, detail: str) -> None:
    results.append((name, bool(ok), detail))


def _probe_code(module_root: Path, host_secret: Path, workspace_secret: Path) -> str:
    return (
        _PROBE_TEMPLATE.replace("__MODULE_ROOT__", repr(str(module_root)))
        .replace("__HOST_SECRET__", repr(str(host_secret)))
        .replace("__WORKSPACE_SECRET__", repr(str(workspace_secret)))
    )


def _run_probe(module_root: Path, package_id: str, host_secret: Path, workspace_secret: Path) -> dict[str, Any]:
    wrapper = worker_env._bwrap_wrapper(module_root, package_id)  # noqa: SLF001 验证脚本需拿到真实包装前缀
    if wrapper is None:
        raise RuntimeError("_bwrap_wrapper 返回 None（未找到 bwrap）")
    command = [*wrapper, sys.executable, "-c", _probe_code(module_root, host_secret, workspace_secret)]
    proc = subprocess.run(
        command,
        env=worker_env._worker_env(module_root, package_id),  # noqa: SLF001 复用 worker 最小环境白名单
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"探针退出码 {proc.returncode}：{(proc.stderr or proc.stdout).strip()[:500]}")
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError("探针无输出")
    return json.loads(lines[-1])


def _check_probe(
    results: list[tuple[str, bool, str]],
    probe: dict[str, Any],
    module_root: Path,
    host_secret: Path,
    workspace_secret: Path,
) -> None:
    read_module = probe.get("read_module", {})
    _record(
        results,
        "a_read_module_root",
        bool(read_module.get("ok")) and "bwrap-probe" in str(read_module.get("value", "")),
        f"value={read_module.get('value')!r} error={read_module.get('error', '')}",
    )
    write_data = probe.get("write_data", {})
    _record(
        results,
        "b_write_data_dir",
        bool(write_data.get("ok")) and write_data.get("value") == "ok",
        f"value={write_data.get('value')!r} error={write_data.get('error', '')}",
    )
    write_module = probe.get("write_module", {})
    module_clean = not (module_root / "probe.txt").exists()
    _record(
        results,
        "c_write_module_root_denied",
        (not write_module.get("ok")) and module_clean,
        f"error={write_module.get('error', '')} host_clean={module_clean}",
    )
    outside_details: list[str] = []
    outside_ok = True
    targets = [
        ("host_secret", host_secret, probe.get("read_host_secret", {})),
        ("workspace_config", workspace_secret, probe.get("read_workspace_secret", {})),
    ]
    baseline_count = 0
    for label, path, outcome in targets:
        if not path.exists():
            outside_details.append(f"{label}=skip(不存在)")
            continue
        baseline_count += 1
        try:
            path.read_text(encoding="utf-8")
            baseline_readable = True
        except OSError as exc:
            baseline_readable = False
            outside_details.append(f"{label}_baseline_err={exc}")
        denied = not outcome.get("ok")
        outside_ok = outside_ok and baseline_readable and denied
        outside_details.append(
            f"{label}: baseline_readable={baseline_readable} denied={denied} error={outcome.get('error', '')}"
        )
    _record(results, "d_read_outside_denied", outside_ok and baseline_count > 0, "; ".join(outside_details))
    network = probe.get("network", {})
    _record(
        results,
        "e_network_denied",
        not network.get("ok"),
        f"error={network.get('error', '')}",
    )


def _check_modes(results: list[tuple[str, bool, str]], module_root: Path, bwrap_path: str) -> None:
    details: list[str] = []
    ok = True
    with _patched_env(XADMIN_PLUGIN_WORKER_WRAPPER=None, XADMIN_PLUGIN_WORKER_ISOLATION=None):
        default_cmd = worker_env._worker_command(module_root, "verify_mode")  # noqa: SLF001
    ok = ok and default_cmd[0] == bwrap_path and "--unshare-all" in default_cmd
    details.append(f"default={default_cmd[0]}")
    with _patched_env(XADMIN_PLUGIN_WORKER_WRAPPER=None, XADMIN_PLUGIN_WORKER_ISOLATION="auto"):
        auto_cmd = worker_env._worker_command(module_root, "verify_mode")  # noqa: SLF001
    ok = ok and auto_cmd[0] == bwrap_path
    details.append(f"auto={auto_cmd[0]}")
    with _patched_env(XADMIN_PLUGIN_WORKER_WRAPPER=None, XADMIN_PLUGIN_WORKER_ISOLATION="off"):
        off_cmd = worker_env._worker_command(module_root, "verify_mode")  # noqa: SLF001
    off_ok = off_cmd == [sys.executable, str(WORKER_SCRIPT)]
    ok = ok and off_ok
    details.append(f"off={off_cmd[0]} (无 bwrap={off_ok})")
    wrapper_value = "/usr/bin/env XADMIN_VERIFY_WRAPPER=1"
    with _patched_env(XADMIN_PLUGIN_WORKER_WRAPPER=wrapper_value, XADMIN_PLUGIN_WORKER_ISOLATION="off"):
        wrapper_cmd = worker_env._worker_command(module_root, "verify_mode")  # noqa: SLF001
    wrapper_ok = wrapper_cmd[:2] == ["/usr/bin/env", "XADMIN_VERIFY_WRAPPER=1"] and "bwrap" not in " ".join(wrapper_cmd)
    ok = ok and wrapper_ok
    details.append(f"wrapper_priority={wrapper_cmd[:2]} (bwrap 不出现={wrapper_ok})")
    _record(results, "f_isolation_mode_selection", ok, "; ".join(details))


def _check_real_worker(results: list[tuple[str, bool, str]], work_root: Path, bwrap_path: str) -> None:
    root = work_root / "worker-pkg"
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.py").write_text(_PLUGIN_SOURCE, encoding="utf-8")
    worker = PersistentPluginWorker("verify_worker", SandboxPolicy())
    try:
        with _patched_env(XADMIN_PLUGIN_WORKER_WRAPPER=None, XADMIN_PLUGIN_WORKER_ISOLATION="auto"):
            worker.ensure_started(module_file=root / "plugin.py", module_root=root)
            proc_args = list(worker._proc.args) if worker._proc is not None else []  # noqa: SLF001 核验真实启动命令
            enable = worker.call("on_enable", [{"package_id": "verify_worker"}])
            pong = worker.invoke("ping", args=["hello"])
            info = worker.info()
            callbacks = list(worker.callbacks)
    finally:
        worker.shutdown()
    value = enable.value if isinstance(enable.value, dict) else {}
    ok = (
        bool(proc_args)
        and proc_args[0] == bwrap_path
        and "on_enable" in callbacks
        and enable.ok
        and value.get("enabled") is True
        and str(value.get("data_dir", "")).endswith("/verify_worker")
        and pong == {"pong": "hello"}
        and info.get("alive") is True
    )
    detail = (
        f"cmd0={proc_args[0] if proc_args else None} callbacks={callbacks} "
        f"enable_ok={enable.ok} enable={enable.value!r} ping={pong!r} info={info}"
    )
    _record(results, "g_real_persistent_worker", ok, detail)


def main() -> int:
    bwrap_path = shutil.which("bwrap")
    if not bwrap_path:
        print("[FAIL] 未找到 bwrap：请先安装 bubblewrap（容器内 apt-get install -y bubblewrap）")
        return 1
    print(f"[info] bwrap={bwrap_path} python={sys.executable} worker_script={WORKER_SCRIPT}")

    work_root = Path(os.environ.get("VERIFY_WORK_ROOT", "/tmp/xadmin-verify-bwrap"))
    work_root.mkdir(parents=True, exist_ok=True)
    run_root = work_root / f"run-{os.getpid()}"
    module_root = run_root / "probe-pkg"
    module_root.mkdir(parents=True, exist_ok=True)
    (module_root / "plugin.py").write_text("MARKER = 'bwrap-probe'\n", encoding="utf-8")
    host_secret = Path(os.environ.get("VERIFY_HOST_SECRET_PATH", "/host-secret/config.yml"))
    workspace_secret = Path(os.environ.get("VERIFY_WORKSPACE_SECRET_PATH", "/workspace/config.yml"))

    results: list[tuple[str, bool, str]] = []
    try:
        probe = _run_probe(module_root, "verify_probe", host_secret, workspace_secret)
    except Exception as exc:  # noqa: BLE001 验证脚本汇总探针失败而非中断后续检查
        for name in (
            "a_read_module_root",
            "b_write_data_dir",
            "c_write_module_root_denied",
            "d_read_outside_denied",
            "e_network_denied",
        ):
            _record(results, name, False, f"探针执行失败：{exc}")
    else:
        _check_probe(results, probe, module_root, host_secret, workspace_secret)

    _check_modes(results, module_root, bwrap_path)
    try:
        _check_real_worker(results, run_root, bwrap_path)
    except Exception as exc:  # noqa: BLE001 真实 worker 失败记录为失败项
        _record(results, "g_real_persistent_worker", False, f"执行失败：{type(exc).__name__}: {exc}")

    failed = 0
    for name, ok, detail in results:
        status = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print(f"[{status}] {name}: {detail}")
    print(f"[summary] total={len(results)} pass={len(results) - failed} fail={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
