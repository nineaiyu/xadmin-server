#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Plugin Template Widget widget 最小后端清单包冒烟测试（不依赖数据库）。"""

import json
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_package_manifest_declares_frontend_extension() -> None:
    manifest = _load_json(PACKAGE_DIR / "xadmin.json")
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "plugin_template_widget"
    assert manifest["kind"] == "third-party"
    assert manifest["version"] == "0.1.0"
    assert manifest["frontend"]["extensions"] == "plugin-template-widget"
