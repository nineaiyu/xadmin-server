#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""xadmin PyPI 分发包的版本事实源校验与构建产物校验。

覆盖 ``xadmin-devtools`` / ``xadmin-cli`` / ``xadmin-io`` 与官方 app 分发包
（``xadmin-demo`` / ``xadmin-chat`` / ``xadmin-dataset`` / ``xadmin-ai`` /
``xadmin-approval`` / ``xadmin-auth-extras`` / ``xadmin-open-platform`` /
``xadmin-integrations`` / ``xadmin-demo-seed`` / ``xadmin-market`` /
``xadmin-ldap`` / ``xadmin-ops`` / ``xadmin-datamask``）：
- pyproject 静态版本必须与包内版本事实源一致；
- 内部依赖必须带上下界，并与 wheel/sdist 中声明的区间一致；
- 只接受当前版本的 wheel/sdist，拒绝旧版本、错包或混入非本包内容的产物。
"""

from __future__ import annotations

import json
import re
import tarfile
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path

from release_pypi_tags import read_common_version

REPO_ROOT = Path(__file__).resolve().parent.parent
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[.-][0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class PackageSpec:
    name: str
    member_dir: str
    import_package: str
    version_source: str
    version_kind: str
    required_members: tuple[str, ...]
    internal_requirement: str
    url_secret: str
    token_secret: str
    entry_point: str = ""
    #: 单分发包含多个导入包时列出全部（如 xadmin-auth-extras: mfa + captcha）；
    #: 留空时回退 ``(import_package,)``。
    import_packages: tuple[str, ...] = ()

    @property
    def packages(self) -> tuple[str, ...]:
        return self.import_packages or (self.import_package,)


def _official_app(
    name: str,
    import_package: str,
    required_members: tuple[str, ...],
    *,
    import_packages: tuple[str, ...] = (),
) -> PackageSpec:
    """官方 app 工作区成员的发布规格（版本事实源对齐各 app 的 xadmin.json）。"""
    return PackageSpec(
        name=name,
        member_dir=f"packages/{name}",
        import_package=import_package,
        version_source=f"{import_package}/xadmin.json",
        version_kind="xadmin_json",
        required_members=required_members,
        internal_requirement="xadmin-common>=0.3.0,<1",
        url_secret="XADMIN_OFFICIAL_PUBLISH_URL",
        token_secret="XADMIN_OFFICIAL_PUBLISH_TOKEN",
        import_packages=import_packages,
    )


PACKAGE_SPECS = {
    "xadmin-devtools": PackageSpec(
        name="xadmin-devtools",
        member_dir="packages/xadmin-devtools",
        import_package="devtools",
        version_source="devtools/xadmin.json",
        version_kind="xadmin_json",
        required_members=(
            "devtools/__init__.py",
            "devtools/apps.py",
            "devtools/xadmin.json",
            "devtools/management/commands/generate_crud.py",
            "devtools/services/xadmin_cli/entrypoint.py",
        ),
        internal_requirement="xadmin-common>=0.3.0,<1",
        url_secret="XADMIN_DEVTOOLS_PUBLISH_URL",
        token_secret="XADMIN_DEVTOOLS_PUBLISH_TOKEN",
    ),
    "xadmin-cli": PackageSpec(
        name="xadmin-cli",
        member_dir="packages/xadmin-cli",
        import_package="xadmin_cli",
        version_source="xadmin_cli/__init__.py",
        version_kind="__version__",
        required_members=(
            "xadmin_cli/__init__.py",
            "xadmin_cli/__main__.py",
            "xadmin_cli/entrypoint.py",
            "xadmin_cli/minimal_settings.py",
        ),
        internal_requirement="xadmin-devtools>=1.0.0,<2",
        url_secret="XADMIN_CLI_PUBLISH_URL",
        token_secret="XADMIN_CLI_PUBLISH_TOKEN",
        entry_point="xadmin = xadmin_cli.entrypoint:main",
    ),
    "xadmin-io": PackageSpec(
        name="xadmin-io",
        member_dir="packages/xadmin-io",
        import_package="xadmin_io",
        version_source="xadmin_io/__init__.py",
        version_kind="__version__",
        required_members=("xadmin_io/__init__.py",),
        internal_requirement="xadmin-cli>=1.0.0,<2",
        url_secret="XADMIN_IO_PUBLISH_URL",
        token_secret="XADMIN_IO_PUBLISH_TOKEN",
    ),
    "xadmin-demo": _official_app(
        "xadmin-demo",
        "demo",
        (
            "demo/__init__.py",
            "demo/apps.py",
            "demo/xadmin.json",
            "demo/models.py",
            "demo/tasks.py",
        ),
    ),
    "xadmin-chat": _official_app(
        "xadmin-chat",
        "message",
        (
            "message/__init__.py",
            "message/apps.py",
            "message/xadmin.json",
            "message/models.py",
        ),
    ),
    "xadmin-dataset": _official_app(
        "xadmin-dataset",
        "dataset",
        (
            "dataset/__init__.py",
            "dataset/apps.py",
            "dataset/xadmin.json",
            "dataset/models/__init__.py",
        ),
    ),
    "xadmin-ai": _official_app(
        "xadmin-ai",
        "ai",
        (
            "ai/__init__.py",
            "ai/apps.py",
            "ai/xadmin.json",
            "ai/contracts.py",
        ),
    ),
    "xadmin-approval": _official_app(
        "xadmin-approval",
        "approval",
        (
            "approval/__init__.py",
            "approval/apps.py",
            "approval/xadmin.json",
            "approval/contracts.py",
        ),
    ),
    "xadmin-auth-extras": _official_app(
        "xadmin-auth-extras",
        "mfa",
        (
            "mfa/__init__.py",
            "mfa/apps.py",
            "mfa/xadmin.json",
            "captcha/__init__.py",
            "captcha/apps.py",
            "captcha/xadmin.json",
        ),
        import_packages=("mfa", "captcha"),
    ),
    "xadmin-open-platform": _official_app(
        "xadmin-open-platform",
        "open_platform",
        (
            "open_platform/__init__.py",
            "open_platform/apps.py",
            "open_platform/xadmin.json",
            "open_platform/contracts.py",
        ),
    ),
    "xadmin-integrations": _official_app(
        "xadmin-integrations",
        "integrations",
        (
            "integrations/__init__.py",
            "integrations/apps.py",
            "integrations/xadmin.json",
            "integrations/contracts.py",
        ),
    ),
    "xadmin-demo-seed": _official_app(
        "xadmin-demo-seed",
        "demo_seed",
        (
            "demo_seed/__init__.py",
            "demo_seed/apps.py",
            "demo_seed/xadmin.json",
            "demo_seed/management/commands/seed_demo_admin.py",
        ),
    ),
    "xadmin-market": _official_app(
        "xadmin-market",
        "plugin_market",
        (
            "plugin_market/__init__.py",
            "plugin_market/apps.py",
            "plugin_market/xadmin.json",
            "plugin_market/models.py",
        ),
    ),
    "xadmin-ldap": _official_app(
        "xadmin-ldap",
        "ldap",
        (
            "ldap/__init__.py",
            "ldap/apps.py",
            "ldap/xadmin.json",
            "ldap/auth.py",
        ),
    ),
    "xadmin-ops": _official_app(
        "xadmin-ops",
        "ops_monitor",
        (
            "ops_monitor/__init__.py",
            "ops_monitor/apps.py",
            "ops_monitor/xadmin.json",
            "ops_monitor/views.py",
        ),
    ),
    "xadmin-datamask": _official_app(
        "xadmin-datamask",
        "datamask",
        (
            "datamask/__init__.py",
            "datamask/apps.py",
            "datamask/xadmin.json",
            "datamask/views.py",
        ),
    ),
}


def _load_pyproject(spec: PackageSpec) -> dict:
    path = REPO_ROOT / spec.member_dir / "pyproject.toml"
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _source_version(spec: PackageSpec) -> str:
    path = REPO_ROOT / spec.member_dir / spec.version_source
    text = path.read_text(encoding="utf-8")
    if spec.version_kind == "xadmin_json":
        version = str(json.loads(text).get("version", "")).strip()
    else:
        match = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.MULTILINE)
        version = match.group(1) if match else ""
    if not version:
        raise ValueError(f"无法从 {path} 读取版本")
    return version


def requirement_parts(requirement: str) -> tuple[str, set[str]]:
    match = re.match(r"^\s*([A-Za-z0-9._-]+)\s*(.*)$", requirement)
    if not match:
        return "", set()
    name, raw = match.group(1), match.group(2)
    return name, {part.strip() for part in raw.split(",") if part.strip()}


def _dependency_problems(project: dict, spec: PackageSpec) -> list[str]:
    dependencies = project.get("dependencies", [])
    if spec.internal_requirement in dependencies:
        return []
    expected_name, expected_spec = requirement_parts(spec.internal_requirement)
    for dependency in dependencies:
        name, specifiers = requirement_parts(str(dependency))
        if name == expected_name and specifiers == expected_spec:
            return []
    return [f"pyproject [project].dependencies 必须声明 {spec.internal_requirement}"]


def _wheel_package_problems(data: dict, spec: PackageSpec) -> list[str]:
    tool = data.get("tool", {})
    packages = tool.get("hatch", {}).get("build", {}).get("targets", {}).get("wheel", {}).get("packages")
    expected = list(spec.packages)
    if packages != expected:
        return [f"{spec.member_dir}/pyproject.toml wheel packages 应为 {expected}，实际 {packages}"]
    return []


def check_package_version(spec: PackageSpec) -> tuple[str, list[str]]:
    """校验 pyproject 静态版本与包内版本事实源，并核对内部依赖区间。"""
    problems: list[str] = []
    try:
        data = _load_pyproject(spec)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return "", [f"无法读取 {spec.member_dir}/pyproject.toml：{exc}"]
    project = data.get("project", {})
    version = str(project.get("version", "")).strip()
    if project.get("name") != spec.name:
        problems.append(f"{spec.member_dir}/pyproject.toml project.name 应为 {spec.name}")
    if not version:
        problems.append(f"{spec.member_dir}/pyproject.toml 缺少静态 project.version")
    elif not SEMVER_RE.match(version):
        problems.append(f"{spec.member_dir}/pyproject.toml project.version 不是 X.Y.Z：{version}")
    try:
        source_version = _source_version(spec)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        problems.append(str(exc))
    else:
        if version and source_version != version:
            problems.append(
                f"版本事实源不一致：{spec.member_dir}/pyproject.toml={version}，{spec.version_source}={source_version}"
            )
    if spec.version_kind == "xadmin_json":
        for package in spec.packages:
            relative = f"{package}/xadmin.json"
            if relative == spec.version_source:
                continue
            path = REPO_ROOT / spec.member_dir / relative
            if not path.is_file():
                problems.append(f"缺少清单版本事实源：{spec.member_dir}/{relative}")
                continue
            try:
                package_version = str(json.loads(path.read_text(encoding="utf-8")).get("version", "")).strip()
            except (OSError, json.JSONDecodeError) as exc:
                problems.append(f"无法读取 {path}：{exc}")
                continue
            if version and package_version != version:
                problems.append(
                    f"版本事实源不一致：{spec.member_dir}/pyproject.toml={version}，{spec.member_dir}/{relative}={package_version}"
                )
    problems.extend(_dependency_problems(project, spec))
    problems.extend(_wheel_package_problems(data, spec))
    return version, problems


def read_source_version(package: str) -> tuple[str, list[str]]:
    """读取包版本；xadmin-common 为动态版本，仅用于 tag/meta 校验。"""
    if package == "xadmin-common":
        try:
            return read_common_version(REPO_ROOT), []
        except (OSError, ValueError) as exc:
            return "", [str(exc)]
    spec = PACKAGE_SPECS.get(package)
    if spec is None:
        return "", [f"未知 PyPI 分发包：{package}"]
    return check_package_version(spec)


def _wheel_metadata_problems(metadata: str, spec: PackageSpec) -> list[str]:
    problems: list[str] = []
    if not re.search(rf"^Name: {re.escape(spec.name)}$", metadata, re.MULTILINE):
        problems.append(f"wheel METADATA Name 不是 {spec.name}")
    expected_name, expected_spec = requirement_parts(spec.internal_requirement)
    for line in metadata.splitlines():
        if line.startswith("Requires-Dist: "):
            name, specifiers = requirement_parts(line[len("Requires-Dist: ") :])
            if name == expected_name and specifiers == expected_spec:
                return problems
    problems.append(f"wheel Requires-Dist 缺少锁定依赖 {spec.internal_requirement}")
    return problems


def verify_wheel(wheel: Path, spec: PackageSpec, version: str) -> list[str]:
    """校验 wheel 的文件名版本、METADATA、锁定依赖、入口点与文件清单。"""
    problems: list[str] = []
    expected_info = f"{spec.name.replace('-', '_')}-{version}.dist-info"
    try:
        archive = zipfile.ZipFile(wheel)
    except (OSError, zipfile.BadZipFile) as exc:
        return [f"无法读取 wheel {wheel.name}：{exc}"]
    with archive:
        names = set(archive.namelist())
        metadata_name = f"{expected_info}/METADATA"
        if metadata_name not in names:
            return [f"wheel 缺少 {metadata_name}"]
        metadata = archive.read(metadata_name).decode("utf-8", errors="replace")
        if not re.search(rf"^Version: {re.escape(version)}$", metadata, re.MULTILINE):
            problems.append(f"wheel METADATA Version 不是 {version}")
        problems.extend(_wheel_metadata_problems(metadata, spec))
        for member in spec.required_members:
            if member not in names:
                problems.append(f"wheel 缺少 {member}")
        if spec.entry_point:
            entry_name = f"{expected_info}/entry_points.txt"
            entry_text = archive.read(entry_name).decode("utf-8", errors="replace") if entry_name in names else ""
            if spec.entry_point not in entry_text:
                problems.append(f"wheel 缺少入口声明 {spec.entry_point}")
        allowed_roots = {*spec.packages, expected_info}
        bad_roots = sorted({name.split("/", 1)[0] for name in names if name.split("/", 1)[0] not in allowed_roots})
        for root in bad_roots:
            problems.append(f"wheel 混入非本包内容：{root}/")
    return problems


def _normalize_tar_name(name: str) -> str:
    return name[2:] if name.startswith("./") else name


def verify_sdist(sdist: Path, spec: PackageSpec, version: str) -> list[str]:
    """校验 sdist 顶层结构、内嵌 pyproject 版本与锁定依赖。"""
    problems: list[str] = []
    root = f"{spec.name.replace('-', '_')}-{version}"
    try:
        archive = tarfile.open(sdist, "r:gz")
    except (OSError, tarfile.TarError) as exc:
        return [f"无法读取 sdist {sdist.name}：{exc}"]
    with archive:
        names = {_normalize_tar_name(name) for name in archive.getnames()}
        bad_roots = sorted({name.split("/", 1)[0] for name in names if name and name.split("/", 1)[0] != root})
        for bad_root in bad_roots:
            problems.append(f"sdist 顶层条目异常：{bad_root}")
        package_inits = tuple(f"{package}/__init__.py" for package in spec.packages)
        for member in ("pyproject.toml", *package_inits, *spec.required_members):
            if f"{root}/{member}" not in names:
                problems.append(f"sdist 缺少 {root}/{member}")
        try:
            raw = archive.extractfile(f"{root}/pyproject.toml")
            data = tomllib.loads(raw.read().decode("utf-8")) if raw is not None else {}
        except (KeyError, OSError, tomllib.TOMLDecodeError) as exc:
            problems.append(f"sdist 内嵌 pyproject.toml 无法解析：{exc}")
        else:
            project = data.get("project", {})
            if str(project.get("version", "")) != version:
                problems.append(f"sdist pyproject.toml 版本不是 {version}")
            problems.extend(_dependency_problems(project, spec))
    return problems


def select_artifacts(out_dir: Path, spec: PackageSpec, version: str) -> tuple[list[Path], list[Path], list[str]]:
    """只选当前版本的 wheel/sdist；旧版本或重复产物直接报错，避免错包上传。"""
    if not out_dir.is_dir():
        return [], [], [f"产物目录不存在：{out_dir}"]
    stem = spec.name.replace("-", "_")
    wheels = sorted(out_dir.glob(f"{stem}-*.whl"))
    sdists = sorted(out_dir.glob(f"{stem}-*.tar.gz"))
    expected_wheels = [path for path in wheels if path.name.startswith(f"{stem}-{version}-")]
    expected_sdists = [path for path in sdists if path.name == f"{stem}-{version}.tar.gz"]
    problems: list[str] = []
    if len(expected_wheels) != 1:
        problems.append(f"需要且只能有 1 个 {stem}-{version}-*.whl（当前 {[p.name for p in expected_wheels]}）")
    if len(expected_sdists) != 1:
        problems.append(f"需要且只能有 1 个 {stem}-{version}.tar.gz（当前 {[p.name for p in expected_sdists]}）")
    expected_names = {path.name for path in (*expected_wheels, *expected_sdists)}
    stale = sorted(path.name for path in (*wheels, *sdists) if path.name not in expected_names)
    if stale:
        problems.append(f"产物目录含非当前版本 {version} 的产物（请清理后重构建）：{stale}")
    return expected_wheels, expected_sdists, problems


def verify_artifacts(out_dir: Path, spec: PackageSpec, version: str) -> tuple[list[Path], list[str]]:
    wheels, sdists, problems = select_artifacts(out_dir, spec, version)
    if not problems:
        for wheel in wheels:
            problems.extend(verify_wheel(wheel, spec, version))
        for sdist in sdists:
            problems.extend(verify_sdist(sdist, spec, version))
    return [*wheels, *sdists], problems
