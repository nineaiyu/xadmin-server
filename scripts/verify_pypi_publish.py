#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""发布后核验：在全新临时 venv 从目标 PyPI 兼容索引精确安装刚发布的包。

口径：
- 索引地址优先取 ``--index-url`` / ``XADMIN_PYPI_INDEX_URL``，回退
  ``XADMIN_PYPI_PUBLISH_URL`` / ``XADMIN_COMMON_PUBLISH_URL``；公网上传端点
  （``upload.pypi.org/legacy/`` 或 ``*/legacy/``）自动换算为 simple 索引；
- 凭据沿用发布环境：``UV_PUBLISH_TOKEN``（映射为 ``__token__`` 密码）或
  ``UV_PUBLISH_USERNAME`` + ``UV_PUBLISH_PASSWORD``（Basic Auth 源）；
- 凭据只写入权限 600 的临时 netrc 文件并经 ``NETRC`` 环境变量传给 pip，
  不出现在命令行参数与日志输出中；安装输出统一按凭据值脱敏；
- 断言已安装分发版本等于目标版本、导入包可 import、console entry point
  存在且 ``--help`` 可执行；不依赖当前工作区的源码（清理 PYTHONPATH 并隔离 cwd）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from release_pypi_artifacts import PACKAGE_SPECS, read_source_version

ENV_INDEX_URL = "XADMIN_PYPI_INDEX_URL"
ENV_PUBLISH_URL = "XADMIN_PYPI_PUBLISH_URL"
ENV_KERNEL_PUBLISH_URL = "XADMIN_COMMON_PUBLISH_URL"
ENV_PUBLISH_TOKEN = "UV_PUBLISH_TOKEN"
ENV_PUBLISH_USERNAME = "UV_PUBLISH_USERNAME"
ENV_PUBLISH_PASSWORD = "UV_PUBLISH_PASSWORD"
PUBLIC_PYPI_INDEX = "https://pypi.org/simple/"
KERNEL_PACKAGE = "xadmin-common"
KERNEL_IMPORT_PACKAGE = "common"

CommandRunner = Callable[[list[str], dict[str, str], Path], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class PublishCredentials:
    username: str = ""
    password: str = ""
    kind: str = "anonymous"

    @property
    def secrets(self) -> tuple[str, ...]:
        return (self.password,) if self.password else ()


def _normalize_index_url(url: str) -> str:
    url = url.strip()
    parsed = urllib.parse.urlsplit(url)
    if not parsed.scheme or not parsed.netloc:
        return url
    host = (parsed.hostname or "").lower()
    if host == "upload.pypi.org":
        return PUBLIC_PYPI_INDEX
    path = parsed.path or "/"
    stripped = path.rstrip("/")
    if stripped == "/legacy" or stripped.endswith("/legacy"):
        stripped = stripped[: -len("/legacy")] if stripped.endswith("/legacy") else stripped
        path = f"{stripped}/simple/" if stripped else "/simple/"
    elif not path.endswith("/"):
        path = f"{path}/"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def resolve_index_url(explicit: str | None = None, environ: dict[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    candidates = [explicit, env.get(ENV_INDEX_URL), env.get(ENV_PUBLISH_URL), env.get(ENV_KERNEL_PUBLISH_URL)]
    raw = next((value.strip() for value in candidates if value and value.strip()), "")
    return _normalize_index_url(raw) if raw else ""


def resolve_credentials(environ: dict[str, str] | None = None) -> tuple[PublishCredentials, list[str]]:
    env = os.environ if environ is None else environ
    username = env.get(ENV_PUBLISH_USERNAME, "").strip()
    password = env.get(ENV_PUBLISH_PASSWORD, "").strip()
    token = env.get(ENV_PUBLISH_TOKEN, "").strip()
    if username and password:
        return PublishCredentials(username, password, "basic"), []
    if username or password:
        return PublishCredentials(), [f"Basic Auth 需同时设置 {ENV_PUBLISH_USERNAME} 与 {ENV_PUBLISH_PASSWORD}"]
    if token:
        return PublishCredentials("__token__", token, "token"), []
    return PublishCredentials(), []


def sanitize_url(url: str) -> str:
    """日志展示用：去掉 URL 中的用户信息。"""
    parsed = urllib.parse.urlsplit(url)
    if parsed.username is None and parsed.password is None:
        return url
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return urllib.parse.urlunsplit((parsed.scheme, host, parsed.path, parsed.query, ""))


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    redacted = text
    for secret in sorted(secrets, key=len, reverse=True):
        if not secret:
            continue
        for variant in (secret, urllib.parse.quote(secret, safe="")):
            if variant:
                redacted = redacted.replace(variant, "***")
    return redacted


def _netrc_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def write_netrc(directory: Path, index_url: str, credentials: PublishCredentials) -> Path | None:
    if credentials.kind == "anonymous":
        return None
    host = urllib.parse.urlsplit(index_url).hostname
    if not host:
        raise ValueError(f"索引地址缺少主机名：{sanitize_url(index_url)}")
    path = directory / ".netrc"
    content = (
        f"machine {host}\nlogin {_netrc_quote(credentials.username)}\npassword {_netrc_quote(credentials.password)}\n"
    )
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _build_env(netrc_path: Path | None) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "PIP_FIND_LINKS",
        "PIP_CONFIG_FILE",
        "NETRC",
        "PYTHONPATH",
    ):
        env.pop(key, None)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"
    env["PIP_CONFIG_FILE"] = os.devnull
    env["PYTHONNOUSERSITE"] = "1"
    if netrc_path is not None:
        env["NETRC"] = str(netrc_path)
    return env


def _venv_python(venv_dir: Path) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _venv_script(venv_dir: Path, name: str) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / f"{name}.exe"
    return venv_dir / "bin" / name


def _default_runner(cmd: list[str], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, cwd=str(cwd), capture_output=True, text=True, check=False)


def _print_output(result: subprocess.CompletedProcess[str], secrets: tuple[str, ...]) -> None:
    merged = "\n".join(part for part in (result.stdout, result.stderr) if part and part.strip())
    if merged.strip():
        print(_redact(merged.rstrip(), secrets))


def _inspect_command(python: Path, dist_name: str, import_packages: tuple[str, ...]) -> list[str]:
    code = (
        "import importlib, importlib.metadata, json, sys\n"
        "dist_name, modules = sys.argv[1], sys.argv[2:]\n"
        "imported = []\n"
        "for module in modules:\n"
        "    importlib.import_module(module)\n"
        "    imported.append(module)\n"
        "print(json.dumps({'version': importlib.metadata.version(dist_name), 'imports': imported}))\n"
    )
    return [str(python), "-c", code, dist_name, *import_packages]


def _package_targets(package: str) -> tuple[tuple[str, ...], str] | None:
    if package == KERNEL_PACKAGE:
        return (KERNEL_IMPORT_PACKAGE,), ""
    spec = PACKAGE_SPECS.get(package)
    if spec is None:
        return None
    return spec.packages, spec.entry_point


def _entry_point_script(entry_point: str) -> str:
    return entry_point.split("=", 1)[0].strip()


def verify_package(
    package: str,
    version: str,
    *,
    index_url: str | None = None,
    environ: dict[str, str] | None = None,
    runner: CommandRunner | None = None,
) -> int:
    """在全新临时 venv 安装 ``package==version`` 并核验版本 / 导入 / 入口。"""
    targets = _package_targets(package)
    if targets is None:
        print(f"ERROR: 未知可分发的 PyPI 分发包：{package}")
        return 1
    import_packages, entry_point = targets
    resolved_index = resolve_index_url(index_url, environ)
    if not resolved_index:
        print(
            f"ERROR: 缺少核验索引地址：请设置 {ENV_INDEX_URL} / {ENV_PUBLISH_URL} / "
            f"{ENV_KERNEL_PUBLISH_URL} 或传入 --index-url"
        )
        return 1
    credentials, problems = resolve_credentials(environ)
    if problems:
        for problem in problems:
            print(f"ERROR: {problem}")
        return 1
    secrets = credentials.secrets
    run = runner or _default_runner
    display_index = sanitize_url(resolved_index)
    print(f"发布后核验：{package} {version} ← {display_index}（凭据：{credentials.kind}）")
    with tempfile.TemporaryDirectory(prefix="xadmin-verify-publish-") as tmp:
        workdir = Path(tmp)
        venv_dir = workdir / "venv"
        create = run([sys.executable, "-m", "venv", str(venv_dir)], _build_env(None), workdir)
        if create.returncode != 0:
            print("ERROR: 创建临时 venv 失败")
            _print_output(create, secrets)
            return 1
        python = _venv_python(venv_dir)
        if not python.exists():
            print(f"ERROR: 临时 venv 缺少解释器：{python}")
            return 1
        try:
            netrc_path = write_netrc(workdir, resolved_index, credentials)
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        env = _build_env(netrc_path)
        install_cmd = [
            str(python),
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            "--index-url",
            resolved_index,
            f"{package}=={version}",
        ]
        install = run(install_cmd, env, workdir)
        _print_output(install, secrets)
        if install.returncode != 0:
            print(f"ERROR: 从 {display_index} 安装 {package}=={version} 失败")
            return 1
        inspect = run(_inspect_command(python, package, import_packages), env, workdir)
        if inspect.returncode != 0:
            print("ERROR: 临时 venv 内版本 / 导入校验失败")
            _print_output(inspect, secrets)
            return 1
        try:
            payload = json.loads(inspect.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError) as exc:
            print(f"ERROR: 无法解析安装校验结果：{exc}")
            _print_output(inspect, secrets)
            return 1
        installed_version = str(payload.get("version", ""))
        if installed_version != version:
            print(f"ERROR: 已安装版本 {installed_version or '<空>'} 与目标版本 {version} 不一致")
            return 1
        if len(payload.get("imports", [])) != len(import_packages):
            print(f"ERROR: 导入断言不完整：期望 {list(import_packages)}，实际 {payload.get('imports')}")
            return 1
        if entry_point:
            script_name = _entry_point_script(entry_point)
            script = _venv_script(venv_dir, script_name)
            if not script.exists():
                print(f"ERROR: 缺少 console entry point 脚本：{script_name}")
                return 1
            help_run = run([str(script), "--help"], env, workdir)
            if help_run.returncode != 0:
                print(f"ERROR: 入口 {script_name} --help 执行失败")
                _print_output(help_run, secrets)
                return 1
    entry_note = f"；入口 {entry_point.split('=', 1)[0].strip()} --help 通过" if entry_point else ""
    print(f"发布后核验通过：{package} {version}（索引 {display_index}；导入 {', '.join(import_packages)}{entry_note}）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="发布后干净 venv 安装核验（PyPI 兼容索引）")
    parser.add_argument("--package", required=True, choices=sorted([*PACKAGE_SPECS, KERNEL_PACKAGE]))
    parser.add_argument("--version", help="目标版本（默认读取源码版本事实源）")
    parser.add_argument("--index-url", help="目标 simple 索引（默认取发布地址环境变量并换算）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    version = args.version
    if not version:
        version, problems = read_source_version(args.package)
        if problems:
            for problem in problems:
                print(f"ERROR: {problem}")
            return 1
    return verify_package(args.package, version, index_url=args.index_url)


if __name__ == "__main__":
    sys.exit(main())
