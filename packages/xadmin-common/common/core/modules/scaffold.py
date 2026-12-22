#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""功能模块脚手架：``xadmin.json`` 模块声明渲染/合并（单一模板源）。

两个命令共用本模块，避免同一声明形态在多处漂移：

- ``manage.py generate_module``（独立生成 / 合并模块声明）；
- ``manage.py generate_crud --with-module``（生成 CRUD 时顺带声明）。

默认写入 ``{app}/xadmin.json`` 的 ``modules`` 字段（schemaVersion 2 第三方清单）：
清单不存在时生成最小合法清单；已存在时只合并 ``modules`` 字段，保留原清单字段与已有模块
（同名模块由 ``force`` 决定覆盖或报错）。模块声明唯一来源是清单，旧 ``{app}/modules.py``
不再生成也不被读取。

生成物是普通仓库声明：写入后随 app 安装自动纳入模块清单
（``python manage.py xadmin module list``），等级决定各发行预设下是否默认开启。
"""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from common.core.package.manifest import MANIFEST_FILENAME, MANIFEST_SCHEMA_VERSION

from .registry import all_module_specs

#: 新生成第三方清单的默认版本号（PEP 440）
DEFAULT_MANIFEST_VERSION = "0.1.0"

#: 模块声明允许写入清单的键（与 ``package/manifest_fields.py`` 的 ``MODULE_KEYS`` 白名单对齐）
_MODULE_ENTRY_KEYS = ("id", "name", "level", "routes", "menus", "permissions", "depends")


class ModuleManifestError(ValueError):
    """应用清单（``xadmin.json``）读取 / 结构 / 同名冲突错误。"""


def module_id_conflict(module_id: str) -> bool:
    """模块 id 是否已被内置/已发现的声明占用（generate_module 与 generate_crud 同口径）。"""
    return module_id in {spec.id for spec in all_module_specs()}


def manifest_path(app_dir: str | Path) -> Path:
    """目标 app 的清单路径（``{app}/xadmin.json``）。"""
    return Path(app_dir) / MANIFEST_FILENAME


def build_module_entry(
    *,
    module_id: str,
    label: str,
    level: str = "optional",
    menus: tuple[Any, ...] = (),
    routes: tuple[Any, ...] = (),
    permissions: tuple[Any, ...] = (),
    depends: tuple[Any, ...] = (),
) -> dict[str, Any]:
    """构造清单 ``modules`` 数组里的一条声明（仅输出非空可选字段，键名与清单白名单一致）。"""
    entry: dict[str, Any] = {"id": module_id, "name": label or module_id, "level": level}
    for key, values in (
        ("routes", routes),
        ("menus", menus),
        ("permissions", permissions),
        ("depends", depends),
    ):
        items = [str(item) for item in values]
        if items:
            entry[key] = items
    return entry


def build_manifest_payload(*, app: str, app_title: str, module_entry: Mapping[str, Any]) -> dict[str, Any]:
    """生成最小合法 v2 第三方清单（必需字段 + ``modules``）。"""
    return {
        "schemaVersion": MANIFEST_SCHEMA_VERSION,
        "id": str(app),
        "name": str(app_title or app),
        "version": DEFAULT_MANIFEST_VERSION,
        "kind": "third-party",
        "modules": [dict(module_entry)],
    }


def read_manifest_payload(path: str | Path) -> dict[str, Any]:
    """读取已有 ``xadmin.json``（顶层须为 JSON 对象）；损坏或类型不符抛 ``ModuleManifestError``。"""
    target = Path(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ModuleManifestError(f"现有清单文件无法解析，请先修复：{target}（{exc}）") from exc
    if not isinstance(data, dict):
        raise ModuleManifestError(f"现有清单文件顶层必须是 JSON 对象：{target}")
    return data


def _manifest_modules(payload: Mapping[str, Any]) -> list[Any]:
    modules = payload.get("modules")
    if modules is None:
        return []
    if not isinstance(modules, list):
        raise ModuleManifestError("现有清单的 modules 必须是数组")
    if any(not isinstance(item, Mapping) for item in modules):
        raise ModuleManifestError("现有清单的 modules 条目必须是 JSON 对象")
    return list(modules)


def declared_module_ids(payload: Mapping[str, Any]) -> set[str]:
    """清单已声明的模块 id 集合（用于同名模块冲突判断）。"""
    return {str(item["id"]) for item in _manifest_modules(payload) if isinstance(item, Mapping) and item.get("id")}


def merge_module_into_payload(
    payload: Mapping[str, Any] | None,
    module_entry: Mapping[str, Any],
    *,
    app: str,
    app_title: str,
    force: bool = False,
) -> tuple[dict[str, Any], str]:
    """把一条模块声明合并进清单数据，返回 ``(新清单, 动作)``。

    动作：``created``（新建最小 v2 第三方清单）/ ``added``（追加模块条目）/
    ``updated``（覆盖同名模块条目，仅 ``force`` 时）。已有同名模块且未传 ``force``
    时抛 :class:`ModuleManifestError`；已有清单的其余字段原样保留。
    """
    module_id = str(module_entry["id"])
    entry = {key: module_entry[key] for key in _MODULE_ENTRY_KEYS if key in module_entry}
    if payload is None:
        return build_manifest_payload(app=app, app_title=app_title, module_entry=entry), "created"
    modules = _manifest_modules(payload)
    for index, item in enumerate(modules):
        if item.get("id") == module_id:
            if not force:
                raise ModuleManifestError(f"模块 id 已存在：{module_id}")
            modules[index] = dict(entry)
            merged = dict(payload)
            merged["modules"] = modules
            return merged, "updated"
    modules.append(dict(entry))
    merged = dict(payload)
    merged["modules"] = modules
    return merged, "added"


def dump_manifest_json(payload: Mapping[str, Any]) -> str:
    """清单数据 → ``xadmin.json`` 文本（2 空格缩进 + 末尾换行，与仓内清单一致）。"""
    return json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n"
