#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 插件 JSON 存储的 Django ORM 后端（``RuntimePluginRecord`` 表）.

- :class:`DjangoPluginStorageBackend` 实现 ``StorageBackend``：所有读写按
  ``(package_id, collection, record_key)`` 隔离；``list`` 按 ``record_key`` 升序
  分页；``seed`` 在单事务内逐项写入，唯一约束并发冲突时回退到更新 / 跳过，
  返回值语义与内存后端一致（``overwrite=False`` 只计新增，``overwrite=True``
  计实际写入项）；
- :func:`register_django_storage_backend` 在应用启动时把进程级存储后端切到 ORM
  实现（幂等；数据库未就绪 / 导入失败只记日志并返回 ``False``，不阻断宿主启动）。
  模块导入期不访问数据库。
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from typing import Any, cast

from django.db import IntegrityError, transaction
from django.db.models import QuerySet

from common.core.plugin.storage import (
    StorageBackend,
    StorageRecord,
    StorageRecordList,
    get_storage_backend,
    normalize_seed_items,
    register_storage_backend,
    validate_collection_name,
    validate_pagination,
    validate_record_data,
    validate_record_key,
)
from common.utils import get_logger
from devtools.models import RuntimePluginRecord

logger = get_logger(__name__)


class DjangoPluginStorageBackend(StorageBackend):
    """基于 ``RuntimePluginRecord`` 的持久化 JSON 存储后端。"""

    @staticmethod
    def _rows(package_id: str, collection: str) -> QuerySet[RuntimePluginRecord]:
        return RuntimePluginRecord.objects.filter(package_id=package_id, collection=collection)

    def get(self, package_id: str, collection: str, key: str) -> StorageRecord | None:
        validate_collection_name(collection)
        validate_record_key(key)
        row = self._rows(package_id, collection).filter(record_key=key).only("data").first()
        if row is None:
            return None
        return cast(StorageRecord, copy.deepcopy(row.data))

    def set(self, package_id: str, collection: str, key: str, data: StorageRecord) -> None:
        validate_collection_name(collection)
        validate_record_key(key)
        validated = validate_record_data(data)
        RuntimePluginRecord.objects.update_or_create(
            package_id=package_id,
            collection=collection,
            record_key=key,
            defaults={"data": validated},
        )

    def delete(self, package_id: str, collection: str, key: str) -> bool:
        validate_collection_name(collection)
        validate_record_key(key)
        deleted, _ = self._rows(package_id, collection).filter(record_key=key).delete()
        return int(deleted) > 0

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
        rows = (
            self._rows(package_id, collection)
            .order_by("record_key")
            .values_list("record_key", "data")[offset : offset + limit]
        )
        return [{"key": key, "data": copy.deepcopy(data)} for key, data in rows]

    def clear(self, package_id: str, collection: str) -> int:
        validate_collection_name(collection)
        deleted, _ = self._rows(package_id, collection).delete()
        return int(deleted)

    @staticmethod
    def _package_rows(package_id: str, collection: str | None) -> QuerySet[RuntimePluginRecord]:
        rows = RuntimePluginRecord.objects.filter(package_id=package_id)
        if collection is not None:
            validate_collection_name(collection)
            rows = rows.filter(collection=collection)
        return rows

    def clear_package(self, package_id: str, collection: str | None = None) -> int:
        deleted, _ = self._package_rows(package_id, collection).delete()
        return int(deleted)

    def count_package(self, package_id: str, collection: str | None = None) -> int:
        return int(self._package_rows(package_id, collection).count())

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
        if not normalized:
            return 0
        written = 0
        with transaction.atomic():
            for key, data in normalized:
                if self._seed_record(package_id, collection, key, data, overwrite=overwrite):
                    written += 1
        return written

    @staticmethod
    def _seed_record(
        package_id: str,
        collection: str,
        key: str,
        data: StorageRecord,
        *,
        overwrite: bool,
    ) -> bool:
        """写入单条种子记录（唯一约束并发冲突时按覆盖 / 跳过语义回退）。"""
        lookup = {"package_id": package_id, "collection": collection, "record_key": key}
        try:
            with transaction.atomic():
                if overwrite:
                    RuntimePluginRecord.objects.update_or_create(**lookup, defaults={"data": data})
                    return True
                _, created = RuntimePluginRecord.objects.get_or_create(**lookup, defaults={"data": data})
                return bool(created)
        except IntegrityError:
            if overwrite:
                RuntimePluginRecord.objects.filter(**lookup).update(data=data)
                return True
            return False


def register_django_storage_backend() -> bool:
    """幂等注册 Django ORM 存储后端（失败只记日志并返回 ``False``，不阻断启动）。"""
    try:
        if isinstance(get_storage_backend(), DjangoPluginStorageBackend):
            return True
        register_storage_backend(DjangoPluginStorageBackend())
        return True
    except Exception:  # noqa: BLE001 启动期存储后端接线失败不得阻断宿主启动
        logger.warning("注册 runtime 插件 Django 存储后端失败（已忽略）", exc_info=True)
        return False
