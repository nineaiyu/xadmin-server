# -*- coding: utf-8 -*-
"""最小核心真实安装闭环脚本的纯函数与前置校验测试（不依赖数据库）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "verify_minimal_source_install", REPO_ROOT / "scripts" / "verify_minimal_source_install.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_archive_dir(tmp_path: Path) -> Path:
    archives = tmp_path / "archives"
    archive = archives / "xadmin-demo" / "xadmin-demo-src.zip"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"zip")
    index = {
        "packages": [
            {
                "package_id": "demo",
                "dist": "xadmin-demo",
                "path": "xadmin-demo/xadmin-demo-src.zip",
                "frontend": {"included": True},
            }
        ]
    }
    (archives / "index.json").write_text(json.dumps(index), encoding="utf-8")
    return archives


def test_load_entries_resolves_archives_and_rejects_traversal(tmp_path):
    module = _load_module()
    archives = _write_archive_dir(tmp_path)
    entries = module.load_entries(archives)
    assert entries[0]["package_id"] == "demo"
    assert entries[0]["resolved_archive"] == (archives / "xadmin-demo" / "xadmin-demo-src.zip").resolve()

    (archives / "index.json").write_text(
        json.dumps({"packages": [{"package_id": "x", "path": "../escape.zip"}]}), encoding="utf-8"
    )
    with pytest.raises(module.VerifyError, match="逃出"):
        module.load_entries(archives)


def test_load_entries_requires_index_file(tmp_path):
    module = _load_module()
    with pytest.raises(module.VerifyError, match="index.json"):
        module.load_entries(tmp_path)


def test_parse_payload_requires_single_json_object():
    module = _load_module()
    assert module._parse_payload('{"ok": true}', ["cmd"]) == {"ok": True}
    with pytest.raises(module.VerifyError, match="单一 JSON"):
        module._parse_payload('human output\n{"ok": true}', ["cmd"])
    with pytest.raises(module.VerifyError, match="顶层不是对象"):
        module._parse_payload("[1, 2]", ["cmd"])


def test_verify_rejects_incomplete_minimal_dir(tmp_path, capsys):
    module = _load_module()
    code = module.main(
        [
            "--minimal-dir",
            str(tmp_path),
            "--archives-dir",
            str(tmp_path / "archives"),
            "--json",
        ]
    )
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "xadmin-server" in payload["error"]
