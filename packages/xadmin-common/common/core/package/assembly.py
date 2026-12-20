#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""官方包清单扫描与 ``INSTALLED_APPS`` 装配规则（纯函数，不读取 Django settings）。

官方包（18 个内置 app）各自在 ``<app>/xadmin.json`` 声明 ``backend.assembly`` /
``order`` / ``appConfigs``；本模块把清单按装配语义归并为三段：

- ``core``：按 ``(order, package id)`` 升序展开 ``appConfigs``；
- ``xadmin-apps``：``XADMIN_APPS`` 中命中官方包 label 的项替换为清单 ``appConfigs``，
  未命中的项（第三方 app）原样保留；
- ``demo-seed``：``XADMIN_APPS`` 含 ``demo`` 或 ``DEBUG``/``DEBUG_DEV``（且隐式开关
  ``auto_demo_seed`` 开启）时，把 ``demo-seed`` 包的 ``appConfigs`` 插入 ``common`` 之前。

清单缺失 / 非法 / AppConfig 缺失时抛 ``PackageManifestError``（调用方按启动期
fail-fast 口径包装成 ``ImproperlyConfigured`` 并带清单路径与问题码）。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .manifest import (
    MANIFEST_FILENAME,
    PackageManifestError,
    load_package_manifest,
    validate_package_manifest,
)
from .models import PackageManifest

#: 官方装配语义常量（与 manifest.ASSEMBLIES 同源）
ASSEMBLY_CORE = "core"
ASSEMBLY_XADMIN_APPS = "xadmin-apps"
ASSEMBLY_DEMO_SEED = "demo-seed"
ASSEMBLY_MANUAL = "manual"
#: 触发 demo-seed 条件装配的 app label
DEMO_APP_LABEL = "demo"
#: 显式关闭 DEBUG/DEBUG_DEV 触发 demo-seed 隐式装配的环境变量（默认开启）
AUTO_DEMO_SEED_ENV = "XADMIN_AUTO_DEMO_SEED"
#: 显式关闭 DEBUG/DEBUG_DEV 插入 daphne 的环境变量（默认开启）
AUTO_DAPHNE_ENV = "XADMIN_AUTO_DAPHNE"
#: 官方包 id 白名单（内置 18 个官方包；目录布局仅用于定位，官方身份以 id 白名单为准）
OFFICIAL_PACKAGE_IDS: frozenset[str] = frozenset(
    {
        "ai",
        "approval",
        "audit",
        "captcha",
        "dataset",
        "demo",
        "demo_seed",
        "devtools",
        "file",
        "identity",
        "integrations",
        "message",
        "mfa",
        "notifications",
        "open_platform",
        "settings",
        "system",
        "task",
    }
)


def _official_id_set(official_ids: Iterable[str]) -> frozenset[str]:
    return frozenset(str(item).strip() for item in official_ids if item is not None and str(item).strip())


@dataclass(frozen=True)
class InstalledAppsAssembly:
    """``INSTALLED_APPS`` 装配结果的三段分解（顺序即装配顺序）。"""

    core_app_configs: tuple[str, ...]
    xadmin_app_configs: tuple[str, ...]
    demo_seed_app_configs: tuple[str, ...]
    #: demo-seed 触发来源：``explicit``（XADMIN_APPS 显式含 demo）/ ``debug``（DEBUG 隐式）/ 空
    demo_seed_source: str = ""


def official_manifest_files(
    project_dir: str | Path,
    *,
    official_ids: Iterable[str] = OFFICIAL_PACKAGE_IDS,
) -> tuple[Path, ...]:
    """扫描官方包清单：根目录内置 app 与工作区成员 app（去重、排序稳定）。

    覆盖两种布局：``<project_dir>/*/xadmin.json``（仓库根目录内置 app）与
    ``<project_dir>/packages/*/*/xadmin.json``（uv workspace 成员分发包）。
    仅保留目录名命中 ``official_ids`` 白名单的清单（官方布局下目录名即包 id），
    项目根或 ``packages/*/*`` 下的第三方清单一律不算官方包。
    """

    allowed = _official_id_set(official_ids)
    if not allowed:
        return ()
    base = Path(project_dir)
    if not base.is_dir():
        return ()
    found = {
        path
        for pattern in (f"*/{MANIFEST_FILENAME}", f"packages/*/*/{MANIFEST_FILENAME}")
        for path in base.glob(pattern)
        if path.is_file() and path.parent.name in allowed
    }
    return tuple(sorted(found))


def _validate_official(path: Path, manifest: PackageManifest) -> None:
    problems = validate_package_manifest(manifest)
    if problems:
        codes = "、".join(sorted({problem.code for problem in problems}))
        detail = "；".join(problem.message for problem in problems)
        raise PackageManifestError(f"官方包清单校验失败：{path}（{codes}）：{detail}", problems[0].code)
    if manifest.backend.assembly != ASSEMBLY_MANUAL and not manifest.backend.app_configs:
        raise PackageManifestError(f"官方包清单缺少 AppConfig：{path}（backend.appConfigs 为空）", "XADM-PKG-103")


def load_official_packages(
    project_dir: str | Path,
    *,
    official_ids: Iterable[str] = OFFICIAL_PACKAGE_IDS,
) -> tuple[PackageManifest, ...]:
    """加载并校验官方包装配清单；无清单 / 清单非法 / AppConfig 缺失 / id 越界即 fail-fast。

    ``official_ids`` 默认使用官方包白名单；测试临时目录可显式传入自定义集合。
    """

    allowed = _official_id_set(official_ids)
    files = official_manifest_files(project_dir, official_ids=allowed)
    if not files:
        raise PackageManifestError(
            f"未发现官方包清单：{Path(project_dir)}/*/{MANIFEST_FILENAME} 或 "
            f"{Path(project_dir)}/packages/*/*/{MANIFEST_FILENAME}",
            "XADM-PKG-101",
        )
    manifests: list[PackageManifest] = []
    seen: dict[str, Path] = {}
    for path in files:
        manifest = load_package_manifest(path)
        _validate_official(path, manifest)
        if manifest.id not in allowed:
            raise PackageManifestError(
                f"官方包清单 id 不在官方白名单：{path}（id={manifest.id!r}）",
                "XADM-PKG-102",
            )
        first = seen.get(manifest.id)
        if first is not None:
            raise PackageManifestError(
                f"官方包 id 重复：{manifest.id}（{first} 与 {path}）",
                "XADM-PKG-201",
            )
        seen[manifest.id] = path
        manifests.append(manifest)
    return tuple(manifests)


def _ordered_packages(packages: Sequence[PackageManifest], assembly: str) -> list[PackageManifest]:
    selected = [package for package in packages if package.backend.assembly == assembly]
    return sorted(selected, key=lambda package: (package.backend.order, package.id))


def _app_configs(package: PackageManifest) -> tuple[str, ...]:
    configs = tuple(package.backend.app_configs)
    if package.backend.assembly != ASSEMBLY_MANUAL and not configs:
        raise PackageManifestError(
            f"官方包 {package.id} 缺少 AppConfig（backend.appConfigs 为空）",
            "XADM-PKG-103",
        )
    return configs


def _app_label(item: str) -> str:
    return item.strip().split(".", 1)[0]


def _is_official_for_assembly(package: PackageManifest) -> bool:
    """是否可参与官方装配替换：白名单官方包，或非 manual 且声明了 AppConfig。"""

    if package.id in OFFICIAL_PACKAGE_IDS:
        return True
    return package.backend.assembly != ASSEMBLY_MANUAL and bool(package.backend.app_configs)


def _official_by_label(packages: Sequence[PackageManifest]) -> dict[str, PackageManifest]:
    mapping: dict[str, PackageManifest] = {}
    for package in packages:
        if not _is_official_for_assembly(package):
            continue
        for label in (*package.backend.apps, package.id):
            if label:
                mapping.setdefault(label, package)
    return mapping


def _resolve_xadmin_apps(packages: Sequence[PackageManifest], xadmin_apps: Sequence[str]) -> tuple[str, ...]:
    by_label = _official_by_label(packages)
    resolved: list[str] = []
    for item in xadmin_apps:
        stripped = str(item).strip()
        if not stripped:
            continue
        package = by_label.get(_app_label(stripped))
        configs = _app_configs(package) if package is not None else ()
        if not configs:
            # 第三方 manual 清单 / 未声明 AppConfig 的项原样保留，不替换为空元组
            resolved.append(stripped)
            continue
        resolved.extend(configs)
    return tuple(resolved)


def _demo_seed_configs(
    packages: Sequence[PackageManifest],
    xadmin_apps: Sequence[str],
    *,
    debug: bool,
    debug_dev: bool,
    auto_demo_seed: bool,
) -> tuple[tuple[str, ...], str]:
    labels = {_app_label(str(item)) for item in xadmin_apps if str(item).strip()}
    if DEMO_APP_LABEL in labels:
        source = "explicit"
    elif auto_demo_seed and (debug or debug_dev):
        source = "debug"
    else:
        return (), ""
    configs: list[str] = []
    for package in _ordered_packages(packages, ASSEMBLY_DEMO_SEED):
        configs.extend(_app_configs(package))
    return tuple(configs), source


def assemble_installed_apps(
    packages: Sequence[PackageManifest],
    xadmin_apps: Sequence[str],
    *,
    debug: bool = False,
    debug_dev: bool = False,
    auto_demo_seed: bool = True,
) -> InstalledAppsAssembly:
    """按官方清单装配语义解析三段 AppConfig 列表（纯函数，不读 settings）。"""

    core_configs: list[str] = []
    for package in _ordered_packages(packages, ASSEMBLY_CORE):
        core_configs.extend(_app_configs(package))
    demo_seed_configs, demo_seed_source = _demo_seed_configs(
        packages,
        xadmin_apps,
        debug=debug,
        debug_dev=debug_dev,
        auto_demo_seed=auto_demo_seed,
    )
    return InstalledAppsAssembly(
        core_app_configs=tuple(core_configs),
        xadmin_app_configs=_resolve_xadmin_apps(packages, xadmin_apps),
        demo_seed_app_configs=demo_seed_configs,
        demo_seed_source=demo_seed_source,
    )
