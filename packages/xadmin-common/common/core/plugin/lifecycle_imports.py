#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件模块隔离导入：不修改全局 ``sys.path`` / ``sys.meta_path`` 的私有导入上下文。

入口模块与同目录 / 插件根辅助模块都在私有模块命名空间
（``_xadmin_runtime_plugin_<id>_<gen>`` 及其子模块）下由本上下文直接编译执行：

- 模块的 ``__builtins__.__import__`` 被替换为上下文解析器：绝对导入优先在插件根 / 入口
  目录解析（命中即加载私有副本），未命中回落宿主标准导入；相对导入在同一私有命名空间内
  解析；辅助模块自身的导入同样沿用该解析器；
- 不向全局 ``sys.path`` / ``sys.meta_path`` 写入任何条目，插件目录不会暴露给宿主其他线程；
- 插件绝对导入的顶层模块使用私有命名空间副本，不与宿主的同名顶层模块或其他插件的同名
  辅助模块共享 ``sys.modules`` 缓存；
- 源码由本模块直接 ``compile + exec``，不经过会写字节码缓存的源文件加载器，因此不产生
  ``.pyc``；卸载时按模块名前缀清理全部私有模块。
"""

from __future__ import annotations

import builtins
import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

#: 绝对导入私有根包的名称后缀（形如 ``<entry_module>.__xadmin_abs__``）
ABS_ROOT_NAME = "__xadmin_abs__"


class _NotPluginModule(Exception):
    """顶层模块名不存在于插件目录：交由宿主标准导入处理。"""


def _find_part(directories: list[Path], part: str) -> tuple[Path, bool, list[Path]] | None:
    for directory in directories:
        package_dir = directory / part
        init_file = package_dir / "__init__.py"
        if init_file.is_file():
            return init_file, True, [package_dir]
        module_file = directory / f"{part}.py"
        if module_file.is_file():
            return module_file, False, []
    return None


def _builtins_with_import(importer: Any) -> dict[str, Any]:
    namespace = dict(vars(builtins))
    namespace["__import__"] = importer
    return namespace


class PluginImportContext:
    """一次插件加载的隔离导入上下文（仅由 ``lifecycle_loader`` 创建）。"""

    def __init__(
        self,
        package_id: str,
        module_name: str,
        entry_path: Path,
        search_dirs: list[Path],
    ) -> None:
        self.package_id = package_id
        self.module_name = module_name
        self.entry_path = Path(entry_path)
        self.search_dirs = list(search_dirs)
        self.abs_root = f"{module_name}.{ABS_ROOT_NAME}"
        self.package_dirs: dict[str, list[Path]] = {module_name: [self.entry_path.parent]}
        self.created: list[str] = []

    def custom_builtins(self) -> dict[str, Any]:
        """返回带上下文 ``__import__`` 的模块 ``__builtins__`` 字典。"""
        return _builtins_with_import(self.import_module)

    def _ensure_abs_root(self) -> types.ModuleType:
        existing = sys.modules.get(self.abs_root)
        if isinstance(existing, types.ModuleType):
            return existing
        module = types.ModuleType(self.abs_root)
        module.__package__ = self.abs_root
        module.__path__ = [str(item) for item in self.search_dirs]
        module.__dict__["__builtins__"] = self.custom_builtins()
        sys.modules[self.abs_root] = module
        self.package_dirs[self.abs_root] = list(self.search_dirs)
        self.created.append(self.abs_root)
        return module

    def _set_parent_attr(self, parent_name: str, child_name: str, module: types.ModuleType) -> None:
        parent = sys.modules.get(parent_name)
        if isinstance(parent, types.ModuleType):
            setattr(parent, child_name, module)

    def _drop_tree(self, name: str) -> None:
        for item in [key for key in list(sys.modules) if key == name or key.startswith(f"{name}.")]:
            sys.modules.pop(item, None)
        for item in [key for key in list(self.package_dirs) if key == name or key.startswith(f"{name}.")]:
            self.package_dirs.pop(item, None)
        self.created = [item for item in self.created if item != name and not item.startswith(f"{name}.")]

    def _load_file(
        self,
        private_name: str,
        file_path: Path,
        *,
        is_package: bool,
        parent_name: str,
    ) -> types.ModuleType:
        existing = sys.modules.get(private_name)
        if isinstance(existing, types.ModuleType):
            return existing
        try:
            text = Path(file_path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ImportError(f"无法读取插件模块 {file_path}：{exc}") from exc
        directory = str(Path(file_path).parent)
        spec = importlib.util.spec_from_file_location(
            private_name,
            str(file_path),
            submodule_search_locations=[directory] if is_package else None,
        )
        module = importlib.util.module_from_spec(spec) if spec is not None else types.ModuleType(private_name)
        module.__file__ = str(file_path)
        module.__package__ = private_name if is_package else parent_name
        if is_package:
            module.__path__ = [directory]
            self.package_dirs[private_name] = [Path(directory)]
        module.__dict__["__builtins__"] = self.custom_builtins()
        sys.modules[private_name] = module
        self.created.append(private_name)
        self._set_parent_attr(parent_name, private_name.rsplit(".", 1)[-1], module)
        try:
            exec(compile(text, str(file_path), "exec"), module.__dict__)  # noqa: S102 插件源码按约定动态加载
        except BaseException:
            self._drop_tree(private_name)
            raise
        return module

    def _load_chain(
        self,
        base_name: str,
        base_dirs: list[Path],
        parts: list[str],
        full_name: str,
    ) -> types.ModuleType:
        current_dirs = base_dirs
        parent_name = base_name
        module: types.ModuleType | None = sys.modules.get(base_name)
        for index, part in enumerate(parts):
            found = _find_part(current_dirs, part)
            if found is None:
                raise ModuleNotFoundError(f"No module named {full_name!r}", name=full_name)
            file_path, is_package, next_dirs = found
            if index < len(parts) - 1 and not is_package:
                raise ModuleNotFoundError(f"No module named {full_name!r}", name=full_name)
            private_name = f"{parent_name}.{part}"
            module = self._load_file(
                private_name,
                file_path,
                is_package=is_package,
                parent_name=parent_name,
            )
            parent_name = private_name
            current_dirs = next_dirs
        if module is None:  # pragma: no cover - parts 非空时必经加载分支
            raise ModuleNotFoundError(f"No module named {full_name!r}", name=full_name)
        return module

    def _ensure_fromlist(self, target: types.ModuleType, fromlist: Any) -> None:
        if not fromlist:
            return
        package_name = getattr(target, "__name__", "")
        dirs = self.package_dirs.get(package_name)
        if not dirs:
            return
        for item in fromlist:
            if not isinstance(item, str) or item == "*" or not item.isidentifier() or hasattr(target, item):
                continue
            try:
                self._load_chain(package_name, dirs, [item], f"{package_name}.{item}")
            except ModuleNotFoundError:
                continue

    def _handle_absolute(self, name: str, fromlist: Any) -> types.ModuleType:
        parts = name.split(".")
        if not all(part.isidentifier() for part in parts):
            raise _NotPluginModule(name)
        if _find_part(self.search_dirs, parts[0]) is None:
            raise _NotPluginModule(name)
        self._ensure_abs_root()
        target = self._load_chain(self.abs_root, self.search_dirs, parts, name)
        self._ensure_fromlist(target, fromlist)
        if fromlist:
            return target
        top_name = f"{self.abs_root}.{parts[0]}"
        return sys.modules.get(top_name, target)

    def _resolve_base_package(self, package: str, level: int) -> tuple[str, list[Path]]:
        parts = package.split(".")
        if level > len(parts):
            raise ImportError("attempted relative import beyond top-level package")
        base_name = ".".join(parts[: len(parts) - (level - 1)])
        dirs = self.package_dirs.get(base_name)
        if dirs:
            return base_name, dirs
        module = sys.modules.get(base_name)
        path_value = getattr(module, "__path__", None)
        if path_value:
            return base_name, [Path(item) for item in path_value]
        raise ModuleNotFoundError(f"No module named {base_name!r}", name=base_name)

    def _handle_relative(
        self,
        name: str,
        globals_dict: dict[str, Any],
        fromlist: Any,
        level: int,
    ) -> types.ModuleType:
        package = globals_dict.get("__package__") or ""
        if not isinstance(package, str) or not package:
            raise ImportError("attempted relative import with no known parent package")
        base_name, base_dirs = self._resolve_base_package(package, level)
        base_module = sys.modules.get(base_name)
        if not isinstance(base_module, types.ModuleType):
            raise ModuleNotFoundError(f"No module named {base_name!r}", name=base_name)
        if not name:
            self._ensure_fromlist(base_module, fromlist)
            return base_module
        target = self._load_chain(base_name, base_dirs, name.split("."), f"{base_name}.{name}")
        self._ensure_fromlist(target, fromlist)
        return target

    def import_module(
        self,
        name: str,
        globals: dict[str, Any] | None = None,
        locals: dict[str, Any] | None = None,
        fromlist: Any = None,
        level: int = 0,
    ) -> Any:
        """替换模块 ``__import__``：插件目录可解析则私有加载，否则回落宿主标准导入。"""
        if level > 0:
            return self._handle_relative(name, globals or {}, fromlist, level)
        if level == 0 and isinstance(name, str) and name:
            try:
                return self._handle_absolute(name, fromlist)
            except _NotPluginModule:
                pass
        return builtins.__import__(name, globals, locals, fromlist, level)

    def cleanup(self) -> None:
        """清理本次上下文创建的私有模块（失败回滚 / 卸载兜底），幂等。"""
        for name in sorted(self.created, key=len, reverse=True):
            self._drop_tree(name)
        self.package_dirs = {self.module_name: [self.entry_path.parent]}
