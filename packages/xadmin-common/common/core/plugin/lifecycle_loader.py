#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件入口模块的发现、动态导入与卸载清理（生命周期加载器）.

插件作者契约（模块入口查找顺序）：

1. ``PluginDescriptor.module`` 显式指定的模块文件（存在但缺失即加载失败）；
2. ``<root>/plugin.py``；
3. ``<root>/<package-id>/plugin.py``；
4. ``<root>/<manifest.backend.apps[0]>/plugin.py``。

自动候选均不存在时返回 ``None``：声明式插件（仅清单 / 种子 / 静态声明）允许没有
运行时模块，以空上下文完成 load / enable。

模块导入使用 ``importlib.util.spec_from_file_location`` + 每次递增 generation 的
唯一模块名（``_xadmin_runtime_plugin_<id>_<generation>``），保证热更新重新读取磁盘
代码且不污染其他版本；入口模块以独立 package 形式执行（带 ``__path__`` 指向入口目录），
并把入口目录 / 插件根目录在加载期间临时加入 ``sys.path``，因此同目录辅助模块的
``from .helper import ...`` 与 ``import helper`` 都能在进程内与子进程解析；已导入的
辅助模块随生成模块一起在卸载 / 重载时清理（绝对导入的顶层模块按对象身份清理，避免
新版本同名辅助模块被旧版本卸载误删）。加载时把入口源码文本挂在模块属性
``MODULE_SOURCE_ATTR`` 上，供热切换回滚按源码快照重建全新 generation 模块。
"""

from __future__ import annotations

import importlib.util
import re
import sys
import threading
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from common.core.plugin.lifecycle_errors import PluginLoadError

#: 默认入口文件名
PLUGIN_MODULE_FILENAME = "plugin.py"
#: 模块名安全化：非字母数字下划线替换为下划线
_SAFE_MODULE_ID = re.compile(r"[^0-9A-Za-z_]")
#: 运行时插件模块名前缀
RUNTIME_MODULE_PREFIX = "_xadmin_runtime_plugin_"
#: 加载时保留的入口源码属性名（回滚源码快照优先来源）
MODULE_SOURCE_ATTR = "__xadmin_plugin_source__"
#: 快照加载时挂在模块上的物化临时目录属性名（卸载时清理）
MODULE_SNAPSHOT_DIR_ATTR = "__xadmin_snapshot_dir__"
#: 加载时挂在模块上的所属 package id / 顶层辅助模块属性名
_MODULE_PACKAGE_ATTR = "__xadmin_plugin_package_id__"
_MODULE_HELPERS_ATTR = "__xadmin_plugin_helpers__"

#: 导入隔离状态（按 package 记录绝对导入的顶层辅助模块；按模块记录对象身份）
_IMPORT_LOCK = threading.RLock()
_PACKAGE_MODULES: dict[str, list[str]] = {}
_MODULE_HELPERS: dict[str, list[tuple[str, types.ModuleType]]] = {}


def module_name_for(package_id: str, generation: int) -> str:
    """生成本次加载的唯一模块名（不同 generation 互不冲突）。"""
    safe = _SAFE_MODULE_ID.sub("_", package_id or "plugin")
    return f"{RUNTIME_MODULE_PREFIX}{safe}_{generation}"


def _explicit_module_candidates(root: Path, module: str) -> list[Path]:
    raw = Path(module)
    if raw.is_absolute():
        candidates = [raw]
    else:
        candidates = [root / raw]
        if not raw.suffix:
            candidates.extend([root / f"{module}.py", root / raw / PLUGIN_MODULE_FILENAME])
    return candidates


def resolve_module_file(
    root: Path,
    *,
    package_id: str,
    backend_apps: tuple[str, ...] = (),
    module: str = "",
) -> Path | None:
    """按约定查找插件入口文件；显式指定 ``module`` 但缺失时抛 ``PluginLoadError``。"""
    base = Path(root)
    if module:
        for candidate in _explicit_module_candidates(base, module):
            if candidate.is_file():
                return candidate
        raise PluginLoadError(package_id, f"指定的插件模块文件不存在：{module}", stage="resolve")
    candidates = [base / PLUGIN_MODULE_FILENAME, base / package_id / PLUGIN_MODULE_FILENAME]
    if backend_apps:
        candidates.append(base / backend_apps[0] / PLUGIN_MODULE_FILENAME)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _drop_sys_modules(module_name: str) -> int:
    names = [name for name in list(sys.modules) if name == module_name or name.startswith(f"{module_name}.")]
    for name in names:
        sys.modules.pop(name, None)
    return len(names)


def _drop_name_tree(name: str) -> int:
    return _drop_sys_modules(name)


def _module_under(module: object, dirs: list[Path]) -> bool:
    """模块文件 / 包路径是否位于给定插件目录下（辅助模块识别与冲突清理）。"""
    candidates: list[str] = []
    file_value = getattr(module, "__file__", None)
    if isinstance(file_value, str) and file_value:
        candidates.append(file_value)
    path_value = getattr(module, "__path__", None)
    if path_value:
        try:
            candidates.extend(str(item) for item in path_value)
        except TypeError:
            pass
    if not candidates:
        return False
    for candidate in candidates:
        try:
            resolved = Path(candidate).resolve()
        except OSError:
            continue
        for directory in dirs:
            try:
                if resolved.is_relative_to(directory.resolve()):
                    return True
            except OSError:
                continue
    return False


def _pop_package_modules(package_id: str, search_dirs: list[Path]) -> dict[str, types.ModuleType]:
    """弹出上一版本该插件导入的顶层辅助模块（保留对象供失败恢复）。"""
    saved: dict[str, types.ModuleType] = {}
    for name in list(_PACKAGE_MODULES.get(package_id, ())):
        module = sys.modules.pop(name, None)
        if module is not None:
            saved[name] = module
    for name, module in list(sys.modules.items()):
        if name in saved or name.startswith(RUNTIME_MODULE_PREFIX):
            continue
        if _module_under(module, search_dirs):
            saved[name] = sys.modules.pop(name)
    return saved


def _collect_new_modules(before: set[str], search_dirs: list[Path]) -> list[str]:
    helpers: list[str] = []
    for name, module in list(sys.modules.items()):
        if name in before or name.startswith(RUNTIME_MODULE_PREFIX):
            continue
        if _module_under(module, search_dirs):
            helpers.append(name)
    return sorted(helpers)


def _restore_failed_load(
    package_id: str,
    module_name: str,
    saved: dict[str, types.ModuleType],
    old_tracked: list[str],
    new_helper_names: list[str],
) -> None:
    _drop_sys_modules(module_name)
    for name in new_helper_names:
        _drop_name_tree(name)
    sys.modules.update(saved)
    _PACKAGE_MODULES[package_id] = old_tracked
    _MODULE_HELPERS.pop(module_name, None)


def load_plugin_module(
    file_path: Path,
    package_id: str,
    generation: int,
    *,
    source: str | None = None,
    plugin_root: Path | None = None,
) -> types.ModuleType:
    """从磁盘（或给定源码快照）加载插件模块（唯一模块名；异常包装为 ``PluginLoadError``）。

    ``source`` 非 ``None`` 时不再读磁盘，直接按快照源码 ``compile + exec`` 生成全新
    generation 模块（回滚重建旧版本用）；``plugin_root`` 指定插件根目录（缺省取入口
    所在目录），用于导入搜索与辅助模块识别。加载成功后源码文本写入
    ``MODULE_SOURCE_ATTR``，供后续热切换留存旧版本快照。
    """
    module_name = module_name_for(package_id, generation)
    path = Path(file_path)
    root = Path(plugin_root) if plugin_root is not None else path.parent
    search_dirs: list[Path] = []
    for directory in (path.parent, root):
        if directory not in search_dirs:
            search_dirs.append(directory)
    with _IMPORT_LOCK:
        old_tracked = list(_PACKAGE_MODULES.get(package_id, ()))
        saved = _pop_package_modules(package_id, search_dirs)
        before = set(sys.modules)
        inserted = [str(directory) for directory in search_dirs if str(directory) not in sys.path]
        sys.path[0:0] = inserted
        previous_dont_write_bytecode = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        restored = False
        try:
            try:
                text = source if source is not None else path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise PluginLoadError(package_id, f"无法读取插件模块 {path}：{exc}", stage="import") from exc
            spec = importlib.util.spec_from_file_location(
                module_name,
                path,
                submodule_search_locations=[str(path.parent)],
            )
            if spec is None or spec.loader is None:
                raise PluginLoadError(package_id, f"无法创建模块规范：{path}", stage="import")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                exec(compile(text, str(path), "exec"), module.__dict__)  # noqa: S102 插件源码按约定动态加载
            except Exception as exc:  # noqa: BLE001 第三方插件模块导入边界：统一包装为可回滚的加载失败
                helpers = _collect_new_modules(before, search_dirs)
                _restore_failed_load(package_id, module_name, saved, old_tracked, helpers)
                restored = True
                raise PluginLoadError(
                    package_id,
                    f"模块 {path} 导入失败：{type(exc).__name__}: {exc}",
                    stage="import",
                ) from exc
            helpers = _collect_new_modules(before, search_dirs)
            helper_objects = [(name, sys.modules[name]) for name in helpers if name in sys.modules]
            _MODULE_HELPERS[module_name] = helper_objects
            _PACKAGE_MODULES[package_id] = helpers
            setattr(module, MODULE_SOURCE_ATTR, text)
            setattr(module, _MODULE_PACKAGE_ATTR, package_id)
            setattr(module, _MODULE_HELPERS_ATTR, tuple(helpers))
            return module
        except BaseException:
            if not restored:
                _restore_failed_load(
                    package_id, module_name, saved, old_tracked, _collect_new_modules(before, search_dirs)
                )
            raise
        finally:
            sys.dont_write_bytecode = previous_dont_write_bytecode
            for text_entry in inserted:
                try:
                    sys.path.remove(text_entry)
                except ValueError:
                    pass


def unload_plugin_module(module_name: str) -> int:
    """移除生成模块及其子模块 / 辅助模块缓存，并清理快照临时目录（幂等；返回移除数）。"""
    if not module_name:
        return 0
    module = sys.modules.get(module_name)
    snapshot_dir = getattr(module, MODULE_SNAPSHOT_DIR_ATTR, "") if module is not None else ""
    removed = _drop_sys_modules(module_name)
    with _IMPORT_LOCK:
        for name, helper in _MODULE_HELPERS.pop(module_name, []):
            if sys.modules.get(name) is helper:
                removed += _drop_name_tree(name)
    if isinstance(snapshot_dir, str) and snapshot_dir:
        from common.core.plugin.lifecycle_snapshot_store import cleanup_snapshot_dir

        cleanup_snapshot_dir(Path(snapshot_dir))
    return removed


def restore_plugin_module(module: types.ModuleType) -> None:
    """把保留在内存中的旧版本模块重新放回 ``sys.modules``（兼容保留；回滚已改用源码快照重建）。"""
    name = getattr(module, "__name__", "")
    if isinstance(name, str) and name:
        sys.modules[name] = module


def get_callback(module: types.ModuleType | None, name: str) -> Callable[..., Any] | None:
    """取模块导出的回调函数（不存在或不可调用返回 ``None``）。"""
    if module is None:
        return None
    value = getattr(module, name, None)
    if callable(value):
        return cast(Callable[..., Any], value)
    return None
