# -*- coding: utf-8 -*-
"""``xadmin market index build|verify`` CLI 单测：索引生成、校验、退出码与 JSON 协议。"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

from django.core.management import call_command


def _run(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _manifest(package_id: str, version: str, **overrides) -> dict:
    data = {
        "schemaVersion": 2,
        "id": package_id,
        "name": "Acme Notes",
        "version": version,
        "kind": "third-party",
        "description": "Acme 示例插件",
        "tags": ["example", "notes"],
        "authors": ["Acme"],
        "license": "MIT",
        "homepage": "https://example.com/acme-notes",
        "repository": "https://example.com/acme-notes.git",
        "permissions": ["extension.register"],
        "backend": {"apps": []},
    }
    data.update(overrides)
    return data


def _build_archive(tmp_path: Path, package_id: str, version: str, *, sign_key: Path | None = None, **overrides) -> Path:
    package_dir = tmp_path / "src" / f"{package_id}-{version}"
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "xadmin.json").write_text(
        json.dumps(_manifest(package_id, version, **overrides), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (package_dir / "README.md").write_text("demo", encoding="utf-8")
    output = tmp_path / "dist" / f"{package_id}-{version}.xadminpkg"
    output.parent.mkdir(parents=True, exist_ok=True)
    extra = ["--sign-key", str(sign_key), "--key-id", "acme-release"] if sign_key is not None else []
    code, stdout, stderr = _run(
        "package", "build", str(package_dir), "--output", str(output), "--force", *extra, "--json"
    )
    assert code == 0, f"{stdout}\n{stderr}"
    return output


def test_index_build_generates_protocol_valid_index(tmp_path: Path) -> None:
    _build_archive(tmp_path, "acme_notes", "0.1.0")
    latest_archive = _build_archive(tmp_path, "acme_notes", "0.2.0")
    output = tmp_path / "index.json"

    code, stdout, stderr = _run(
        "market",
        "index",
        "build",
        "--dir",
        str(tmp_path / "dist"),
        "--output",
        str(output),
        "--source-id",
        "acme",
        "--source-name",
        "Acme 插件源",
        "--base-url",
        "https://example.com/plugins/",
        "--generated-at",
        "2026-12-22T00:00:00Z",
        "--json",
    )

    assert code == 0, stderr
    result = json.loads(stdout)
    assert result["ok"] is True
    assert result["plugins"] == 1
    assert result["versions"] == 2
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schemaVersion"] == 1
    assert payload["source"] == {"id": "acme", "name": "Acme 插件源"}
    assert payload["generatedAt"] == "2026-12-22T00:00:00Z"
    plugin = payload["plugins"][0]
    assert plugin["id"] == "acme_notes"
    assert plugin["name"] == "Acme Notes"
    assert plugin["latest"] == "0.2.0"
    assert [item["version"] for item in plugin["versions"]] == ["0.2.0", "0.1.0"]
    version = plugin["versions"][0]
    assert version["downloadUrl"] == "https://example.com/plugins/acme_notes-0.2.0.xadminpkg"
    assert version["sha256"] == hashlib.sha256(latest_archive.read_bytes()).hexdigest()
    assert version["size"] == latest_archive.stat().st_size
    assert version["permissions"] == ["extension.register"]
    assert version["host"] == ""

    # 生成物必须能被服务端市场索引协议解析（防两处字段口径漂移）
    from plugin_market.services.index_protocol import parse_index

    parsed = parse_index(payload, index_url="https://example.com/plugins/index.json")
    assert parsed["plugins"][0]["id"] == "acme_notes"
    assert parsed["plugins"][0]["versions"][0]["version"] == "0.2.0"


def test_index_verify_accepts_generated_and_rejects_invalid(tmp_path: Path) -> None:
    _build_archive(tmp_path, "acme_notes", "0.1.0")
    output = tmp_path / "index.json"
    assert _run("market", "index", "build", "--dir", str(tmp_path / "dist"), "--output", str(output))[0] == 0

    code, stdout, stderr = _run("market", "index", "verify", str(output), "--json")
    assert code == 0, stderr
    result = json.loads(stdout)
    assert result == {"ok": True, "file": str(output.resolve()), "plugins": 1, "versions": 1}

    bad = tmp_path / "bad.json"
    payload = json.loads(output.read_text(encoding="utf-8"))
    payload["schemaVersion"] = 2
    payload["plugins"][0]["versions"][0]["sha256"] = "not-a-sha"
    bad.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    code, stdout, stderr = _run("market", "index", "verify", str(bad), "--json")
    assert code == 1
    result = json.loads(stdout)
    assert result["ok"] is False
    assert all(item["code"] == "XADM-PKG-441" for item in result["problems"])
    assert "XADM-PKG-441" in stderr


def test_index_build_errors_empty_dir_existing_output_and_missing_archive(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    output = tmp_path / "index.json"
    code, stdout, _stderr = _run("market", "index", "build", "--dir", str(empty), "--output", str(output), "--json")
    assert code == 1
    result = json.loads(stdout)
    assert result["ok"] is False
    assert result["problems"][0]["code"] == "XADM-PKG-441"
    assert not output.exists()

    _build_archive(tmp_path, "acme_notes", "0.1.0")
    dist = tmp_path / "dist"
    assert _run("market", "index", "build", "--dir", str(dist), "--output", str(output))[0] == 0
    code, stdout, _stderr = _run("market", "index", "build", "--dir", str(dist), "--output", str(output), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-409"
    code, _stdout, _stderr = _run("market", "index", "build", "--dir", str(dist), "--output", str(output), "--force")
    assert code == 0

    code, stdout, _stderr = _run("market", "index", "verify", str(tmp_path / "missing.json"), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-301"


def test_index_build_duplicate_versions_and_invalid_base_url_rejected(tmp_path: Path) -> None:
    _build_archive(tmp_path, "acme_notes", "0.1.0")
    # 同 id 同版本重复归档（不同文件名）
    duplicate = tmp_path / "dist" / "acme_notes-copy.xadminpkg"
    duplicate.write_bytes((tmp_path / "dist" / "acme_notes-0.1.0.xadminpkg").read_bytes())

    code, stdout, _stderr = _run(
        "market",
        "index",
        "build",
        "--dir",
        str(tmp_path / "dist"),
        "--output",
        str(tmp_path / "index.json"),
        "--json",
    )
    assert code == 1
    assert "重复" in json.loads(stdout)["error"]

    duplicate.unlink()
    code, stdout, _stderr = _run(
        "market",
        "index",
        "build",
        "--dir",
        str(tmp_path / "dist"),
        "--output",
        str(tmp_path / "index.json"),
        "--base-url",
        "ftp://example.com/plugins",
        "--json",
    )
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-441"


def test_index_build_extracts_archive_signature(tmp_path: Path) -> None:
    import pytest
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    pytest.importorskip("cryptography")
    key_path = tmp_path / "acme-release.priv"
    private = Ed25519PrivateKey.generate()
    key_path.write_bytes(
        private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    )
    _build_archive(tmp_path, "acme_notes", "0.1.0", sign_key=key_path)
    output = tmp_path / "index.json"
    code, stdout, stderr = _run(
        "market", "index", "build", "--dir", str(tmp_path / "dist"), "--output", str(output), "--json"
    )
    assert code == 0, stderr
    signature = json.loads(stdout)["index"]["plugins"][0]["versions"][0]["signature"]
    assert signature["algorithm"] == "ed25519"
    assert signature["keyId"] == "acme-release"
    assert str(signature["value"]).strip()


def test_market_human_output_and_unknown_action(tmp_path: Path) -> None:
    _build_archive(tmp_path, "acme_notes", "0.1.0")
    output = tmp_path / "index.json"
    code, stdout, _stderr = _run("market", "index", "build", "--dir", str(tmp_path / "dist"), "--output", str(output))
    assert code == 0
    assert f"[xadmin market index build] 已生成 {output.resolve()}" in stdout

    code, stdout, _stderr = _run("market", "index", "verify", str(output))
    assert code == 0
    assert f"[xadmin market index verify] {output.resolve()} 通过" in stdout
