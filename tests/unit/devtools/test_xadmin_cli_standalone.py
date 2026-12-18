# -*- coding: utf-8 -*-
"""``xadmin`` CLI 零宿主（工作区外）独立运行守护测试。

从非仓库临时目录调用已安装的 console script ``xadmin``，验证未显式设置
``DJANGO_SETTINGS_MODULE`` 时自动回退 ``xadmin_cli.minimal_settings``：文件类命令
（``package create/validate/build/verify``、``dev init/once``）可用；显式设置仍被尊重且
加载失败不回退；``dev up --dry-run`` / ``runtime list`` 行为清晰。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

XADMIN_SCRIPT = Path(sys.executable).with_name("xadmin")
SETTINGS_ENV_VAR = "DJANGO_SETTINGS_MODULE"


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """构造干净子进程环境：去掉宿主设置、PYTHONPATH 与 XADMIN_* 泄漏。"""

    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {SETTINGS_ENV_VAR, "PYTHONPATH", "PYTEST_CURRENT_TEST"} and not key.startswith("XADMIN_")
    }
    env.update(extra or {})
    return env


def _run(args: list[str], cwd: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    if not XADMIN_SCRIPT.is_file():
        pytest.skip(f"未找到已安装的 xadmin console script：{XADMIN_SCRIPT}")
    return subprocess.run(
        [str(XADMIN_SCRIPT), *args],
        cwd=str(cwd),
        env=_clean_env(extra_env),
        capture_output=True,
        text=True,
        timeout=60,
    )


def _payload(result: subprocess.CompletedProcess) -> dict:
    """``--json`` stdout 必须是单个合法 JSON 文档。"""

    assert result.stdout.strip().startswith("{"), result.stderr
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


@pytest.fixture(scope="module")
def standalone_package(tmp_path_factory):
    """在仓库外临时目录生成 backend 模板包（module 内复用，避免重复子进程）。"""

    root = tmp_path_factory.mktemp("xadmin-cli-standalone")
    package_dir = root / "acme-cli"
    result = _run(
        ["package", "create", "acme-cli", "--template", "backend", "--path", str(package_dir), "--json"],
        root,
    )
    return root, package_dir, result


def test_help_works_outside_host_repository(tmp_path):
    result = _run(["--help"], tmp_path)

    assert result.returncode == 0, result.stderr
    assert "package" in result.stdout
    assert "dev" in result.stdout


def test_package_create_and_deep_validate_outside_host(standalone_package):
    root, package_dir, created = standalone_package

    assert created.returncode == 0, created.stderr
    payload = _payload(created)
    assert payload["ok"] is True
    assert payload["package_id"] == "acme_cli"
    manifest = package_dir / "acme_cli" / "xadmin.json"
    assert manifest.is_file()
    assert json.loads(manifest.read_text(encoding="utf-8"))["id"] == "acme_cli"

    validated = _run(["package", "validate", str(package_dir), "--deep", "--json"], root)
    assert validated.returncode == 0, validated.stderr
    assert _payload(validated) == {"ok": True, "checked": 1, "problems": [], "deep": True}


def test_dev_init_outside_host(tmp_path):
    workspace = tmp_path / "ws"
    result = _run(["dev", "init", "--dir", str(workspace), "--json"], tmp_path)

    assert result.returncode == 0, result.stderr
    payload = _payload(result)
    assert payload["ok"] is True
    assert (workspace / "config.yml").is_file()
    assert (workspace / "README.md").is_file()


def test_package_build_and_verify_outside_host(standalone_package, tmp_path):
    root, package_dir, _created = standalone_package
    archive = tmp_path / "acme-cli.xadminpkg"

    built = _run(["package", "build", str(package_dir), "--output", str(archive), "--json"], root)
    assert built.returncode == 0, built.stderr
    build_payload = _payload(built)
    assert build_payload["ok"] is True
    assert build_payload["package_id"] == "acme_cli"
    assert archive.is_file()

    verified = _run(["package", "verify", str(archive), "--json"], root)
    assert verified.returncode == 0, verified.stderr
    verify_payload = _payload(verified)
    assert verify_payload["ok"] is True
    assert verify_payload["checksums_ok"] is True


def test_dev_once_outside_host(standalone_package):
    root, package_dir, _created = standalone_package

    result = _run(["dev", str(package_dir), "--once", "--json"], root)

    assert result.returncode == 0, result.stderr
    payload = _payload(result)
    assert payload["ok"] is True
    assert payload["package_id"] == "acme_cli"
    assert payload["state"] == "enabled"


def test_dev_up_dry_run_and_runtime_list_are_clear_outside_host(tmp_path):
    workspace = tmp_path / "ws"
    up = _run(["dev", "up", "--dir", str(workspace), "--dry-run", "--json"], tmp_path)
    assert up.returncode == 0, up.stderr
    up_payload = _payload(up)
    assert up_payload["ok"] is True
    assert up_payload["dry_run"] is True
    assert [step["name"] for step in up_payload["steps"]] == ["workspace", "migrate", "load_init_json", "serve"]

    runtime_dir = tmp_path / "rt"
    listing = _run(["runtime", "list", "--dir", str(runtime_dir), "--json"], tmp_path)
    assert listing.returncode == 0, listing.stderr
    listing_payload = _payload(listing)
    assert listing_payload["ok"] is True
    assert listing_payload["plugins"] == []


def test_explicit_settings_module_failure_is_not_overridden(tmp_path):
    result = _run(
        ["package", "create", "acme-x", "--template", "backend", "--path", str(tmp_path / "x"), "--json"],
        tmp_path,
        extra_env={SETTINGS_ENV_VAR: "does.not.exist"},
    )

    assert result.returncode != 0
    assert result.stdout == ""
    assert "无法加载 Django 设置" in result.stderr
    assert "does.not.exist" in result.stderr
