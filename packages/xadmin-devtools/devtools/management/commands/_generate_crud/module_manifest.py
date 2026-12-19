#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""代码生成器：应用清单 ``xadmin.json`` 模块声明的合并落盘。

``--with-module`` 的模块声明产物使用独立模式 ``module_manifest``：写盘时读取目标清单
（存在则保留其余字段，只合并 ``modules`` 字段），模板与 ``generate_module`` 同源
（``common/core/modules/scaffold.py``）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.core.management.base import CommandError

from common.core.modules.scaffold import (
    ModuleManifestError,
    dump_manifest_json,
    merge_module_into_payload,
    read_manifest_payload,
)

from .merging import MergeMixin


class ModuleManifestMixin(MergeMixin):
    """``module_manifest`` 产物模式：读已有清单合并 ``modules`` 字段后写回。"""

    def _write(self, item: dict[str, Any], force: bool) -> str:
        if item["mode"] != "module_manifest":
            return super()._write(item, force)
        path = Path(item["path"])
        try:
            payload = read_manifest_payload(path) if path.exists() else None
            merged, action = merge_module_into_payload(
                payload,
                item["module_entry"],
                app=str(item["app"]),
                app_title=str(item["app_title"]),
                force=force,
            )
        except ModuleManifestError as exc:
            message = str(exc)
            if str(path) not in message:
                message = f"{message}：{path}"
            raise CommandError(message) from exc
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump_manifest_json(merged), encoding="utf-8")
        return {"created": "写入模块声明", "added": "追加模块声明", "updated": "更新模块声明"}.get(
            action, "写入模块声明"
        )
