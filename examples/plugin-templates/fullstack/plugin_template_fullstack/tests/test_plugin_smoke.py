#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件骨架冒烟测试：v2 清单 / 种子 / 包结构自洽（不依赖数据库）。

在宿主工程内执行：``uv run pytest <插件目录>/tests -q``。
"""

import json
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_package_manifest_declares_identity() -> None:
    manifest = _load_json(PACKAGE_DIR / "xadmin.json")
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "plugin_template_fullstack"
    assert manifest["kind"] == "third-party"
    assert manifest["backend"]["apps"] == ["plugin_template_fullstack"]
    assert manifest["version"] == "0.1.0"


def test_seed_manifest_lists_seed_files() -> None:
    manifest = _load_json(PACKAGE_DIR / "seeds" / "manifest.json")
    assert manifest["app"] == "plugin_template_fullstack"
    assert [item["name"] for item in manifest["files"]] == ["menu.json", "menumeta.json"]


def test_seed_files_are_json_arrays() -> None:
    assert isinstance(_load_json(PACKAGE_DIR / "seeds" / "menu.json"), list)
    assert isinstance(_load_json(PACKAGE_DIR / "seeds" / "menumeta.json"), list)
