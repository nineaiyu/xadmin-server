#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev up --isolated-db``：独立开发库的派生、校验、创建与连接切换.

- 库名缺省按工作区路径稳定派生（``xadmin_dev_<8 位 sha1>``），显式 ``--db-name`` 需为
  小写字母 / 数字 / 下划线且 ≤63 字符；
- ``ensure_isolated_database`` 在宿主当前 Django 配置的 PostgreSQL 实例上确保库存在
  （连接维护库 ``postgres``，已存在则复用，连接用完即关，不污染默认连接）；
- ``isolated_database`` 在内存内把 ``settings.DATABASES["default"]["NAME"]`` 切到独立库
  并关闭既有连接，退出时恢复原配置；
- ``drop_isolated_database`` 删除独立开发库（幂等）：库不存在视为成功，存在则先终止
  该库连接再 ``DROP DATABASE``，返回结构化 ``DropResult``。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "DB_INIT_SCRIPT",
    "DB_NAME_ENV",
    "ISOLATED_DB_PREFIX",
    "DropResult",
    "derive_db_name",
    "drop_isolated_database",
    "ensure_isolated_database",
    "isolated_database",
    "validate_db_name",
]

DB_NAME_ENV = "DB_DATABASE"
ISOLATED_DB_PREFIX = "xadmin_dev_"
MAINTENANCE_DB = "postgres"
_DB_NAME_PATTERN = re.compile(r"^[a-z0-9_]{1,63}$")
# 在最小运行时容器内连接 PostgreSQL 维护库并确保独立开发库存在（库名作为 argv[1] 传入）
DB_INIT_SCRIPT = """
import os, sys
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "server.settings")
import django
django.setup()
from django.conf import settings
import psycopg
db = settings.DATABASES["default"]
if "postgresql" not in str(db.get("ENGINE") or "").lower():
    print("独立开发库仅支持 PostgreSQL", file=sys.stderr)
    sys.exit(2)
conn = psycopg.connect(host=str(db.get("HOST") or ""), port=int(db.get("PORT") or 5432), user=str(db.get("USER") or ""), password=str(db.get("PASSWORD") or ""), dbname="postgres", autocommit=True, connect_timeout=5)
try:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (sys.argv[1],))
        if cur.fetchone() is None:
            cur.execute('CREATE DATABASE "' + sys.argv[1] + '"')
finally:
    conn.close()
""".strip()


def derive_db_name(root: Path) -> str:
    """按工作区路径派生稳定的独立开发库名（``xadmin_dev_<8 位 sha1>``）。"""

    digest = hashlib.sha1(str(root).encode("utf-8")).hexdigest()[:8]
    return f"{ISOLATED_DB_PREFIX}{digest}"


def validate_db_name(name: str) -> str | None:
    """校验独立开发库名；合法返回 None，否则返回问题说明。"""

    text = str(name or "")
    if not text:
        return "独立开发库名不能为空"
    if len(text) > 63:
        return f"独立开发库名过长（{len(text)} 字符，PostgreSQL 上限 63）：{text}"
    if not _DB_NAME_PATTERN.match(text):
        return f"独立开发库名非法（仅允许小写字母 / 数字 / 下划线，且不超过 63 字符）：{text}"
    return None


def _default_database_settings() -> dict[str, Any]:
    from django.conf import settings

    return dict(settings.DATABASES.get("default") or {})


@dataclass(frozen=True)
class DropResult:
    """删除独立开发库的结果（``exists`` 为 None 表示未能判定库是否存在）。"""

    dropped: bool = False
    exists: bool | None = None
    error: str | None = None


def _connect_maintenance(database: dict[str, Any]) -> Any:
    """连接 PostgreSQL 维护库（独立函数便于单测替换）。"""

    import psycopg

    return psycopg.connect(
        host=str(database.get("HOST") or ""),
        port=int(database.get("PORT") or 5432),
        user=str(database.get("USER") or ""),
        password=str(database.get("PASSWORD") or ""),
        dbname=MAINTENANCE_DB,
        autocommit=True,
        connect_timeout=5,
    )


def _close_connection(connection: Any) -> None:
    try:
        connection.close()
    except Exception:  # noqa: BLE001 关闭连接失败不影响结果
        pass


def drop_isolated_database(name: str, *, dry_run: bool = False) -> DropResult:
    """删除独立开发库（幂等）；``dry_run`` 只探测库是否存在而不删除。"""

    error = validate_db_name(name)
    if error:
        return DropResult(error=error)
    database = _default_database_settings()
    engine = str(database.get("ENGINE") or "")
    if "postgresql" not in engine.lower():
        return DropResult(error=f"独立开发库仅支持 PostgreSQL（当前 DB_ENGINE={engine or '未配置'}）")
    try:
        connection = _connect_maintenance(database)
    except ImportError as exc:  # noqa: BLE001 驱动缺失转为结构化结果
        return DropResult(error=f"独立开发库需要 psycopg 驱动：{exc}")
    except Exception as exc:  # noqa: BLE001 连接失败转为结构化结果
        return DropResult(error=f"连接 PostgreSQL 维护库失败：{exc}")
    exists: bool | None = None
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
            exists = cursor.fetchone() is not None
            if dry_run or not exists:
                return DropResult(dropped=False, exists=exists)
            cursor.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s AND pid <> pg_backend_pid()",
                (name,),
            )
            cursor.execute(f'DROP DATABASE "{name}"')
            return DropResult(dropped=True, exists=True)
    except Exception as exc:  # noqa: BLE001 删库失败转为结构化结果
        return DropResult(dropped=False, exists=exists, error=f"删除独立开发库 {name} 失败：{exc}")
    finally:
        _close_connection(connection)


def ensure_isolated_database(name: str) -> str | None:
    """在宿主 PostgreSQL 实例上确保独立开发库存在；返回错误消息，成功返回 None。"""

    error = validate_db_name(name)
    if error:
        return error
    database = _default_database_settings()
    engine = str(database.get("ENGINE") or "")
    if "postgresql" not in engine.lower():
        return f"独立开发库仅支持 PostgreSQL（当前 DB_ENGINE={engine or '未配置'}）"
    try:
        import psycopg
    except ImportError as exc:  # noqa: BLE001 驱动缺失转为结构化问题
        return f"独立开发库需要 psycopg 驱动：{exc}"
    try:
        connection = psycopg.connect(
            host=str(database.get("HOST") or ""),
            port=int(database.get("PORT") or 5432),
            user=str(database.get("USER") or ""),
            password=str(database.get("PASSWORD") or ""),
            dbname=MAINTENANCE_DB,
            autocommit=True,
            connect_timeout=5,
        )
    except Exception as exc:  # noqa: BLE001 连接失败转为结构化问题
        return f"连接 PostgreSQL 维护库失败：{exc}"
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
            if cursor.fetchone() is not None:
                return None
            cursor.execute(f'CREATE DATABASE "{name}"')
    except Exception as exc:  # noqa: BLE001 建库失败转为结构化问题
        return f"创建独立开发库 {name} 失败：{exc}"
    finally:
        try:
            connection.close()
        except Exception:  # noqa: BLE001 关闭连接失败不影响结果
            pass
    return None


@contextmanager
def isolated_database(name: str) -> Iterator[None]:
    """临时把默认数据库连接切到独立库；退出时恢复原库名并关闭连接。"""

    from django.conf import settings
    from django.db import connections

    database = settings.DATABASES["default"]
    original = database.get("NAME")
    database["NAME"] = name
    connections.close_all()
    try:
        yield
    finally:
        database["NAME"] = original
        connections.close_all()
