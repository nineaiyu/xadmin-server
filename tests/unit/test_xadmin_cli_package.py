# -*- coding: utf-8 -*-
"""``xadmin-cli`` 独立可分发包守护：入口唯一性、wheel 内容与构建后可安装性。

守护面：

1. console script 唯一声明在 ``xadmin-cli``（``xadmin-devtools`` 不再重复声明同名入口）；
2. 薄入口把调用转发给 ``devtools.services.xadmin_cli.entrypoint:main``（行为同源）；
3. ``uv build --package xadmin-cli`` 产物只含 ``xadmin_cli`` 包本体与分发元数据，
   ``entry_points.txt`` 暴露 ``xadmin = xadmin_cli.entrypoint:main``，不携带宿主业务 app；
4. wheel 可离线安装到隔离 venv（生成 ``xadmin`` 脚本且入口可导入）。
"""

import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest
from xadmin_cli import entrypoint as cli_entrypoint

from devtools.services.xadmin_cli import entrypoint as devtools_entrypoint

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_MEMBER = REPO_ROOT / "packages" / "xadmin-cli"
CLI_PYPROJECT = CLI_MEMBER / "pyproject.toml"
DEVTOOLS_PYPROJECT = REPO_ROOT / "packages" / "xadmin-devtools" / "pyproject.toml"
EXPECTED_SCRIPT = "xadmin_cli.entrypoint:main"
HOST_PREFIXES = (
    "server/",
    "system/",
    "identity/",
    "file/",
    "audit/",
    "task/",
    "dataset/",
    "approval/",
    "ai/",
    "message/",
    "notifications/",
    "mfa/",
    "captcha/",
    "settings/",
    "integrations/",
    "devtools/",
    "common/",
    "open_platform/",
    "plugin_market/",
)


def _member_pyproject(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _uv() -> str:
    uv = shutil.which("uv")
    if not uv:
        pytest.skip("本机未安装 uv，跳过 xadmin-cli wheel 构建校验")
    return uv


def _offline_env() -> dict[str, str]:
    return {**os.environ, "UV_OFFLINE": "1"}


def test_console_script_declared_only_by_cli_package():
    cli_scripts = _member_pyproject(CLI_PYPROJECT)["project"].get("scripts", {})
    devtools_scripts = _member_pyproject(DEVTOOLS_PYPROJECT)["project"].get("scripts", {})

    assert cli_scripts == {"xadmin": EXPECTED_SCRIPT}, "xadmin console script 应由 xadmin-cli 唯一声明"
    assert "xadmin" not in devtools_scripts, "xadmin-devtools 不得重复声明同名 console script（会入口冲突）"


def test_cli_package_depends_on_devtools_workspace_member():
    project = _member_pyproject(CLI_PYPROJECT)["project"]
    assert project["name"] == "xadmin-cli"
    assert "xadmin-devtools>=1.0.0,<2" in project["dependencies"]
    wheel_packages = _member_pyproject(CLI_PYPROJECT)["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    assert wheel_packages == ["xadmin_cli"]


def test_thin_entrypoint_forwards_to_devtools_main(monkeypatch):
    seen: list[object] = []

    def _fake_main(argv=None):
        seen.append(argv)
        return 7

    monkeypatch.setattr(devtools_entrypoint, "main", _fake_main)

    assert cli_entrypoint.main(["package", "list", "--json"]) == 7
    assert seen == [["package", "list", "--json"]]


def test_entrypoint_module_imports_without_django_setup():
    """导入期只依赖标准库：无 Django 设置的裸 Python 进程也能导入入口模块。"""
    result = subprocess.run(
        [sys.executable, "-c", "from xadmin_cli.entrypoint import main; print(callable(main))"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"


@pytest.fixture(scope="module")
def built_wheel(tmp_path_factory) -> Path:
    uv = _uv()
    out_dir = tmp_path_factory.mktemp("xadmin-cli-dist")
    result = subprocess.run(
        [uv, "build", "--package", "xadmin-cli", "--out-dir", str(out_dir)],
        cwd=REPO_ROOT,
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert result.returncode == 0, f"uv build 失败：{result.stderr}"
    wheels = sorted(out_dir.glob("xadmin_cli-*-py3-none-any.whl"))
    assert wheels, f"未找到 xadmin-cli wheel：{list(out_dir.iterdir())}"
    return wheels[-1]


def test_wheel_is_lightweight_and_exposes_entry_point(built_wheel):
    with zipfile.ZipFile(built_wheel) as archive:
        names = archive.namelist()
        metadata_name = next(name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = archive.read(metadata_name).decode("utf-8")
        entry_points_name = next(name for name in names if name.endswith(".dist-info/entry_points.txt"))
        entry_points = archive.read(entry_points_name).decode("utf-8")

    assert "xadmin_cli/__init__.py" in names
    assert "xadmin_cli/entrypoint.py" in names
    assert not any(name.startswith(HOST_PREFIXES) for name in names), (
        f"xadmin-cli wheel 混入宿主业务 / 其它工作区成员内容：{names}"
    )
    assert re.search(r"^Name: xadmin-cli$", metadata, re.MULTILINE)
    assert re.search(r"^Version: 1\.0\.0$", metadata, re.MULTILINE)
    assert re.search(r"^Requires-Dist: xadmin-devtools<2,>=1\.0\.0$", metadata, re.MULTILINE)
    assert "[console_scripts]" in entry_points
    assert f"xadmin = {EXPECTED_SCRIPT}" in entry_points


def test_wheel_installs_into_isolated_venv_offline(built_wheel, tmp_path):
    uv = _uv()
    venv_dir = tmp_path / "venv"
    env = _offline_env()

    created = subprocess.run(
        [uv, "venv", "--python", sys.executable, str(venv_dir)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert created.returncode == 0, f"uv venv 失败：{created.stderr}"
    installed = subprocess.run(
        [uv, "pip", "install", "--python", str(venv_dir / "bin" / "python"), "--no-deps", str(built_wheel)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert installed.returncode == 0, f"uv pip install 失败：{installed.stderr}"

    script = venv_dir / "bin" / "xadmin"
    assert script.is_file(), "安装后未生成 xadmin console script"
    assert "from xadmin_cli.entrypoint import main" in script.read_text(encoding="utf-8")
    probe = subprocess.run(
        [
            str(venv_dir / "bin" / "python"),
            "-c",
            (
                "import importlib.metadata as m; from xadmin_cli.entrypoint import main; "
                "print('|'.join(f'{e.name}={e.value}' for e in m.distribution('xadmin-cli').entry_points)); "
                "assert callable(main)"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert probe.returncode == 0, probe.stderr
    assert f"xadmin={EXPECTED_SCRIPT}" in probe.stdout.strip().splitlines()[-1]


def test_cli_package_version_comes_from_distribution_metadata():
    import importlib.metadata
    import tomllib

    import xadmin_cli

    declared = tomllib.loads(CLI_PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    installed = importlib.metadata.version("xadmin-cli")
    assert declared == installed
    assert xadmin_cli.__version__ == installed
