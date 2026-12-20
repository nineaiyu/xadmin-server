#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Plugin Template Adapter 适配器骨架冒烟测试：清单 / 适配器入口自洽（不依赖数据库）。"""

import json
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_package_manifest_declares_identity() -> None:
    manifest = _load_json(PACKAGE_DIR / "xadmin.json")
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "plugin_template_adapter"
    assert manifest["kind"] == "third-party"
    assert manifest["version"] == "0.1.0"
    # 宿主源码 Django app 通道：不声明只对 runtime plugin.py 生效的 permissions / sandbox
    assert "permissions" not in manifest
    assert "sandbox" not in manifest


def test_adapter_entry_exists() -> None:
    assert (PACKAGE_DIR / "adapter.py").is_file()
