#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""依赖清单三方一致性守护（pyproject + uv.lock + requirements 产物）。

事实源：``pyproject.toml``（运行依赖 [project].dependencies / 开发依赖 [dependency-groups].dev；
        框架内核 ``xadmin-common`` 为工作区成员，其依赖声明在 packages/xadmin-common/pyproject.toml）
产物：``requirements.txt`` / ``requirements-dev.txt``（``uv export`` 输出，**勿手工编辑**）
锁：``uv.lock``

守护面（纯解析，不依赖 uv 二进制与网络）：
1. 产物每行必须是 ``name[extras]==version[ ; marker]`` 形态（防手写非法行）；
2. 产物包集合与版本必须与 uv.lock 完全一致（含由 lock 计算的依赖闭包：防手加 / 手删 / 手改版本）；
   工作区成员以路径形态存在、经 ``--no-emit-workspace`` 从产物剔除，比对时排除；
3. pyproject 的直接依赖必须已导出到对应产物（防改 pyproject 忘导出）；
4. 本机存在 uv（>= 0.12）时，产物必须与 ``uv export --frozen`` 逐行一致（防手改，离线可跑）；
5. 工作区骨架（框架内核独立分发包）：成员锁定为 editable 本地源、wheel 只收 common 包本体、
   内核依赖全部落在运行产物中。
"""

import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = REPO_ROOT / "pyproject.toml"
LOCK_FILE = REPO_ROOT / "uv.lock"
RUNTIME_REQUIREMENTS = REPO_ROOT / "requirements.txt"
DEV_REQUIREMENTS = REPO_ROOT / "requirements-dev.txt"

# 产物行形态：包名（可带 extras）== 版本（可带平台 marker）
_REQUIREMENT_RE = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?P<extras>\[[^\]]*\])?==(?P<version>[^;]+)(?P<marker>;.*)?$"
)
# PEP 503 名称规范化
_NORMALIZE_RE = re.compile(r"[-_.]+")
# 导出流程固定的 uv 参数（与 pyproject.toml 头部注释、uv.lock revision 对齐）
# --no-emit-workspace：工作区成员（框架内核 xadmin-common）以路径形态存在，
# 导出的 requirements 只服务 pip 安装（容器 / 离线 / 安全扫描），路径依赖无法 pip 安装故剔除
_EXPORT_ARGS = ("--no-hashes", "--no-emit-project", "--no-emit-workspace", "--no-annotate")
_MIN_UV = (0, 12)

# 工作区成员（分发名 → 项目目录，相对仓库根）：框架内核 + 官方 app
WORKSPACE_MEMBERS = {
    "xadmin-common": "packages/xadmin-common",
    "xadmin-demo": "packages/xadmin-demo",
    "xadmin-devtools": "packages/xadmin-devtools",
    "xadmin-cli": "packages/xadmin-cli",
    "xadmin-io": "packages/xadmin-io",
    "xadmin-chat": "packages/xadmin-chat",
    "xadmin-dataset": "packages/xadmin-dataset",
    "xadmin-ai": "packages/xadmin-ai",
    "xadmin-approval": "packages/xadmin-approval",
    "xadmin-auth-extras": "packages/xadmin-auth-extras",
    "xadmin-open-platform": "packages/xadmin-open-platform",
    "xadmin-integrations": "packages/xadmin-integrations",
    "xadmin-demo-seed": "packages/xadmin-demo-seed",
    "xadmin-market": "packages/xadmin-market",
    "xadmin-ldap": "packages/xadmin-ldap",
    "xadmin-ops": "packages/xadmin-ops",
    "xadmin-datamask": "packages/xadmin-datamask",
}
#: 不随宿主根项目安装的工作区成员（分发元包等）：仍守护锁 / 元数据 / 依赖，但不进根 dependencies。
ROOT_INSTALL_EXEMPT_MEMBERS = {
    "xadmin-io": (
        "PyPI 命名空间元包（仅依赖 xadmin-cli，供 `pip install xadmin-io` 使用）；"
        "宿主根项目已直接依赖 xadmin-cli，不装配元包"
    ),
}
# 内核成员：动态版本（版本事实源在 common/__init__.py），与静态版本的官方 app 成员区分
KERNEL_MEMBER = "xadmin-common"
# 各成员 wheel 须只收自身导入包（包目录名 = 导入名）
EXPECTED_WHEEL_PACKAGES = {
    "xadmin-common": ["common", "xadmin"],
    "xadmin-demo": ["demo"],
    "xadmin-devtools": ["devtools"],
    "xadmin-cli": ["xadmin_cli"],
    "xadmin-io": ["xadmin_io"],
    "xadmin-chat": ["message"],
    "xadmin-dataset": ["dataset"],
    "xadmin-ai": ["ai"],
    "xadmin-approval": ["approval"],
    "xadmin-auth-extras": ["mfa", "captcha"],
    "xadmin-open-platform": ["open_platform"],
    "xadmin-integrations": ["integrations"],
    "xadmin-demo-seed": ["demo_seed"],
    "xadmin-market": ["plugin_market"],
    "xadmin-ldap": ["ldap"],
    "xadmin-ops": ["ops_monitor"],
    "xadmin-datamask": ["datamask"],
}


def normalize(name: str) -> str:
    return _NORMALIZE_RE.sub("-", name).strip().lower()


def parse_requirements(path: Path) -> dict[str, set[str]]:
    """解析 requirements 产物为 ``包名 → 版本集合``（同名多版本分叉时保留集合）。"""
    parsed: dict[str, set[str]] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-"):  # 允许 --index-url 等 pip 选项行（当前导出不含）
            continue
        matched = _REQUIREMENT_RE.match(line)
        assert matched, f"{path.name} 存在非 uv 产物形态的行（请勿手工编辑）：{raw!r}"
        parsed.setdefault(normalize(matched.group("name")), set()).add(matched.group("version").strip())
    return parsed


def load_lock() -> list[dict]:
    return tomllib.loads(LOCK_FILE.read_text(encoding="utf-8"))["package"]


def _index_by_name(packages: list[dict]) -> dict[str, list[dict]]:
    indexed: dict[str, list[dict]] = {}
    for pkg in packages:
        indexed.setdefault(normalize(pkg["name"]), []).append(pkg)
    return indexed


def _edges(pkg: dict, extras: frozenset[str]) -> list[tuple[str, frozenset[str]]]:
    """包节点的依赖边（普通依赖 + 被启用 extra 的依赖）。"""
    edges = [(normalize(dep["name"]), frozenset(dep.get("extra", ()))) for dep in pkg.get("dependencies", [])]
    optionals = pkg.get("optional-dependencies", {})
    for extra in extras:
        edges.extend((normalize(dep["name"]), frozenset(dep.get("extra", ()))) for dep in optionals.get(extra, ()))
    return edges


def dependency_closure(packages: list[dict], roots: list[tuple[str, tuple]]) -> set[str]:
    """由 roots 出发沿 uv.lock 依赖图计算闭包包名集合（平台 marker 统一纳入，与导出产物口径一致）。"""
    indexed = _index_by_name(packages)
    seen: set[tuple[str, frozenset[str]]] = set()
    names: set[str] = set()
    queue: list[tuple[str, frozenset[str]]] = [(normalize(name), frozenset(extras)) for name, extras in roots]
    while queue:
        name, extras = queue.pop()
        if (name, extras) in seen:
            continue
        seen.add((name, extras))
        names.add(name)
        for pkg in indexed.get(name, ()):
            queue.extend(_edges(pkg, extras))
    return names


def workspace_member_names(packages: list[dict]) -> set[str]:
    """uv.lock 中工作区成员（本地 source：editable / virtual / directory）的规范化包名。

    成员以路径形态参与解析（如 xadmin-common → packages/xadmin-common），而 requirements
    产物经 --no-emit-workspace 剔除路径依赖，故闭包/直接依赖比对时须排除。
    """
    names = set()
    for pkg in packages:
        source = pkg.get("source") or {}
        if any(key in source for key in ("editable", "virtual", "directory")):
            names.add(normalize(pkg["name"]))
    return names


def project_package(packages: list[dict]) -> dict:
    for pkg in packages:
        if normalize(pkg.get("name", "")) == "xadmin-server":
            return pkg
    raise AssertionError("uv.lock 缺少项目自身条目（xadmin-server），请先执行 uv lock")


def _roots(entries: list[dict]) -> list[tuple[str, tuple]]:
    return [(entry["name"], tuple(entry.get("extra", ()))) for entry in entries]


def _lock_versions(packages: list[dict]) -> dict[str, set[str]]:
    """lock 的 ``包名 → 版本集合``。

    动态版本的工作区成员（``version`` 缺省，如 ``xadmin-common`` 经 hatch 读包内
    ``__version__``）在 lock 里没有版本行——版本事实源在包源码，产物比对不适用，故跳过。
    """
    versions: dict[str, set[str]] = {}
    for pkg in packages:
        if not pkg.get("version"):
            continue
        versions.setdefault(normalize(pkg["name"]), set()).add(pkg["version"])
    return versions


def test_lock_closure_matches_runtime_requirements():
    """运行时产物 = lock 中运行依赖闭包（防手加 / 手删 / 手改版本；工作区成员除外）。"""
    packages = load_lock()
    expected = dependency_closure(packages, _roots(project_package(packages).get("dependencies", [])))
    expected -= workspace_member_names(packages)
    actual = set(parse_requirements(RUNTIME_REQUIREMENTS))
    assert actual == expected, (
        f"requirements.txt 与 uv.lock 运行依赖闭包不一致："
        f"多出 {sorted(actual - expected)}，缺失 {sorted(expected - actual)}（请重新导出，勿手工编辑）"
    )


def test_lock_closure_matches_dev_requirements():
    """开发产物 = lock 中 dev 组闭包。"""
    packages = load_lock()
    dev_entries = project_package(packages).get("dev-dependencies", {}).get("dev", [])
    expected = dependency_closure(packages, _roots(dev_entries))
    actual = set(parse_requirements(DEV_REQUIREMENTS))
    assert actual == expected, (
        f"requirements-dev.txt 与 uv.lock dev 闭包不一致："
        f"多出 {sorted(actual - expected)}，缺失 {sorted(expected - actual)}（请重新导出，勿手工编辑）"
    )


def test_requirement_versions_match_lock():
    """产物的每个 pin 必须在 lock 中同名同版本。"""
    packages = load_lock()
    lock_versions = _lock_versions(packages)
    for path in (RUNTIME_REQUIREMENTS, DEV_REQUIREMENTS):
        for name, versions in parse_requirements(path).items():
            assert name in lock_versions, f"{path.name} 的 {name} 未在 uv.lock 中登记（请先 uv lock）"
            for version in versions:
                assert version in lock_versions[name], (
                    f"{path.name} 的 {name}=={version} 与 uv.lock（{sorted(lock_versions[name])}）不一致"
                )


def test_pyproject_direct_dependencies_are_exported():
    """pyproject 直接依赖（含 extras）必须已导出到产物且版本一致（工作区成员除外）。"""
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    runtime = parse_requirements(RUNTIME_REQUIREMENTS)
    dev = parse_requirements(DEV_REQUIREMENTS)

    def _assert_exported(spec: str, exported: dict[str, set[str]], label: str) -> None:
        matched = _REQUIREMENT_RE.match(spec)
        if matched:  # 精确 pin：版本必须一致
            name = normalize(matched.group("name"))
            version = matched.group("version").strip()
            assert name in exported, f"pyproject {label} 依赖 {name} 未出现在导出产物中（请重新导出）"
            assert version in exported[name], (
                f"pyproject {label} 依赖 {name}=={version} 与产物 {sorted(exported[name])} 不一致"
            )
            return
        # 范围声明（如 prometheus-client>=0.21「缺失自动降级」语义）：仅要求已导出，版本由 uv.lock 决定
        name_matched = re.match(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)", spec)
        assert name_matched, f"pyproject {label} 依赖无法解析：{spec!r}"
        name = normalize(name_matched.group("name"))
        assert name in exported, f"pyproject {label} 依赖 {name} 未出现在导出产物中（请重新导出）"

    workspace_names = {normalize(name) for name in WORKSPACE_MEMBERS}
    for spec in pyproject["project"]["dependencies"]:
        name_matched = re.match(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)", spec)
        if name_matched and normalize(name_matched.group("name")) in workspace_names:
            continue  # 工作区成员以路径形态消费（--no-emit-workspace 剔除），不要求出现在产物中
        _assert_exported(spec, runtime, "运行")
    for spec in pyproject["dependency-groups"]["dev"]:
        _assert_exported(spec, dev, "开发")


def test_optional_dependencies_resolved_in_lock():
    """可选依赖（extras，如 storage）必须已在 uv.lock 中解析，且默认不导出到运行产物。

    可选依赖的语义是「默认不装、按需显式安装」（对象存储），因此既要求声明面与
    lock 同步（防声明了却没锁），也要求它们不出现在默认运行产物中（防悄悄变成必装依赖）。
    """
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    extras = pyproject["project"].get("optional-dependencies", {})
    assert extras, "预期至少声明一个可选依赖组（如 storage）"
    lock_versions = _lock_versions(load_lock())
    runtime = parse_requirements(RUNTIME_REQUIREMENTS)

    for extra, specs in extras.items():
        for spec in specs:
            matched = _REQUIREMENT_RE.match(spec)
            name = (
                normalize(matched.group("name"))
                if matched
                else normalize(re.match(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)", spec).group("name"))
            )
            assert name in lock_versions, f"可选依赖 {extra}: {name} 未在 uv.lock 中解析（请先 uv lock）"
            if matched:
                assert matched.group("version").strip() in lock_versions[name], (
                    f"可选依赖 {extra}: {name}=={matched.group('version').strip()} 与 uv.lock"
                    f"（{sorted(lock_versions[name])}）不一致"
                )
            assert name not in runtime, (
                f"可选依赖 {extra}: {name} 出现在默认运行产物 requirements.txt 中（可选依赖应保持「默认不装」语义）"
            )


# --- 工作区骨架守护（框架内核独立分发包） ---


def _member_pyproject(name: str) -> dict:
    return tomllib.loads((REPO_ROOT / WORKSPACE_MEMBERS[name] / "pyproject.toml").read_text(encoding="utf-8"))


def _spec_name(spec: str) -> str:
    matched = re.match(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)", spec)
    assert matched, f"依赖声明无法解析：{spec!r}"
    return normalize(matched.group("name"))


def test_workspace_member_is_locked_editable_and_declared():
    """工作区成员（内核 + 官方 app）以 editable 本地源锁定：根项目声明 + 元数据齐备。"""
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    uv_tool = pyproject["tool"]["uv"]
    assert uv_tool["workspace"]["members"] == ["packages/*"], "工作区成员声明缺失（[tool.uv.workspace].members）"
    locked = {normalize(pkg["name"]): pkg for pkg in load_lock()}
    assert set(ROOT_INSTALL_EXEMPT_MEMBERS) <= set(WORKSPACE_MEMBERS), "豁免成员必须是工作区成员"
    for name, rel_dir in WORKSPACE_MEMBERS.items():
        if name not in ROOT_INSTALL_EXEMPT_MEMBERS:
            assert name in pyproject["project"]["dependencies"], f"根项目未声明工作区成员依赖 {name}"
        else:
            assert name not in pyproject["project"]["dependencies"], (
                f"{name} 已登记为不随根项目安装（{ROOT_INSTALL_EXEMPT_MEMBERS[name]}），不应写入根 dependencies"
            )
        assert uv_tool["sources"].get(name) == {"workspace": True, "editable": True}, (
            f"{name} 的 [tool.uv.sources] 须为 workspace + editable（改源码即时生效）"
        )
        member = _member_pyproject(name)
        assert member["project"]["name"] == name, f"成员分发名与目录约定不符：{rel_dir}"
        assert member["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == EXPECTED_WHEEL_PACKAGES[name], (
            f"{name} 的 wheel 须只收自身导入包（含 seeds/ 与 xadmin.json 等数据文件）"
        )
        entry = locked.get(normalize(name))
        assert entry is not None, f"uv.lock 缺少工作区成员 {name}（请执行 uv lock）"
        assert entry.get("source") == {"editable": rel_dir}, f"{name} 在 lock 中须登记为 editable 本地源"
        if name == KERNEL_MEMBER:
            assert "version" not in entry, (
                f"{name} 的版本是动态的（包内 __version__，见 scripts/release_kernel.py）："
                f"uv.lock 不应记录版本行（改版本后无需重锁；若出现版本行说明 pyproject 又写死了 version）"
            )
        else:
            # 官方 app 成员：静态版本（与 xadmin.json 对齐），lock 记录版本行
            version = member["project"].get("version")
            assert isinstance(version, str) and version, f"{name} 须静态声明 version"
            assert entry.get("version") == version, f"{name} 在 uv.lock 中的版本须与成员 pyproject 一致"
        for dep in member["project"]["dependencies"]:
            assert _spec_name(dep) in locked, f"成员依赖 {dep!r} 未在 uv.lock 中解析"


def test_workspace_members_are_covered_by_mypy_files():
    """工作区成员的全部导入包须在根 mypy files 名单内（受检范围不缺口）。"""
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    files = set(pyproject["tool"]["mypy"]["files"])
    for name, rel_dir in WORKSPACE_MEMBERS.items():
        for package in EXPECTED_WHEEL_PACKAGES[name]:
            assert f"{rel_dir}/{package}" in files, f"{name} 的导入包 {package} 未纳入 mypy files 名单"


def test_workspace_member_dependencies_covered_by_runtime_requirements():
    """成员声明的第三方依赖必须全部落在运行产物中（容器 / 离线 pip 安装面不缺口）。"""
    exported = parse_requirements(RUNTIME_REQUIREMENTS)
    workspace_names = {normalize(name) for name in WORKSPACE_MEMBERS}
    for member_name in WORKSPACE_MEMBERS:
        member = _member_pyproject(member_name)
        for dep in member["project"]["dependencies"]:
            name = _spec_name(dep)
            if name in workspace_names:
                continue  # 工作区成员以路径形态消费，经 --no-emit-workspace 剔除
            assert name in exported, (
                f"{member_name} 依赖 {dep!r} 未出现在 requirements.txt（容器安装面缺口，请重新导出）"
            )


def test_uv_export_reproduces_requirements_files():
    """本机 uv 可用时：产物必须与 ``uv export --frozen`` 输出逐行一致（防手改）。"""
    uv = shutil.which("uv")
    if not uv:
        pytest.skip("本机未安装 uv，跳过导出可复现性校验（CI 由闭包一致性守护覆盖）")
    version_text = subprocess.run([uv, "--version"], capture_output=True, text=True, timeout=30).stdout
    matched = re.search(r"(\d+)\.(\d+)", version_text)
    if not matched or (int(matched.group(1)), int(matched.group(2))) < _MIN_UV:
        pytest.skip(f"uv 版本低于 0.12（{version_text.strip()}），跳过导出可复现性校验")

    def _content(path: Path) -> list[str]:
        return [line for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]

    for target, extra_args in (
        (RUNTIME_REQUIREMENTS, ("--no-group", "dev")),
        (
            DEV_REQUIREMENTS,
            (
                "--only-group",
                "dev",
            ),
        ),
    ):
        # 必须导出到临时文件而非 `-o -`：uv 会把 `-` 当作字面文件名在仓库根落盘
        # （仓库曾被误提交的 `-` 垃圾文件即本测试的历史产物）
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = Path(tmp_dir) / f"{target.stem}.txt"
            result = subprocess.run(
                [uv, "export", "--frozen", *_EXPORT_ARGS, *extra_args, "-o", str(out_path)],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert result.returncode == 0, f"uv export 执行失败：{result.stderr}"
            exported = out_path.read_text(encoding="utf-8")
        assert _content(target) == [
            line for line in exported.splitlines() if line.strip() and not line.startswith("#")
        ], f"{target.name} 与 uv export 输出不一致（请勿手工编辑产物，改依赖请改 pyproject.toml 后重新导出）"


# --- 安装路径守护 ---
# 口径：pyproject.toml + uv.lock 是唯一安装依据；requirements*.txt 只服务 pip-audit、
# 手工安装与国产化平台适配，容器与 CI 不得回退到「导出产物 + pip」的安装方式。

DOCKERFILE_BASE = REPO_ROOT / "Dockerfile-base"
DOCKERFILE_DEV = REPO_ROOT / "Dockerfile-dev"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"

INSTALL_FROM_EXPORT = "pip install -r requirements"


def _dockerfiles() -> list[Path]:
    return [DOCKERFILE_BASE, DOCKERFILE_DEV]


def _instructions(path: Path) -> str:
    """Dockerfile 去掉注释行后的内容（注释里会解释被禁用的写法，不应参与断言）。"""
    return "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
    )


def test_container_build_installs_via_uv_with_mirror():
    """容器构建必须经 uv 安装导出产物（uv pip + --index-url），不得回退裸 pip、也不得用 --frozen。

    为什么容器不用 ``uv sync --frozen``：``--frozen`` 不重新解析，uv 会直接使用 uv.lock 里固化的
    ``files.pythonhosted.org`` 下载地址，从而绕过 PIP_MIRROR（astral-sh/uv#19625）——国内直连
    官方 CDN 与走镜像源相差一个数量级。改用 ``uv pip install -r requirements*.txt --index-url``
    后，解析与下载都走镜像源；版本可复现性由产物与 uv.lock 的三方守护（本文件其余用例）保证。
    """
    for path in _dockerfiles():
        text = _instructions(path)
        assert "uv pip install" in text, f"{path.name} 未通过 uv 安装依赖（缺少 uv pip install）"
        assert "uv sync --frozen" not in text, (
            f"{path.name} 使用了 uv sync --frozen：它会绕过镜像源直连 files.pythonhosted.org"
            f"（astral-sh/uv#19625），应改用 uv pip install + --index-url"
        )
        assert not re.search(r"(?<!uv )pip install -r requirements", text), (
            f"{path.name} 仍以裸 pip 安装依赖（应经 uv pip install）"
        )


def test_ci_installs_from_lockfile():
    """CI 依赖安装必须以 uv.lock 为准，并显式校验 lock 与 pyproject 同步。"""
    for name in ("test.yml", "perf.yml", "build-image.yml", "lint.yml"):
        text = (WORKFLOW_DIR / name).read_text(encoding="utf-8")
        assert "astral-sh/setup-uv" in text, f"{name} 未安装 uv（astral-sh/setup-uv）"
        assert "uv sync --locked" in text, f"{name} 未以 uv.lock 锁定安装"
        assert INSTALL_FROM_EXPORT not in text, f"{name} 仍以 requirements 产物安装依赖"
    # 容器构建（--frozen）跳过了解析一致性校验，必须由 CI 显式守护 lock ↔ pyproject 同步
    test_yml = (WORKFLOW_DIR / "test.yml").read_text(encoding="utf-8")
    assert "uv lock --check" in test_yml, "test.yml 缺少锁文件一致性校验（uv lock --check）"


def test_uv_version_consistent_in_pyproject_and_dockerfiles():
    """uv 工具链版本同源：pyproject required-version ↔ Dockerfile ARG UV_VERSION。"""
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    required = pyproject["tool"]["uv"]["required-version"]
    matched = re.search(r"(\d+\.\d+\.\d+)", required)
    assert matched, f"pyproject [tool.uv].required-version 无法解析出具体版本：{required!r}"
    expected = matched.group(1)
    for path in _dockerfiles():
        arg = re.search(r"ARG UV_VERSION=([0-9.]+)", path.read_text(encoding="utf-8"))
        assert arg, f"{path.name} 缺少 ARG UV_VERSION（容器内 uv 版本需显式固定）"
        assert arg.group(1) == expected, (
            f"{path.name} 的 UV_VERSION={arg.group(1)} 与 pyproject required-version（{expected}）不一致"
        )


def test_dockerignore_excludes_host_environment():
    """.dockerignore 必须排除宿主虚拟环境与运行期数据（否则宿主平台的包会混进镜像）。"""
    assert DOCKERIGNORE.exists(), "缺少 .dockerignore：宿主 .venv / data / .git 会进入构建上下文与镜像"
    rules = {
        line.strip()
        for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for required_rule in (".venv", ".git", "data/"):
        assert required_rule in rules, f".dockerignore 缺少排除规则：{required_rule}"
