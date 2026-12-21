#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""xadmin PyPI 分发包（devtools / cli / io 与官方 app 分发包）的统一发布入口。

子命令：version / meta / check / check-tag / check-config / build / publish / verify-publish。
- 真实上传必须 ``--upload``，要求 ``GITHUB_REF_TYPE=tag`` 且
  ``GITHUB_REF_NAME=<prefix><version>``；普通分支只能 dry-run（默认）；
- dry-run 不读取凭据；真实上传缺 ``XADMIN_PYPI_PUBLISH_URL`` 与凭据
  （``UV_PUBLISH_TOKEN`` 或 Basic Auth ``UV_PUBLISH_USERNAME`` + ``UV_PUBLISH_PASSWORD``）
  时 fail-fast，不静默跳过；``XADMIN_PYPI_PUBLISH_URL`` 可指向任意 PyPI 兼容索引，
  ``XADMIN_PYPI_CHECK_URL`` 可覆盖 ``--check-url``（默认同发布地址）；
- 上传前重新校验版本事实源与 wheel/sdist 内容，只上传当前版本的产物；
- ``verify-publish`` 在全新临时 venv 从目标索引安装刚发布版本并校验版本/入口；
- ``xadmin-common`` 使用 ``publish-kernel.yml`` + ``scripts/release_kernel.py``，
  本脚本只负责它的 tag 映射/门禁查询（``check-tag --package xadmin-common``）。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

from release_pypi_artifacts import (
    PACKAGE_SPECS,
    REPO_ROOT,
    PackageSpec,
    check_package_version,
    read_source_version,
    verify_artifacts,
)
from release_pypi_tags import (
    ENV_REF_NAME,
    ENV_REF_TYPE,
    TAG_PREFIXES,
    expected_tag,
    validate_release_tag,
)
from verify_pypi_publish import verify_package

ENV_PUBLISH_URL = "XADMIN_PYPI_PUBLISH_URL"
ENV_PUBLISH_TOKEN = "UV_PUBLISH_TOKEN"
ENV_PUBLISH_USERNAME = "UV_PUBLISH_USERNAME"
ENV_PUBLISH_PASSWORD = "UV_PUBLISH_PASSWORD"
ENV_CHECK_URL = "XADMIN_PYPI_CHECK_URL"


def _print_problems(problems: list[str]) -> None:
    for problem in problems:
        print(f"ERROR: {problem}")


def _publish_env() -> dict[str, str]:
    """清理空的 uv 发布凭据环境变量：GitHub Actions 会把未配置的 secret 置为空串，
    uv 同时收到 ``UV_PUBLISH_TOKEN`` 与空 ``UV_PUBLISH_USERNAME`` 会报参数冲突。"""
    env = os.environ.copy()
    for key in ("UV_PUBLISH_TOKEN", "UV_PUBLISH_USERNAME", "UV_PUBLISH_PASSWORD"):
        if key in env and not env[key].strip():
            env.pop(key)
    return env


def _run(command: list[str]) -> None:
    print("+", " ".join(command))
    result = subprocess.run(command, cwd=REPO_ROOT, check=False, env=_publish_env())
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_out_dir(path: Path) -> Path:
    return path if path.is_absolute() else REPO_ROOT / path


def get_spec(package: str) -> PackageSpec:
    spec = PACKAGE_SPECS.get(package)
    if spec is None:
        if package == "xadmin-common":
            raise SystemExit("xadmin-common 使用 scripts/release_kernel.py 与 publish-kernel.yml 发布")
        raise SystemExit(f"未知可分发的 PyPI 分发包：{package}")
    return spec


def validate_credentials(
    spec: PackageSpec,
    url: str,
    token: str,
    username: str = "",
    password: str = "",
) -> list[str]:
    problems: list[str] = []
    if not url.strip():
        problems.append(f"缺少 {spec.url_secret} secret（{spec.name} 上传端点）")
    has_basic = bool(username.strip() and password.strip())
    if not token.strip() and not has_basic:
        problems.append(
            f"缺少 {spec.token_secret} secret（{spec.name} 上传凭据；"
            f"Basic Auth 源需同时设置 {ENV_PUBLISH_USERNAME} + {ENV_PUBLISH_PASSWORD}）"
        )
    return problems


def _credential_kind(token: str, username: str, password: str) -> str:
    if token.strip():
        return "token"
    if username.strip() and password.strip():
        return "basic-auth"
    return "missing"


def _version_command(package: str) -> int:
    version, problems = read_source_version(package)
    if problems:
        _print_problems(problems)
        return 1
    print(version)
    return 0


def meta(package: str) -> int:
    version, problems = read_source_version(package)
    if problems:
        _print_problems(problems)
        return 1
    print(f"version={version}")
    print(f"tag={expected_tag(package, version)}")
    print(f"dist_name={package.replace('-', '_')}")
    return 0


def check_package(package: str) -> int:
    version, problems = read_source_version(package)
    if problems:
        _print_problems(problems)
        return 1
    print(f"{package} {version}：版本事实源一致，专属 tag={expected_tag(package, version)}")
    if package in PACKAGE_SPECS:
        print(f"  锁定依赖：{PACKAGE_SPECS[package].internal_requirement}")
    return 0


def check_tag(package: str, version: str | None, tag_prefix: str | None) -> int:
    resolved = version or ""
    if not resolved:
        resolved, problems = read_source_version(package)
        if problems:
            _print_problems(problems)
            return 1
    problems = validate_release_tag(
        package,
        resolved,
        os.environ.get(ENV_REF_TYPE, ""),
        os.environ.get(ENV_REF_NAME, ""),
        tag_prefix,
    )
    if problems:
        _print_problems(problems)
        return 1
    print(f"tag 门禁通过：{package} {resolved} -> {expected_tag(package, resolved, tag_prefix)}")
    return 0


def check_config(package: str, upload: bool) -> int:
    spec = get_spec(package)
    if not upload:
        print(f"dry-run：跳过 {spec.name} 发布凭据校验")
        return 0
    token = os.environ.get(ENV_PUBLISH_TOKEN, "")
    username = os.environ.get(ENV_PUBLISH_USERNAME, "")
    password = os.environ.get(ENV_PUBLISH_PASSWORD, "")
    problems = validate_credentials(spec, os.environ.get(ENV_PUBLISH_URL, ""), token, username, password)
    if problems:
        _print_problems(problems)
        return 1
    kind = _credential_kind(token, username, password)
    print(f"{spec.name} 发布凭据就绪：{spec.url_secret} / {spec.token_secret}（{kind}）")
    return 0


def build_package(package: str, out_dir: Path) -> int:
    spec = get_spec(package)
    version, problems = check_package_version(spec)
    if problems:
        _print_problems(problems)
        return 1
    _run(["uv", "build", "--package", spec.name, "--out-dir", str(out_dir)])
    artifacts, problems = verify_artifacts(out_dir, spec, version)
    if problems:
        _print_problems(problems)
        return 1
    for artifact in artifacts:
        print(f"已验证产物：{artifact.name} sha256={_sha256(artifact)}")
    return 0


def publish_package(package: str, out_dir: Path, tag_prefix: str | None, dry_run: bool) -> int:
    spec = get_spec(package)
    version, problems = check_package_version(spec)
    if problems:
        _print_problems(problems)
        return 1
    try:
        expected_tag(package, version, tag_prefix)
    except ValueError as exc:
        _print_problems([str(exc)])
        return 1
    url = os.environ.get(ENV_PUBLISH_URL, "")
    token = os.environ.get(ENV_PUBLISH_TOKEN, "")
    username = os.environ.get(ENV_PUBLISH_USERNAME, "")
    password = os.environ.get(ENV_PUBLISH_PASSWORD, "")
    if not dry_run:
        problems = validate_release_tag(
            package,
            version,
            os.environ.get(ENV_REF_TYPE, ""),
            os.environ.get(ENV_REF_NAME, ""),
            tag_prefix,
        )
        problems.extend(validate_credentials(spec, url, token, username, password))
    artifacts, artifact_problems = verify_artifacts(out_dir, spec, version)
    problems.extend(artifact_problems)
    if problems:
        _print_problems(problems)
        return 1
    if dry_run:
        print(f"dry-run 完成（未上传）：{package} {version}")
        for artifact in artifacts:
            print(f"  {artifact.name} sha256={_sha256(artifact)}")
        return 0
    check_url = os.environ.get(ENV_CHECK_URL, "").strip() or url
    _run(
        [
            "uv",
            "publish",
            *[str(path) for path in artifacts],
            "--publish-url",
            url,
            "--check-url",
            check_url,
        ]
    )
    print(f"已上传 {package} {version}：{', '.join(path.name for path in artifacts)}")
    return 0


def verify_published(package: str, version: str | None, index_url: str | None) -> int:
    spec = get_spec(package)
    resolved = version or ""
    if not resolved:
        resolved, problems = read_source_version(package)
        if problems:
            _print_problems(problems)
            return 1
    return verify_package(spec.name, resolved, index_url=index_url)


def _add_package_argument(command: argparse.ArgumentParser, choices: list[str]) -> None:
    command.add_argument("--package", required=True, choices=choices)


def _set_handler(command: argparse.ArgumentParser, handler) -> None:
    command.set_defaults(handler=handler)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="xadmin PyPI 分发包发布与 tag 门禁")
    commands = parser.add_subparsers(dest="command", required=True)
    all_packages = sorted(TAG_PREFIXES)
    distributable = sorted(PACKAGE_SPECS)
    for name in ("version", "meta", "check", "check-config"):
        command = commands.add_parser(name)
        _add_package_argument(command, all_packages)
        if name == "version":
            _set_handler(command, lambda args: _version_command(args.package))
        elif name == "meta":
            _set_handler(command, lambda args: meta(args.package))
        elif name == "check":
            _set_handler(command, lambda args: check_package(args.package))
        else:
            command.add_argument("--dry-run", action="store_true", dest="dry_run", default=True)
            command.add_argument("--upload", action="store_false", dest="dry_run")
            _set_handler(command, lambda args: check_config(args.package, upload=not args.dry_run))
    tag = commands.add_parser("check-tag")
    _add_package_argument(tag, all_packages)
    tag.add_argument("--version")
    tag.add_argument("--tag-prefix")
    _set_handler(tag, lambda args: check_tag(args.package, args.version, args.tag_prefix))
    build = commands.add_parser("build")
    _add_package_argument(build, distributable)
    build.add_argument("--out-dir", type=Path, default=Path("dist"))
    _set_handler(build, lambda args: build_package(args.package, _resolve_out_dir(args.out_dir)))
    publish = commands.add_parser("publish")
    _add_package_argument(publish, distributable)
    publish.add_argument("--out-dir", type=Path, default=Path("dist"))
    publish.add_argument("--tag-prefix")
    publish.add_argument("--dry-run", action="store_true", dest="dry_run", default=True)
    publish.add_argument("--upload", action="store_false", dest="dry_run")
    _set_handler(
        publish,
        lambda args: publish_package(args.package, _resolve_out_dir(args.out_dir), args.tag_prefix, args.dry_run),
    )
    verify = commands.add_parser("verify-publish")
    _add_package_argument(verify, distributable)
    verify.add_argument("--version")
    verify.add_argument("--index-url")
    _set_handler(verify, lambda args: verify_published(args.package, args.version, args.index_url))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    sys.exit(main())
