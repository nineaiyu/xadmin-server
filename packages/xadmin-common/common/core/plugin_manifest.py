#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""第三方插件机器可读清单（plugin.json）：加载、校验、发现与启动期自检（内核）。

二开插件此前只有「代码约定」（``apps.py`` / ``config.py`` / ``seeds/`` /
``modules.py``），宿主与工具链无处读取「这个插件是什么、要哪个宿主版本、声明了
哪些契约与前端扩展」。本模块把这份事实落成机器可读清单：``plugin.json`` 与插件
的 ``apps.py`` 同级（插件包根目录），宿主在启动期按清单校验，
``manage.py doctor --plugin <id>`` 按清单逐项体检。

清单形状（除 ``id`` / ``name`` / ``version`` 外均可省略）::

    {"id": "my_plugin", "name": "My Plugin", "version": "0.1.0",
     "description": "…", "host": ">=5.1,<6", "apps": ["my_plugin"],
     "frontend": {"extensions": "my-plugin"}, "contracts": ["Menu"],
     "modules": ["my_plugin"], "requires": []}

校验口径：

- ``id`` / ``apps`` 须匹配 Django app label 形态（``^[a-z][a-z0-9_]*$``）；
- ``version`` 按 PEP 440、``host`` 按 PEP 440 版本约束解析（``packaging``）；
  ``host`` 不含当前宿主版本即报错（宿主版本取 ``server/const.py`` 注入的
  ``settings.VERSION``，取不到时跳过比对并给出一次告警）；
- ``contracts`` 必须是 ``common.contracts.__all__`` 已声明的契约名——缝面不因
  插件声明而扩大；
- ``frontend.extensions`` 是相对宿主 ``src/extensions/`` 的目录，不得为绝对路径
  或包含 ``..``（防清单把宿主指到仓外路径）；
- 坏清单默认只告警（插件坏了不该让宿主起不来），严格模式
  ``XADMIN_PLUGIN_STRICT=1`` 对错误抛 ``ImproperlyConfigured``（交付验收 / CI 用）。

发现口径：可发现清单来自两处——已安装 app（``plugin.json`` 与 ``apps.py`` 同级）与
``[project.entry-points."xadmin.plugins"]`` 声明（条目名 = 插件 id，提供方返回
``plugin.json`` 路径）的 entry points。两者按清单真实路径去重（已安装 app 优先）；
坏入口点只告警跳过；启动期自检同样覆盖入口点清单。

内核约束：本模块不 import 任何业务 app（契约名清单经 ``common.contracts`` 读取），
宿主版本经 settings 契约访问器读取。
"""

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from ..contracts import __all__ as _DECLARED_CONTRACTS
from ..settings_contract import kernel_setting
from ..utils import get_logger

logger = get_logger(__name__)

#: 清单文件名（与插件 app 包的 ``apps.py`` 同级）
MANIFEST_FILENAME = "plugin.json"
#: 严格模式开关：置 1 / true / yes 时坏清单 fail-fast（默认只告警）
STRICT_ENV = "XADMIN_PLUGIN_STRICT"
#: 插件 id 与 app label 的合法形态（Django app label / 模块名同一口径）
_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
_TRUE_VALUES = {"1", "true", "yes", "on"}
#: entry points group：插件分发包声明清单提供方（条目值形如 ``pkg:plugin_manifest``）
PLUGIN_ENTRY_POINT_GROUP = "xadmin.plugins"


class PluginManifestError(Exception):
    """清单缺失 / 非法 JSON / 字段类型不符（面向插件作者的可读错误）。"""


@dataclass(frozen=True)
class PluginManifest:
    """一个插件的清单内容（``root`` = 清单所在目录，即插件包根）。"""

    id: str
    name: str
    version: str
    description: str = ""
    host: str = ""
    apps: tuple[str, ...] = ()
    frontend: dict[str, Any] = field(default_factory=dict)
    contracts: tuple[str, ...] = ()
    modules: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    root: Path = field(default_factory=Path)


# ---------------------------------------------------------------- 加载


def _manifest_file(path: Path) -> Path:
    """把「插件根 / 包目录 / 清单文件」三种入参归一为清单文件路径。

    生成布局是「分发根（pyproject.toml）→ 包目录（plugin.json 与 apps.py 同级）」，
    传分发根时按唯一一层 ``*/plugin.json`` 定位；多个候选须由调用方指明包目录。
    """
    path = Path(path)
    if path.is_file():
        return path
    candidate = path / MANIFEST_FILENAME
    if candidate.is_file():
        return candidate
    nested = sorted(path.glob(f"*/{MANIFEST_FILENAME}"))
    if len(nested) == 1:
        return nested[0]
    if len(nested) > 1:
        raise PluginManifestError(
            f"{path} 下存在多个 {MANIFEST_FILENAME}，请传入插件包目录或清单文件本身（候选：{'、'.join(str(p.parent.name) for p in nested)}）"
        )
    raise PluginManifestError(f"{path} 下未找到 {MANIFEST_FILENAME}（清单须与插件 apps.py 同级）")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PluginManifestError(f"无法读取 {path}：{exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PluginManifestError(f"{path} 不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise PluginManifestError(f"{path} 顶层必须是 JSON 对象")
    return data


def _required_str(data: dict[str, Any], key: str, path: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PluginManifestError(f"{path} 缺少必填字段 {key}（非空字符串）")
    return value.strip()


def _optional_str(data: dict[str, Any], key: str, path: Path) -> str:
    value = data.get(key, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PluginManifestError(f"{path} 的 {key} 必须是字符串")
    return value.strip()


def _str_tuple(data: dict[str, Any], key: str, path: Path) -> tuple[str, ...]:
    value = data.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise PluginManifestError(f"{path} 的 {key} 必须是字符串数组")
    return tuple(item.strip() for item in value)


def load_manifest(path: Path) -> PluginManifest:
    """读取清单（``path`` 可为插件根 / 包目录 / 清单文件本身）。

    缺失、非法 JSON、必填字段缺失或类型不符一律抛 ``PluginManifestError``；
    ``apps`` 省略时回落为 ``[id]``（最常见的「一个插件一个 app」形态）。
    """
    file = _manifest_file(path)
    data = _read_json(file)
    plugin_id = _required_str(data, "id", file)
    frontend = data.get("frontend") or {}
    if not isinstance(frontend, dict):
        raise PluginManifestError(f"{file} 的 frontend 必须是 JSON 对象")
    return PluginManifest(
        id=plugin_id,
        name=_required_str(data, "name", file),
        version=_required_str(data, "version", file),
        description=_optional_str(data, "description", file),
        host=_optional_str(data, "host", file),
        apps=_str_tuple(data, "apps", file) or (plugin_id,),
        frontend=frontend,
        contracts=_str_tuple(data, "contracts", file),
        modules=_str_tuple(data, "modules", file),
        requires=_str_tuple(data, "requires", file),
        root=file.parent,
    )


# ---------------------------------------------------------------- 校验


def _version_problems(manifest: PluginManifest, host_version: str) -> list[str]:
    """版本号与 host 约束（PEP 440；宿主版本未知时跳过比对）。"""
    from packaging.specifiers import InvalidSpecifier, SpecifierSet
    from packaging.version import InvalidVersion, Version

    problems: list[str] = []
    try:
        Version(manifest.version)
    except InvalidVersion:
        problems.append(f"version {manifest.version!r} 不是合法的 PEP 440 版本号（形如 '0.1.0'）")
    host_spec = manifest.host.strip()
    if not host_spec:
        return problems
    try:
        specifier = SpecifierSet(host_spec)
    except InvalidSpecifier:
        problems.append(f"host {manifest.host!r} 不是合法的版本约束（形如 '>=5.1,<6'）")
        return problems
    if not host_version:
        return problems
    try:
        host = Version(host_version)
    except InvalidVersion:
        problems.append(f"宿主版本号 {host_version!r} 不可解析，无法校验 host 约束 {host_spec}")
        return problems
    if not specifier.contains(host, prereleases=True):
        problems.append(f"host 约束 {host_spec} 不包含当前宿主版本 {host_version}")
    return problems


def _contract_problems(manifest: PluginManifest) -> list[str]:
    return [
        f"contracts 中的 {name!r} 未在 common.contracts 声明（契约面不因插件扩大）"
        for name in manifest.contracts
        if name not in _DECLARED_CONTRACTS
    ]


def _extension_problems(extensions: Any) -> list[str]:
    """前端扩展目录必须是 ``src/extensions/`` 下的安全相对路径。"""
    if extensions in (None, ""):
        return []
    if not isinstance(extensions, str):
        return ["frontend.extensions 必须是字符串（相对宿主 src/extensions/ 的目录）"]
    normalized = extensions.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return [f"frontend.extensions {extensions!r} 必须是相对路径（形如 'my-plugin'）"]
    if ".." in normalized.split("/"):
        return [f"frontend.extensions {extensions!r} 不允许包含 '..'（不得逃出宿主 src/extensions/）"]
    return []


def validate_manifest(manifest: PluginManifest, host_version: str) -> list[str]:
    """校验清单内容，返回问题清单（空 = 合法）；不做任何 I/O。

    ``host_version`` 为空串表示「宿主版本未知」：``host`` 语法仍校验，版本区间
    比对跳过（由调用方给一次告警）。
    """
    problems: list[str] = []
    if not _NAME_PATTERN.match(manifest.id):
        problems.append(f"id {manifest.id!r} 不合法：须匹配 ^[a-z][a-z0-9_]*$")
    if not manifest.apps:
        problems.append("apps 不能为空：至少声明一个插件 app（app label）")
    problems.extend(
        f"apps 中的 {app!r} 不合法：须匹配 ^[a-z][a-z0-9_]*$" for app in manifest.apps if not _NAME_PATTERN.match(app)
    )
    problems.extend(_version_problems(manifest, host_version))
    problems.extend(_contract_problems(manifest))
    problems.extend(_extension_problems(manifest.frontend.get("extensions")))
    return problems


# ---------------------------------------------------------------- 发现


def _package_dir(app_label: str) -> Path | None:
    """按 app label 定位插件包目录：已安装 app 优先，其次按模块可导入性探测。"""
    from django.apps import apps as django_apps

    try:
        config = django_apps.get_app_config(app_label)
    except LookupError:
        config = None
    if config is not None:
        return Path(config.path)
    from importlib.util import find_spec

    try:
        spec = find_spec(app_label)
    except (ImportError, ValueError):  # 非法模块名 / 父包缺失
        return None
    if spec is None:
        return None
    locations = list(spec.submodule_search_locations or ())
    if locations:
        return Path(locations[0])
    return Path(spec.origin).parent if spec.origin else None


def _resolve_entry_point_manifest(entry_point: Any) -> Path | None:
    """加载清单提供方并归一为存在的清单文件路径（提供方返回路径对象 / 字符串）。"""
    provider = entry_point.load()
    value = provider() if callable(provider) else provider
    if not isinstance(value, (str, os.PathLike)):
        return None
    candidate = Path(value)
    return candidate if candidate.is_file() else None


def iter_entry_point_manifests() -> Iterator[tuple[str, Path]]:
    """遍历 ``xadmin.plugins`` entry points，产出 ``(条目名, 清单路径)``。

    提供方（如 ``my_notes:plugin_manifest``）返回 ``plugin.json`` 路径；单个坏入口点
    （加载失败 / 返回值不可用 / 文件不存在）记录告警后跳过，不拖垮其余插件。
    """
    from importlib.metadata import entry_points

    for entry_point in entry_points(group=PLUGIN_ENTRY_POINT_GROUP):
        name = str(getattr(entry_point, "name", "") or "")
        try:
            path = _resolve_entry_point_manifest(entry_point)
        except (ImportError, AttributeError, TypeError, OSError, ValueError) as exc:
            logger.warning(f"插件入口点 {name or entry_point}（{PLUGIN_ENTRY_POINT_GROUP}）加载失败，已跳过：{exc}")
            continue
        if path is None:
            continue
        yield name, path


def _entry_point_manifest_path(app_label: str) -> Path | None:
    for name, path in iter_entry_point_manifests():
        if name == app_label:
            return path
    return None


def plugin_manifest_path(app_label: str) -> Path | None:
    """按 app label 找清单文件（已安装 app / 可导入包 → ``xadmin.plugins`` entry points）。

    入口点回退让「已装包但未注册 ``XADMIN_APPS``（无法 import）」的插件也能被
    ``doctor --plugin <id>`` / ``plugin_install <app label>`` 定位。
    """
    directory = _package_dir(app_label)
    if directory is not None:
        candidate = directory / MANIFEST_FILENAME
        if candidate.is_file():
            return candidate
    return _entry_point_manifest_path(app_label)


def iter_installed_manifest_files() -> Iterator[tuple[str, Path]]:
    """遍历已安装 app 的清单文件，产出 ``(app label, 清单路径)``（无清单的 app 跳过）。"""
    from django.apps import apps as django_apps

    seen: set[Path] = set()
    for config in django_apps.get_app_configs():
        candidate = Path(config.path) / MANIFEST_FILENAME
        if not candidate.is_file():
            continue
        resolved = candidate.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        yield config.label, candidate


def iter_manifest_files() -> Iterator[tuple[str, Path]]:
    """遍历全部可发现清单：已安装 app 优先，其次 ``xadmin.plugins`` entry points。

    按清单解析后的真实路径去重（同一插件两种方式都可见时只产出一次）。
    """
    seen: set[Path] = set()
    for label, path in chain(iter_installed_manifest_files(), iter_entry_point_manifests()):
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        yield label, path


def discover_manifests() -> list[PluginManifest]:
    """全部可发现插件清单（已安装 app + ``xadmin.plugins`` entry points，按路径去重）。

    内置 app / 内核没有 ``plugin.json`` 自然跳过；清单存在但无法解析时抛
    ``PluginManifestError``（发现期不静默吞掉坏清单，启动期自检需要它来报错）。
    """
    return [load_manifest(path) for _label, path in iter_manifest_files()]


# ---------------------------------------------------------------- 启动期自检


def host_version() -> str:
    """宿主版本号（``settings.VERSION``，事实源 ``server/const.py``；未提供 = 空串）。"""
    return str(kernel_setting("VERSION") or "").strip()


def _strict_enabled() -> bool:
    return os.environ.get(STRICT_ENV, "").strip().lower() in _TRUE_VALUES


def validate_installed_plugins() -> list[str]:
    """启动期校验可发现插件清单（已安装 app + ``xadmin.plugins`` entry points），返回告警清单（已写日志）。

    - 默认（宽松）：坏清单只返回并记录告警，不阻断宿主启动——插件坏了不该让
      宿主 `manage.py` 全线不可用；诊断入口是 ``manage.py doctor --plugin <id>``；
    - ``XADMIN_PLUGIN_STRICT=1``：存在错误即抛 ``ImproperlyConfigured``（交付验收
      / CI 里把「插件与宿主不兼容」变成启动失败）。
    """
    warnings: list[str] = []
    current = host_version()
    if not current:
        warnings.append("宿主未提供 settings.VERSION：跳过插件清单的 host 版本校验")
    errors: list[str] = []
    for label, path in iter_manifest_files():
        try:
            manifest = load_manifest(path)
        except PluginManifestError as exc:
            errors.append(f"插件 {label}：{exc}")
            continue
        errors.extend(f"插件 {manifest.id}：{problem}" for problem in validate_manifest(manifest, current))
    if errors and _strict_enabled():
        raise ImproperlyConfigured(f"插件清单校验失败（{STRICT_ENV}=1 严格模式）：\n  - " + "\n  - ".join(errors))
    for problem in [*errors, *warnings]:
        logger.warning(problem)
    return [*errors, *warnings]
