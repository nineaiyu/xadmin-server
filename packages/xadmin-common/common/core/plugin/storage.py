#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 插件 JSON 数据存储抽象与声明式种子（``context.storage``）.

为 runtime 插件（无需 Django 迁移的形态）提供按 ``(package_id, collection, key)``
隔离的 JSON 记录存储与幂等种子能力，与 Django 模型 / 迁移（installed 形态）并行：

- :class:`StorageBackend`：后端抽象（``get`` / ``set`` / ``delete`` / ``list`` /
  ``clear`` / ``seed``）；默认进程级后端为 :class:`InMemoryStorageBackend`
  （线程安全 + 深拷贝隔离），宿主可通过 :func:`register_storage_backend` 注入
  持久化实现（如 ``devtools`` 的 Django ORM 后端）；
- :class:`PluginStorage`：面向插件的门面，绑定 ``package_id`` 与安全上下文，
  读操作校验 ``data.read``、写操作校验 ``data.write``；校验 collection（≤128）/
  key（≤255）非空字符串与 data 可 JSON 序列化；读写均与调用方数据深拷贝隔离；
- :func:`normalize_seed_items`：种子项校验（按 ``key_field`` 取 key，缺字段抛
  ``ValueError``），供各后端复用；
- :func:`load_declared_seeds`：按清单 ``runtime.seeds`` 声明顺序读取插件根内种子文件并
  幂等灌入（宿主受信操作，不经插件权限校验）；
- :meth:`StorageBackend.clear_package` / :meth:`StorageBackend.count_package`：按包
  （可选限定集合）统计 / 清理存储，供显式清理 CLI 使用；
- :class:`StorageContextMixin`：为 ``PluginContext`` 提供延迟创建的 ``storage``
  属性；清理插件上下文**不会**清空存储数据（数据持久化语义独立于插件禁用 / 卸载，
  需要清空时显式调用 ``storage.clear(collection)``）。

本模块不导入 ``context`` 以避免循环依赖。
"""

from __future__ import annotations

import copy
import json
import re
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from common.core.plugin.permissions import (
    DATA_READ,
    DATA_WRITE,
    PluginSecurityContext,
    require_permission,
    security_scope,
)

#: collection 最大长度（与 ``RuntimePluginRecord.collection`` 一致）
MAX_COLLECTION_LENGTH = 128
#: key 最大长度（与 ``RuntimePluginRecord.record_key`` 一致）
MAX_KEY_LENGTH = 255

#: 单条记录（JSON 对象）
StorageRecord = dict[str, Any]
#: 记录列表（``{"key": ..., "data": ...}``）
StorageRecordList = list[StorageRecord]
#: 内存后端记录槽位（package_id, collection, key）
_RecordSlot = tuple[str, str, str]
#: 内存后端槽位列表
_SlotList = list[_RecordSlot]


def _validate_identifier(value: Any, *, field: str, max_length: int) -> str:
    """校验非空字符串标识并返回原名（空 / 纯空白 / 超长抛 ``ValueError``）。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是非空字符串，收到 {value!r}")
    if len(value) > max_length:
        raise ValueError(f"{field} 长度不能超过 {max_length}（当前 {len(value)}）")
    return value


def validate_collection_name(collection: Any) -> str:
    """校验集合名：非空字符串且长度不超过 128。"""
    return _validate_identifier(collection, field="collection", max_length=MAX_COLLECTION_LENGTH)


def validate_record_key(key: Any) -> str:
    """校验记录键：非空字符串且长度不超过 255。"""
    return _validate_identifier(key, field="key", max_length=MAX_KEY_LENGTH)


def validate_record_data(data: Any) -> StorageRecord:
    """校验记录数据：必须是 dict 且可 JSON 序列化（否则抛 ``ValueError``）。"""
    if not isinstance(data, dict):
        raise ValueError(f"data 必须是 dict（JSON 对象），收到 {type(data).__name__}")
    try:
        json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"data 必须可 JSON 序列化：{exc}") from exc
    return data


def validate_pagination(limit: Any, offset: Any) -> None:
    """校验分页参数：非负整数（``bool`` 视为非法）。"""
    for name, value in (("limit", limit), ("offset", offset)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} 必须是非负整数，收到 {value!r}")


def normalize_seed_items(
    items: Iterable[Mapping[str, Any]],
    key_field: str = "key",
) -> list[tuple[str, StorageRecord]]:
    """校验并规整种子项，返回 ``(key, data)`` 列表（data 为完整种子项）。"""
    if not isinstance(key_field, str) or not key_field.strip():
        raise ValueError(f"key_field 必须是非空字符串，收到 {key_field!r}")
    if isinstance(items, (str, bytes, Mapping)) or not isinstance(items, Iterable):
        raise ValueError("items 必须是 dict 序列")
    normalized: list[tuple[str, StorageRecord]] = []
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise ValueError(f"seed 项[{index}] 必须是 dict，收到 {type(item).__name__}")
        if key_field not in item:
            raise ValueError(f"seed 项[{index}] 缺少键字段 {key_field!r}")
        key = validate_record_key(item[key_field])
        normalized.append((key, validate_record_data(dict(item))))
    return normalized


class StorageBackend(ABC):
    """插件 JSON 存储后端抽象（按 ``(package_id, collection, key)`` 隔离）。"""

    @abstractmethod
    def get(self, package_id: str, collection: str, key: str) -> StorageRecord | None:
        """读取单条记录，不存在返回 ``None``。"""

    @abstractmethod
    def set(self, package_id: str, collection: str, key: str, data: StorageRecord) -> None:
        """写入 / 覆盖单条记录。"""

    @abstractmethod
    def delete(self, package_id: str, collection: str, key: str) -> bool:
        """删除单条记录，返回是否确有删除。"""

    @abstractmethod
    def list(
        self,
        package_id: str,
        collection: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> StorageRecordList:
        """按 key 升序分页列出集合记录（``{"key": ..., "data": ...}``）。"""

    @abstractmethod
    def clear(self, package_id: str, collection: str) -> int:
        """清空集合，返回删除数量。"""

    @abstractmethod
    def seed(
        self,
        package_id: str,
        collection: str,
        items: Iterable[Mapping[str, Any]],
        *,
        key_field: str = "key",
        overwrite: bool = False,
    ) -> int:
        """幂等灌入种子项，返回新增 / 写入数量。"""

    def clear_package(self, package_id: str, collection: str | None = None) -> int:
        """清理包内全部集合（或指定集合）的记录，返回删除数量（后端按需实现）。"""
        raise NotImplementedError(f"{type(self).__name__} 未实现 clear_package")

    def count_package(self, package_id: str, collection: str | None = None) -> int:
        """统计包内全部集合（或指定集合）的记录数（后端按需实现）。"""
        raise NotImplementedError(f"{type(self).__name__} 未实现 count_package")


class InMemoryStorageBackend(StorageBackend):
    """进程内内存存储后端（线程安全；读写均深拷贝，外部修改不影响存储）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[tuple[str, str, str], StorageRecord] = {}

    def get(self, package_id: str, collection: str, key: str) -> StorageRecord | None:
        validate_collection_name(collection)
        validate_record_key(key)
        with self._lock:
            value = self._records.get((package_id, collection, key))
            return copy.deepcopy(value) if value is not None else None

    def set(self, package_id: str, collection: str, key: str, data: StorageRecord) -> None:
        validate_collection_name(collection)
        validate_record_key(key)
        validated = validate_record_data(data)
        with self._lock:
            self._records[(package_id, collection, key)] = copy.deepcopy(validated)

    def delete(self, package_id: str, collection: str, key: str) -> bool:
        validate_collection_name(collection)
        validate_record_key(key)
        with self._lock:
            return self._records.pop((package_id, collection, key), None) is not None

    def list(
        self,
        package_id: str,
        collection: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> StorageRecordList:
        validate_collection_name(collection)
        validate_pagination(limit, offset)
        with self._lock:
            keys = sorted(key for (pkg, coll, key) in self._records if pkg == package_id and coll == collection)
            selected = keys[offset : offset + limit]
            return [
                {"key": key, "data": copy.deepcopy(self._records[(package_id, collection, key)])} for key in selected
            ]

    def clear(self, package_id: str, collection: str) -> int:
        validate_collection_name(collection)
        with self._lock:
            doomed = [slot for slot in self._records if slot[0] == package_id and slot[1] == collection]
            for slot in doomed:
                del self._records[slot]
            return len(doomed)

    def seed(
        self,
        package_id: str,
        collection: str,
        items: Iterable[Mapping[str, Any]],
        *,
        key_field: str = "key",
        overwrite: bool = False,
    ) -> int:
        validate_collection_name(collection)
        normalized = normalize_seed_items(items, key_field)
        written = 0
        with self._lock:
            for key, data in normalized:
                slot = (package_id, collection, key)
                if slot in self._records and not overwrite:
                    continue
                self._records[slot] = copy.deepcopy(data)
                written += 1
        return written

    def _package_slots(self, package_id: str, collection: str | None) -> _SlotList:
        if collection is not None:
            validate_collection_name(collection)
        return [
            slot for slot in self._records if slot[0] == package_id and (collection is None or slot[1] == collection)
        ]

    def clear_package(self, package_id: str, collection: str | None = None) -> int:
        with self._lock:
            doomed = self._package_slots(package_id, collection)
            for slot in doomed:
                del self._records[slot]
            return len(doomed)

    def count_package(self, package_id: str, collection: str | None = None) -> int:
        with self._lock:
            return len(self._package_slots(package_id, collection))


_BACKEND_LOCK = threading.RLock()
_DEFAULT_BACKEND: StorageBackend | None = None


def get_storage_backend() -> StorageBackend:
    """获取进程级存储后端（线程安全懒创建，默认 :class:`InMemoryStorageBackend`）。"""
    global _DEFAULT_BACKEND
    with _BACKEND_LOCK:
        if _DEFAULT_BACKEND is None:
            _DEFAULT_BACKEND = InMemoryStorageBackend()
        return _DEFAULT_BACKEND


def register_storage_backend(backend: StorageBackend) -> StorageBackend:
    """注册进程级存储后端并返回同一后端（非 ``StorageBackend`` 实例抛 ``TypeError``）。"""
    if not isinstance(backend, StorageBackend):
        raise TypeError(f"storage backend 必须继承 StorageBackend，收到 {type(backend).__name__}")
    global _DEFAULT_BACKEND
    with _BACKEND_LOCK:
        _DEFAULT_BACKEND = backend
    return backend


def set_storage_backend(backend: StorageBackend) -> StorageBackend:
    """显式覆盖进程级存储后端（``register_storage_backend`` 的语义别名）。"""
    return register_storage_backend(backend)


def reset_storage_backend() -> None:
    """重置进程级存储后端（下次获取时重建默认内存后端；测试隔离用）。"""
    global _DEFAULT_BACKEND
    with _BACKEND_LOCK:
        _DEFAULT_BACKEND = None


def _resolve_seed_file(root: Path, relative: Any, *, package_id: str) -> Path:
    """把声明式种子相对路径解析到插件根内（越界 / 非法路径抛 ``ValueError``）。"""

    if not isinstance(relative, str) or not relative.strip():
        raise ValueError(f"package {package_id} 的 seed 文件路径必须是非空字符串")
    if "\x00" in relative or "\\" in relative or relative.startswith("/") or re.match(r"^[A-Za-z]:", relative):
        raise ValueError(f"package {package_id} 的 seed 文件 {relative!r} 必须是安全的相对路径")
    if ".." in relative.split("/"):
        raise ValueError(f"package {package_id} 的 seed 文件 {relative!r} 不得包含 '..'")
    root_path = root.resolve()
    target = (root_path / relative).resolve()
    if not target.is_relative_to(root_path):
        raise ValueError(f"package {package_id} 的 seed 文件 {relative!r} 超出插件根目录")
    return target


def _load_seed_items(target: Path, *, package_id: str, file: str) -> list[Mapping[str, Any]]:
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"package {package_id} 的 seed 文件 {file} 读取失败：{exc}") from exc
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"package {package_id} 的 seed 文件 {file} 不是合法 JSON：{exc}") from exc
    if not isinstance(payload, list):
        raise ValueError(f"package {package_id} 的 seed 文件 {file} 必须是 JSON 对象数组")
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            raise ValueError(f"package {package_id} 的 seed 文件 {file} 第 {index} 项必须是 JSON 对象")
    return payload


def load_declared_seeds(
    package_id: str,
    manifest: Any,
    root: Path | str,
    *,
    backend: StorageBackend | None = None,
) -> int:
    """按清单 ``runtime.seeds`` 声明顺序幂等灌入种子，返回写入数量.

    种子是宿主按清单声明执行的受信操作，直接调用后端（不经 ``PluginStorage`` 权限校验），
    collection / key / data 仍走存储层校验与 JSON 序列化约束。种子文件缺失 / 非法 JSON /
    结构非法 / 越界路径统一抛 ``ValueError``（信息含 ``package_id`` 与文件名）。
    """

    runtime = getattr(manifest, "runtime", None)
    seeds = tuple(getattr(runtime, "seeds", ()) or ())
    if not seeds:
        return 0
    root_path = Path(root) if root is not None else Path()
    if str(root_path).strip() in ("", "."):
        raise ValueError(f"package {package_id} 缺少插件根目录，无法加载声明式种子")
    prepared: list[tuple[str, str, bool, list[Mapping[str, Any]]]] = []
    for seed in seeds:
        try:
            collection = validate_collection_name(getattr(seed, "collection", None))
        except ValueError as exc:
            raise ValueError(f"package {package_id} 的 seed collection 不合法：{exc}") from exc
        file_value = getattr(seed, "file", "")
        target = _resolve_seed_file(root_path, file_value, package_id=package_id)
        if not target.is_file():
            raise ValueError(f"package {package_id} 的 seed 文件不存在：{file_value}")
        items = _load_seed_items(target, package_id=package_id, file=file_value)
        key_field = getattr(seed, "key_field", "key")
        overwrite = bool(getattr(seed, "overwrite", False))
        try:
            normalize_seed_items(items, key_field)
        except ValueError as exc:
            raise ValueError(f"package {package_id} 的 seed 文件 {file_value} 不合法：{exc}") from exc
        prepared.append((collection, key_field, overwrite, items))
    store = backend if backend is not None else get_storage_backend()
    written = 0
    for collection, key_field, overwrite, items in prepared:
        try:
            written += int(store.seed(package_id, collection, items, key_field=key_field, overwrite=overwrite))
        except ValueError as exc:
            raise ValueError(f"package {package_id} 的 seed collection {collection} 写入失败：{exc}") from exc
    return written


class PluginStorage:
    """插件 JSON 存储门面（绑定包标识与安全上下文，按权限校验读写）.

    未显式注入 ``backend`` 的实例**每次操作解析进程级默认后端**（属性惰性解析），而不是在
    创建时固定当时的后端：宿主可能在上下文创建之后才注册持久化后端（如 ``AppConfig.ready``
    的启动接线），后注册的后端必须对已创建的实例生效，否则同一插件「何时被加载」决定它
    是否持久化。显式注入 ``backend=`` 的实例始终使用注入的后端。
    """

    def __init__(
        self,
        package_id: str,
        *,
        security_context: PluginSecurityContext | None = None,
        backend: StorageBackend | None = None,
    ) -> None:
        self.package_id = str(package_id or "")
        self.security_context = security_context
        self._explicit_backend = backend

    @property
    def backend(self) -> StorageBackend:
        """当前使用的存储后端：显式注入的后端，否则进程级默认后端（每次访问重新解析）。"""

        if self._explicit_backend is not None:
            return self._explicit_backend
        return get_storage_backend()

    @contextmanager
    def _permission(self, permission: str) -> Iterator[None]:
        with security_scope(self.security_context):
            require_permission(permission)
            yield

    def get(self, collection: str, key: str, default: Any = None) -> Any:
        """读取单条记录（权限 ``data.read``）；不存在返回 ``default``。"""
        with self._permission(DATA_READ):
            validate_collection_name(collection)
            validate_record_key(key)
            value = self.backend.get(self.package_id, collection, key)
        return default if value is None else value

    def list(self, collection: str, *, limit: int = 100, offset: int = 0) -> StorageRecordList:
        """分页列出集合记录（权限 ``data.read``），按 key 升序返回 ``{"key","data"}`` 列表。"""
        with self._permission(DATA_READ):
            validate_collection_name(collection)
            validate_pagination(limit, offset)
            return self.backend.list(self.package_id, collection, limit=limit, offset=offset)

    def set(self, collection: str, key: str, data: StorageRecord) -> None:
        """写入 / 覆盖单条记录（权限 ``data.write``；data 必须可 JSON 序列化）。"""
        with self._permission(DATA_WRITE):
            validate_collection_name(collection)
            validate_record_key(key)
            validate_record_data(data)
            self.backend.set(self.package_id, collection, key, data)

    def delete(self, collection: str, key: str) -> bool:
        """删除单条记录（权限 ``data.write``），返回是否确有删除。"""
        with self._permission(DATA_WRITE):
            validate_collection_name(collection)
            validate_record_key(key)
            return self.backend.delete(self.package_id, collection, key)

    def clear(self, collection: str) -> int:
        """清空整个集合（权限 ``data.write``），返回删除数量。"""
        with self._permission(DATA_WRITE):
            validate_collection_name(collection)
            return self.backend.clear(self.package_id, collection)

    def seed(
        self,
        collection: str,
        items: Iterable[Mapping[str, Any]],
        *,
        key_field: str = "key",
        overwrite: bool = False,
    ) -> int:
        """幂等灌入种子项（权限 ``data.write``），返回新增 / 写入数量。"""
        with self._permission(DATA_WRITE):
            validate_collection_name(collection)
            return self.backend.seed(
                self.package_id,
                collection,
                items,
                key_field=key_field,
                overwrite=overwrite,
            )


class StorageContextMixin:
    """为插件上下文提供 ``storage`` 属性的混入（延迟创建，受上下文 ``_lock`` 保护）。

    清理上下文（``cleanup``）不会清空已写入的存储数据：数据持久化语义独立于
    插件禁用 / 卸载；需要清空时由宿主或插件显式调用 ``storage.clear(collection)``。
    """

    package_id: str
    security_context: Any
    _lock: Any
    _storage: PluginStorage | None = None

    @property
    def storage(self) -> PluginStorage:
        """返回绑定当前包与安全上下文的 :class:`PluginStorage`（首次访问时创建）。"""
        with self._lock:
            if self._storage is None:
                self._storage = PluginStorage(
                    self.package_id,
                    security_context=self.security_context,
                )
        return self._storage
