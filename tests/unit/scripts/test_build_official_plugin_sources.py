# -*- coding: utf-8 -*-
"""官方源码插件批量构建脚本测试：确定性、格式、输出目录安全、失败原子与清单防遗漏。"""

from __future__ import annotations

import json
import sys
import tarfile
from pathlib import Path

from tests.unit.scripts.test_build_plugin_source import _run_batch

REPO_ROOT = Path(__file__).resolve().parents[3]
CLIENT_DIR = str(REPO_ROOT.parent / "xadmin-client")


def test_batch_build_is_deterministic_and_supports_tar_gz(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    for output_dir in (first, second):
        code, stdout, stderr = _run_batch(
            "--output-dir",
            str(output_dir),
            "--client-dir",
            CLIENT_DIR,
            "--json",
        )
        assert code == 0, stderr
        assert json.loads(stdout)["ok"] is True
    assert (first / "index.json").read_bytes() == (second / "index.json").read_bytes()
    first_index = json.loads((first / "index.json").read_text(encoding="utf-8"))
    for entry in first_index["packages"]:
        assert (first / entry["path"]).read_bytes() == (second / entry["path"]).read_bytes()
        assert (first / entry["sha256_file"]).read_bytes() == (second / entry["sha256_file"]).read_bytes()

    tar_out = tmp_path / "tar-out"
    code, stdout, stderr = _run_batch(
        "--output-dir",
        str(tar_out),
        "--client-dir",
        CLIENT_DIR,
        "--format",
        "tar.gz",
        "--json",
    )
    assert code == 0, stderr
    tar_payload = json.loads(stdout)
    assert tar_payload["format"] == "tar.gz"
    assert all(entry["path"].endswith("-src.tar.gz") for entry in tar_payload["packages"])
    integrations = next(entry for entry in tar_payload["packages"] if entry["dist"] == "xadmin-integrations")
    assert integrations["frontend"]["included"] is False
    with tarfile.open(tar_out / integrations["path"], "r:gz") as archive:
        names = set(archive.getnames())
    assert "pyproject.toml" in names
    assert "integrations/xadmin.json" in names
    assert all(not name.startswith("frontend/") for name in names)


def test_batch_output_dir_requires_force_and_rejects_unsafe_paths(tmp_path):
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    marker = output_dir / "stale.txt"
    marker.write_text("old", encoding="utf-8")
    code, stdout, _stderr = _run_batch(
        "--output-dir",
        str(output_dir),
        "--client-dir",
        CLIENT_DIR,
        "--json",
    )
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert "非空" in payload["error"]
    assert marker.read_text(encoding="utf-8") == "old"
    assert not (output_dir / "index.json").exists()

    code, stdout, stderr = _run_batch(
        "--output-dir",
        str(output_dir),
        "--client-dir",
        CLIENT_DIR,
        "--force",
        "--json",
    )
    assert code == 0, stderr
    assert json.loads(stdout)["ok"] is True
    assert not marker.exists()
    assert (output_dir / "index.json").is_file()

    file_target = tmp_path / "not-a-dir"
    file_target.write_text("x", encoding="utf-8")
    code, stdout, _stderr = _run_batch(
        "--output-dir",
        str(file_target),
        "--client-dir",
        CLIENT_DIR,
        "--json",
    )
    assert code == 1
    assert "不是目录" in json.loads(stdout)["error"]

    code, stdout, _stderr = _run_batch(
        "--output-dir",
        str(REPO_ROOT),
        "--client-dir",
        CLIENT_DIR,
        "--force",
        "--json",
    )
    assert code == 1
    assert "仓库根" in json.loads(stdout)["error"]


def test_batch_failure_is_atomic_when_frontend_missing(tmp_path):
    client = tmp_path / "empty-client"
    client.mkdir()
    output_dir = tmp_path / "atomic-out"
    output_dir.mkdir()
    marker = output_dir / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    code, stdout, _stderr = _run_batch(
        "--output-dir",
        str(output_dir),
        "--client-dir",
        str(client),
        "--force",
        "--json",
    )
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert "xadmin-ai" in payload["error"]
    assert "frontend.extensions=ai" in payload["error"]
    assert marker.read_text(encoding="utf-8") == "keep"
    assert not (output_dir / "index.json").exists()
    assert list(tmp_path.glob(".*.staging-*")) == []


def test_batch_reports_missing_optional_package_without_omission(monkeypatch):
    if str(REPO_ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import build_official_plugin_sources as batch

    entries, problems = batch._optional_package_entries()
    assert entries and problems == []
    monkeypatch.delitem(batch.PACKAGE_SPECS, "xadmin-ai")
    _entries, missing_problems = batch._optional_package_entries()
    assert any("可选官方包 ai 缺少发布规格" in problem for problem in missing_problems)


def test_workflow_wires_batch_builder_and_only_uploads_artifact():
    workflow = REPO_ROOT / ".github" / "workflows" / "build-official-plugin-sources.yml"
    text = workflow.read_text(encoding="utf-8")
    assert "scripts/build_official_plugin_sources.py" in text
    assert "--output-dir dist/official-plugin-sources" in text
    assert "--client-dir xadmin-client" in text
    assert "--format" in text
    assert "actions/upload-artifact@" in text
    assert "softprops/action-gh-release" not in text
    assert "uv publish" not in text
