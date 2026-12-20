#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""功能模块注册表：模块清单（唯一事实源）与装配解析。"""

import hashlib
import re
import sys
from functools import lru_cache
from importlib import import_module
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from common.core.package.assembly import OFFICIAL_PACKAGE_IDS, load_official_packages, official_manifest_files
from common.core.package.availability import disabled_package_ids
from common.core.package.manifest import MANIFEST_FILENAME, PackageManifestError, load_package_manifest
from common.core.package.models import ModuleDeclaration, PackageManifest
from common.settings_contract import kernel_required_setting, kernel_setting
from common.utils import get_logger

from .legacy import clear_legacy_warnings, warn_ignored_once, warn_legacy_once
from .override import load_override, load_override_state
from .routes import _apply_derived_routes
from .specs import (
    _PRESET_LEVELS,
    DEFAULT_PRESET,
    PRESETS,
    ModuleResolution,
    ModuleSpec,
    detached_manifests,
    resolve_module_set,
)

logger = get_logger(__name__)

# 「未传入」哨兵：区分「调用方没给覆盖行」与「调用方已确认没有覆盖行（None）」
_UNSET = object()


def _as_tuple(value: Any) -> tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [item for item in re.split(r"[,\s]+", value) if item]
    return tuple(str(item).strip() for item in value if str(item).strip())


def _configured_preset() -> str:
    preset = str(kernel_setting("MODULE_PRESET") or DEFAULT_PRESET).strip().lower()
    if preset not in PRESETS:
        raise ImproperlyConfigured(f"MODULE_PRESET={preset!r} 无效，可选值：{', '.join(PRESETS)}")
    return preset


def resolve_modules() -> ModuleResolution:
    """解析生效模块集合（带缓存；配置变更需重启进程）。

    首次解析时顺带完成受裁剪影响的缓存清理（见 ``_ensure_trim_cache_invalidated``）：
    解析被刻意推迟到首次实际使用（Django 不鼓励在 app 初始化期访问数据库），
    而清理必须发生在任何请求被处理之前——首次解析发生在中间件装配期，早于请求。
    """

    resolution = _resolve_modules_cached()
    _ensure_trim_cache_invalidated(resolution)
    return resolution


def validate_deployment_config() -> ModuleResolution:
    """启动期校验部署基线（config.yml / 环境变量）并返回其解析结果。

    只读 settings、**不读数据库**：后台覆盖的校验推迟到首次实际解析（同上），
    避免在 ``AppConfig.ready()`` 中建立指向「尚未创建的测试库」的连接。
    """

    return _resolve(*_baseline())


def _declaration_to_spec(declaration: ModuleDeclaration) -> ModuleSpec:
    """清单模块声明 → ``ModuleSpec``（``name→label``、``ws→ws_routes``，余同名字段）。"""

    return ModuleSpec(
        id=declaration.id,
        label=declaration.name or declaration.id,
        level=declaration.level or "optional",
        depends=tuple(declaration.depends),
        menus=tuple(declaration.menus),
        permissions=tuple(declaration.permissions),
        routes=tuple(declaration.routes),
        ws_routes=tuple(declaration.ws),
        note=declaration.note,
        owner=declaration.owner,
        label_key=declaration.label_key,
        impact_tables=tuple(declaration.impact_tables),
    )


@lru_cache(maxsize=1)
def official_package_manifests() -> tuple[PackageManifest, ...]:
    """官方包清单（根目录与 ``packages/*/*`` 工作区成员；无清单时返回空）。"""

    project_dir = Path(str(kernel_required_setting("PROJECT_DIR")))
    if not official_manifest_files(project_dir):
        return ()
    try:
        return load_official_packages(project_dir)
    except PackageManifestError as exc:
        raise ImproperlyConfigured(f"官方包清单非法（{exc.code}）：{exc}") from exc


@lru_cache(maxsize=1)
def official_module_specs() -> tuple[ModuleSpec, ...]:
    """官方模块清单（来自已装官方 app 的 ``xadmin.json``，按装配 ``order`` 排序）。

    以已安装 app 的清单目录为准（与 ``discovered_modules`` 同源，避免运行期可变
    ``settings.PROJECT_DIR`` 污染）；无已装官方清单时回落 ``PROJECT_DIR`` 官方清单扫描，仍无
    清单返回空元组。被 ``PACKAGE_DISABLE`` 摘除的官方包没有已装 AppConfig，其模块声明按盘上
    清单补入索引（恒停用，见 ``_resolve``），否则依赖不可解析、遗留菜单无法隐藏。
    """

    from django.apps import apps as django_apps

    manifests: list[PackageManifest] = []
    seen: set[Path] = set()
    for app_config in django_apps.get_app_configs():
        directory = _config_path(app_config)
        if directory is None:
            continue
        manifest_file = directory / MANIFEST_FILENAME
        if not manifest_file.is_file():
            continue
        resolved = manifest_file.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        manifest = _load_app_manifest(manifest_file)
        if manifest is None or not _is_official_manifest_for_app(manifest, app_config):
            continue
        manifests.append(manifest)
    if not manifests:
        manifests = list(official_package_manifests())
    detached = disabled_package_ids()
    if detached:
        appended = detached_manifests(official_package_manifests(), detached)
        covered = {manifest.id for manifest in manifests}
        manifests.extend(package for package in appended if package.id not in covered)
    if not manifests:
        return ()
    ordered = sorted(manifests, key=lambda manifest: (manifest.backend.order, manifest.id))
    specs: list[ModuleSpec] = []
    for manifest in ordered:
        specs.extend(_declaration_to_spec(declaration) for declaration in manifest.modules)
    return tuple(specs)


def _config_path(config: Any) -> Path | None:
    value = getattr(config, "path", None)
    return Path(str(value)) if value else None


def _load_app_manifest(path: Path) -> PackageManifest | None:
    try:
        return load_package_manifest(path)
    except PackageManifestError as exc:
        logger.warning("app 包清单 %s 加载失败，已跳过：%s", path, exc)
        return None


def _is_official_manifest_for_app(manifest: PackageManifest | None, config: Any) -> bool:
    """已装 app 的清单是否真正属于官方包：kind/id 白名单且 id 与已装 app label 一致（防伪 kind）。"""
    label = str(getattr(config, "label", "") or "") or str(getattr(config, "name", "") or "").rsplit(".", 1)[-1]
    return (
        manifest is not None
        and manifest.kind == "official"
        and manifest.id in OFFICIAL_PACKAGE_IDS
        and label == manifest.id
        and tuple(manifest.backend.apps) in ((), (manifest.id,))
    )


# 已发现模块缓存（仅缓存成功结果；声明导入失败时不缓存，下次解析重试）
_discovered_cache: tuple[Any, ...] | None = None


def _discover_modules() -> tuple[tuple[Any, ...], bool]:
    """扫描已安装 app 的模块声明；返回 ``(specs, failed)``（failed=True 不写缓存）。"""

    from django.apps import apps as django_apps

    official_paths = {
        (Path(str(package.root)) / MANIFEST_FILENAME).resolve()
        for package in official_package_manifests()
        if package.root != Path()
    }
    discovered: list[ModuleSpec] = []
    failed = False
    for app_config in django_apps.get_app_configs():
        app_path = _config_path(app_config)
        manifest_file = app_path / MANIFEST_FILENAME if app_path is not None else None
        if manifest_file is not None and manifest_file.is_file():
            manifest = _load_app_manifest(manifest_file)
            if manifest is None:
                continue
            if app_path is not None and (app_path / "modules.py").is_file():
                warn_ignored_once(app_config.name)
            if manifest_file.resolve() in official_paths or _is_official_manifest_for_app(manifest, app_config):
                continue
            specs = tuple(_declaration_to_spec(declaration) for declaration in manifest.modules if declaration.id)
            discovered.extend(_apply_derived_routes(app_config.name, specs))
            continue
        module_path = f"{app_config.name}.modules"
        try:
            module = import_module(module_path)
            declared = tuple(getattr(module, "MODULES", ()) or ())
        except ModuleNotFoundError:
            continue
        except Exception as exc:  # noqa: BLE001 扩展声明异常（不吞 SystemExit/KeyboardInterrupt）不影响内核启动
            logger.warning("load module declaration failed: %s (%s)", module_path, exc)
            failed = True
            continue
        if not declared:
            continue
        warn_legacy_once(app_config.name, module_path)
        logger.info("module declaration found: %s (%s 个)", module_path, len(declared))
        discovered.extend(_apply_derived_routes(app_config.name, declared))
    return tuple(discovered), failed


def discovered_modules() -> tuple[Any, ...]:
    """已安装 app 声明的第三方模块（清单优先，``{app}/modules.py`` 仅兼容保留）。

    - 已装 app 目录带 ``xadmin.json`` 且不是官方清单 → 取清单 ``modules``；
      官方 app 的模块已由 :func:`official_module_specs` 从已装官方 app 的
      ``xadmin.json`` 载入，此处去重跳过；
    - 无 ``xadmin.json`` 的已装 app → 扫描 ``{app}/modules.py`` 的 ``MODULES`` 元组
      （legacy 兼容路径：首次发现某 app 时输出一次 DEPRECATION 告警，提示改用清单）。
    - 两条路径统一按 ``config.py::URLPATTERNS`` 推导缺省的 ``routes``（显式声明优先，
      与真实路由不一致时告警）。
    - 导入异常只影响本次调用，不缓存失败结果（下次解析重试）。
    """

    global _discovered_cache
    if _discovered_cache is not None:
        return _discovered_cache
    specs, failed = _discover_modules()
    if not failed:
        _discovered_cache = specs
    return specs


def _clear_discovered_cache() -> None:
    global _discovered_cache
    _discovered_cache = None


discovered_modules.cache_clear = _clear_discovered_cache  # type: ignore[attr-defined]


@lru_cache(maxsize=1)
def all_module_specs() -> tuple[Any, ...]:
    """官方清单模块 + 第三方 app 声明的模块（模块清单的唯一取数口）。"""

    return official_module_specs() + discovered_modules()


@lru_cache(maxsize=1)
def module_index() -> dict[str, Any]:
    """模块 id → 声明（含第三方）；id 重复直接 fail-fast。"""

    index: dict[str, Any] = {}
    for spec in all_module_specs():
        if spec.id in index:
            raise ImproperlyConfigured(f"模块 id 重复：{spec.id}（内置模块与 app 声明冲突）")
        index[spec.id] = spec
    return index


@lru_cache(maxsize=1)
def _baseline() -> tuple[Any, ...]:
    """部署基线（config.yml / 环境变量）的 ``(preset, enable, disable)``。"""

    return (
        _configured_preset(),
        _as_tuple(kernel_setting("MODULE_ENABLE")),
        _as_tuple(kernel_setting("MODULE_DISABLE")),
    )


def deployment_config() -> tuple[Any, ...]:
    """部署基线 ``(preset, enable, disable)``（供管理页展示「偏离了哪份基线」）。"""

    return _baseline()


def override_active() -> bool:
    """当前是否存在后台覆盖行（不缓存：管理页保存后需立即反映）。"""

    return load_override() is not None


_RESOLUTION_CACHE: ModuleResolution | None = None


def _resolve_modules_cached() -> ModuleResolution:
    """生效解析缓存：仅成功结果入缓存；覆盖行读取失败回退部署基线且不缓存（下次重试）。"""

    global _RESOLUTION_CACHE
    if _RESOLUTION_CACHE is not None:
        return _RESOLUTION_CACHE
    state = load_override_state()
    if state.failed:
        return _resolve(*_baseline())
    override = state.override
    config = _baseline() if override is None else (override.preset, override.enable, override.disable)
    resolution = _resolve(*config)
    _RESOLUTION_CACHE = resolution
    return resolution


# 进程内一次性标记：模块解析被推迟到首次使用时，缓存清理随之推迟（见 resolve_modules）
_trim_cache_invalidated = False


def _ensure_trim_cache_invalidated(resolution: ModuleResolution) -> None:
    """首次解析后清理一次菜单路由 / 权限码缓存（无停用模块时零开销）。"""

    global _trim_cache_invalidated
    if _trim_cache_invalidated:
        return
    _trim_cache_invalidated = True
    from .gate import invalidate_trimmed_caches

    invalidate_trimmed_caches(resolution)


def desired_modules(override: Any = _UNSET) -> ModuleResolution:
    """待生效的模块组合（后台覆盖优先；**不缓存**，保存后立即可见）。

    与 ``resolve_modules()`` 的区别：后者是进程启动时解析的「当前生效」态，
    保存覆盖行不得改变它（否则等同于热更新）。
    ``override`` 可传入调用方已读取的覆盖行（同一请求内只查一次覆盖表），
    缺省时才自行读取。
    """

    override = load_override() if override is _UNSET else override
    if override is None:
        return preview_modules()
    return preview_modules(preset=override.preset, enable=override.enable, disable=override.disable)


def module_diff(effective: ModuleResolution, desired: ModuleResolution) -> dict[str, Any]:
    """生效态与待生效态的差异（供管理页展示「待重启生效」）。"""

    return {
        "enable": sorted(desired.enabled - effective.enabled),
        "disable": sorted(effective.enabled - desired.enabled),
        "preset_changed": effective.preset != desired.preset,
    }


def preview_modules(preset: Any = None, enable: Any = None, disable: Any = None) -> ModuleResolution:
    """按给定组合解析模块（不改动运行期配置，供 CLI 预演与文档生成）。

    未传的项沿用当前配置；组合非法时与真实配置一样 fail-fast。
    """

    preset_value = _configured_preset() if preset is None else str(preset).strip().lower()
    if preset_value not in PRESETS:
        raise ImproperlyConfigured(f"MODULE_PRESET={preset_value!r} 无效，可选值：{', '.join(PRESETS)}")
    enable_value = _as_tuple(kernel_setting("MODULE_ENABLE")) if enable is None else _as_tuple(enable)
    disable_value = _as_tuple(kernel_setting("MODULE_DISABLE")) if disable is None else _as_tuple(disable)
    return _resolve(preset_value, enable_value, disable_value)


def _resolve(preset: str, enable: tuple[Any, ...], disable: tuple[Any, ...]) -> ModuleResolution:
    """解析生效模块集合：``(preset, enable, disable)`` + 包级摘除（纯步骤见 ``specs.resolve_module_set``）。"""

    detached = detached_manifests(official_package_manifests(), disabled_package_ids())
    resolution = resolve_module_set(module_index(), preset, enable, disable, detached)
    logger.info(
        "module resolution: preset=%s enabled=%s disabled=%s",
        preset,
        len(resolution.enabled),
        ",".join(sorted(resolution.disabled)) or "-",
    )
    if resolution.package_disabled:
        logger.info(
            "module resolution: PACKAGE_DISABLE 摘除包的模块=%s；级联停用=%s",
            ",".join(sorted(resolution.package_disabled)),
            ",".join(sorted(resolution.cascaded)) or "-",
        )
    return resolution


def reset_module_state() -> None:
    """清空模块解析与派生缓存（配置变更/测试隔离用）。"""

    # 用 globals() 反射清理：测试会把 all_module_specs 换成普通函数，
    # 直接 .cache_clear() 会 AttributeError。
    # 拆包后缓存分布在 registry 与 gate 两个模块，这里逐模块清理同名缓存。
    from . import gate

    names = (
        "_baseline",
        "_disabled_specs",
        "_disabled_route_pairs",
        "_disabled_ws_regexes",
        "_disabled_menu_pks_uncached",
        "all_module_specs",
        "module_index",
        "discovered_modules",
        "official_package_manifests",
        "official_module_specs",
    )
    for module in (sys.modules[__name__], gate):
        for name in names:
            cache_clear = getattr(getattr(module, name, None), "cache_clear", None)
            if cache_clear:
                cache_clear()

    # 生效解析缓存同步复位：下一次解析重新按新的生效组合清理缓存
    global _trim_cache_invalidated, _RESOLUTION_CACHE
    _RESOLUTION_CACHE = None
    _trim_cache_invalidated = False
    # legacy modules.py 告警标记同步复位：下一轮发现重新提示一次
    clear_legacy_warnings()


def enabled_module_ids() -> frozenset[Any]:
    return resolve_modules().enabled


def disabled_module_ids() -> frozenset[Any]:
    return resolve_modules().disabled


def is_module_enabled(module_id: Any) -> bool:
    """模块是否启用；``None`` 视为内核（未声明模块归属的功能一律按启用处理）。"""

    if not module_id:
        return True
    return str(module_id) in resolve_modules().enabled


def module_signature() -> str:
    """当前模块组合的短签名（缓存键/诊断用）。"""

    resolution = resolve_modules()
    if resolution.is_full:
        return resolution.preset
    digest = hashlib.sha1(",".join(sorted(resolution.enabled)).encode("utf-8")).hexdigest()[:10]
    return f"{resolution.preset}-{digest}"


def preset_module_ids(preset: str) -> frozenset[Any]:
    """某预设下默认启用的模块集合（用于计算「相对预设的覆盖项」）。"""

    if preset not in PRESETS:
        raise ImproperlyConfigured(f"MODULE_PRESET={preset!r} 无效，可选值：{', '.join(PRESETS)}")
    levels = _PRESET_LEVELS[preset]
    return frozenset(spec.id for spec in all_module_specs() if spec.level in levels)


def config_snippet(resolution: ModuleResolution | None = None) -> str:
    """生成可直接粘贴到 config.yml 的裁剪配置片段（CLI 与模块清单接口共用）。"""

    resolution = resolution or resolve_modules()
    preset_ids = preset_module_ids(resolution.preset)
    lines = [f"MODULE_PRESET: {resolution.preset}"]
    enabled_overrides = sorted(set(resolution.enabled) - preset_ids)
    disabled_overrides = sorted(set(resolution.disabled) & preset_ids)
    if enabled_overrides:
        lines.append("MODULE_ENABLE:")
        lines.extend(f"  - {mid}" for mid in enabled_overrides)
    if disabled_overrides:
        lines.append("MODULE_DISABLE:")
        lines.extend(f"  - {mid}" for mid in disabled_overrides)
    return "\n".join(lines)


def modules_report(resolution: ModuleResolution | None = None) -> list[Any]:
    """模块清单报表（CLI / 文档生成共用）。"""

    resolution = resolution or resolve_modules()
    return [
        {
            "id": spec.id,
            "label": spec.label,
            "labelKey": spec.resolved_label_key,
            "level": spec.level,
            "depends": list(spec.depends),
            "menus": len(spec.menus),
            "routes": len(spec.routes),
            "enabled": spec.id in resolution.enabled,
            # 所属官方包被 PACKAGE_DISABLE 摘除：恒停用，不可经 MODULE_ENABLE / 后台覆盖加白
            "package_disabled": spec.id in resolution.package_disabled,
            "note": spec.note,
        }
        for spec in all_module_specs()
    ]
