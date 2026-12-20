# -*- coding: utf-8 -*-
"""生产镜像摘包态验证脚本（`scripts/verify_package_trim_image.sh`）的轻量守护。

不执行真实 docker build / 容器启动（成本高且依赖本机 Docker）：只校验脚本语法、
帮助输出、参数前置校验与关键断言/清理契约在脚本中存在，避免脚本被改坏后到
发布验证阶段才发现。
"""

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "verify_package_trim_image.sh"


def run_script(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_script_exists_and_is_executable():
    assert SCRIPT.is_file()
    assert SCRIPT.stat().st_mode & 0o111


def test_bash_syntax():
    result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_help_lists_parameters():
    result = run_script("--help")
    assert result.returncode == 0, result.stderr
    for option in ("--image", "--no-build", "--disable", "--keep", "--port", "--pg-image", "--redis-image"):
        assert option in result.stdout


def test_invalid_arguments_fail_before_docker_preflight():
    bad_port = run_script("--port", "not-a-port")
    assert bad_port.returncode == 2
    assert "--port" in bad_port.stderr

    bad_disable = run_script("--disable", "open_platform,")
    assert bad_disable.returncode == 2
    assert "--disable" in bad_disable.stderr

    unknown = run_script("--ghost-option")
    assert unknown.returncode == 2
    assert "未知参数" in unknown.stderr


def test_script_contracts_present():
    source = SCRIPT.read_text(encoding="utf-8")
    for needle in (
        "set -euo pipefail",
        "trap cleanup EXIT",
        "--build-arg",
        "PACKAGE_DISABLE",
        "xadmin.json",
        "load_init_json",
        "check",
        "package_disabled",
        "start web",
        "docker restart",
        "/Users/isummer",
    ):
        if needle == "/Users/isummer":
            assert needle not in source
        else:
            assert needle in source, f"脚本缺少关键契约：{needle}"
