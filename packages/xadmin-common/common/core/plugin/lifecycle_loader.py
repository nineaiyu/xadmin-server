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
代码且不污染其他版本；加载时把入口源码文本挂在模块属性 ``MODULE_SOURCE_ATTR`` 上，
供热切换回滚按源码快照编译出全新的 generation 模块；卸载时移除生成模块及其子模块缓存。
"""

from __future__ import annotations

import importlib.util
import re
import sys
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


def load_plugin_module(
    file_path: Path,
    package_id: str,
    generation: int,
    *,
    source: str | None = None,
) -> types.ModuleType:
    """从磁盘（或给定源码快照）加载插件模块（唯一模块名；异常包装为 ``PluginLoadError``）。

    ``source`` 非 ``None`` 时不再读磁盘，直接按快照源码 ``compile + exec`` 生成全新
    generation 模块（回滚重建旧版本用）；加载成功后源码文本写入
    ``MODULE_SOURCE_ATTR``，供后续热切换留存旧版本快照。
    """
    module_name = module_name_for(package_id, generation)
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise PluginLoadError(package_id, f"无法创建模块规范：{file_path}", stage="import")
    try:
        text = source if source is not None else file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PluginLoadError(package_id, f"无法读取插件模块 {file_path}：{exc}", stage="import") from exc
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        exec(compile(text, str(file_path), "exec"), module.__dict__)  # noqa: S102 插件源码按约定动态加载
    except Exception as exc:  # noqa: BLE001 第三方插件模块导入边界：统一包装为可回滚的加载失败
        _drop_sys_modules(module_name)
        raise PluginLoadError(
            package_id,
            f"模块 {file_path} 导入失败：{type(exc).__name__}: {exc}",
            stage="import",
        ) from exc
    setattr(module, MODULE_SOURCE_ATTR, text)
    return module


def unload_plugin_module(module_name: str) -> int:
    """移除生成模块及其子模块缓存（幂等；返回移除的模块数）。"""
    if not module_name:
        return 0
    return _drop_sys_modules(module_name)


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
