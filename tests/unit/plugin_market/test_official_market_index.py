# -*- coding: utf-8 -*-
"""官方插件市场索引构建脚本守护：签名归档、索引协议解析、可信公钥校验与文档站同步。"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from plugin_market.services.index_protocol import parse_index

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_official_plugin_market_index.py"
KEY_ID = "official-market"
EXPECTED_PACKAGE_ID = "xadmin_runtime_plugin"
EXPECTED_VERSION = "0.1.0"
EXPECTED_DOWNLOAD_URL = "https://docs.dvcloud.xin/plugins/xadmin_runtime_plugin-0.1.0.xadminpkg"
INDEX_URL = "https://docs.dvcloud.xin/plugins/xadmin-plugin-index.json"


def _run_script(*args: str) -> tuple[int, str, str]:
    env = {key: value for key, value in os.environ.items() if key != "DJANGO_SETTINGS_MODULE"}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    return result.returncode, result.stdout, result.stderr


def _write_keypair(root: Path) -> tuple[Path, Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    private = Ed25519PrivateKey.generate()
    key_dir = root / "keys"
    trusted_dir = root / "trusted"
    key_dir.mkdir(exist_ok=True)
    trusted_dir.mkdir(exist_ok=True)
    private_path = key_dir / f"{KEY_ID}.key"
    private_path.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_path = trusted_dir / f"{KEY_ID}.pub"
    public_path.write_bytes(
        private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    return private_path, trusted_dir, public_path


def test_repo_trusted_keys_recognize_official_market():
    from devtools.services.extensions_trust import load_trusted_keys_from_dir

    public_path = REPO_ROOT / "extensions" / "trusted_keys" / f"{KEY_ID}.pub"
    assert public_path.is_file()
    keys = load_trusted_keys_from_dir(public_path.parent)
    assert KEY_ID in keys


def test_build_official_market_index_signs_archive_and_syncs_docs(tmp_path: Path):
    private_path, trusted_dir, public_path = _write_keypair(tmp_path / "keys-a")
    output_dir = tmp_path / "out"
    docs_dir = tmp_path / "docs"

    code, stdout, stderr = _run_script(
        "--output-dir",
        str(output_dir),
        "--sign-key",
        str(private_path),
        "--trusted-keys",
        str(trusted_dir),
        "--docs-dir",
        str(docs_dir),
        "--generated-at",
        "2026-12-22T00:00:00Z",
        "--json",
    )

    assert code == 0, f"{stdout}\n{stderr}"
    result = json.loads(stdout)
    assert result["ok"] is True
    assert result["plugins"] == 1
    assert result["versions"] == 1
    assert result["source"] == {"id": "official", "name": "xadmin 官方插件源"}
    assert result["generated_at"] == "2026-12-22T00:00:00Z"

    index_path = output_dir / "xadmin-plugin-index.json"
    archive_name = f"{EXPECTED_PACKAGE_ID}-{EXPECTED_VERSION}.xadminpkg"
    archive_path = output_dir / archive_name
    assert Path(result["index"]) == index_path
    assert index_path.is_file()
    assert archive_path.is_file()
    assert len(result["archives"]) == 1
    entry = result["archives"][0]
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    assert entry["package_id"] == EXPECTED_PACKAGE_ID
    assert entry["version"] == EXPECTED_VERSION
    assert entry["file"] == str(archive_path)
    assert entry["sha256"] == digest
    assert entry["size"] == archive_path.stat().st_size
    assert entry["signature_key_id"] == KEY_ID
    assert entry["download_url"] == EXPECTED_DOWNLOAD_URL

    payload = json.loads(index_path.read_text(encoding="utf-8"))
    parsed = parse_index(payload, index_url=INDEX_URL)
    plugin = parsed["plugins"][0]
    assert plugin["id"] == EXPECTED_PACKAGE_ID
    assert plugin["latest"] == EXPECTED_VERSION
    version = plugin["versions"][0]
    assert version["sha256"] == digest
    assert version["size"] == archive_path.stat().st_size
    assert version["download_url"] == EXPECTED_DOWNLOAD_URL
    assert version["signature"] is not None
    assert version["signature"]["algorithm"] == "ed25519"
    assert version["signature"]["keyId"] == KEY_ID
    assert version["signature"]["value"]

    from devtools.services.xadmin_cli.package_archive import verify_archive

    verified = verify_archive(archive_path, key_path=public_path, policy="signed-only")
    assert verified.problems == ()
    assert verified.package_id == EXPECTED_PACKAGE_ID
    assert verified.version == EXPECTED_VERSION
    assert verified.signature == "ed25519"
    assert verified.signature_ok is True
    assert verified.signer_key_id == KEY_ID

    docs_plugins = docs_dir / "public" / "plugins"
    assert sorted(result["docs_synced"]) == sorted(
        [str(docs_plugins / "xadmin-plugin-index.json"), str(docs_plugins / archive_name)]
    )
    assert (docs_plugins / "xadmin-plugin-index.json").read_bytes() == index_path.read_bytes()
    assert (docs_plugins / archive_name).read_bytes() == archive_path.read_bytes()


def test_build_official_market_index_rejects_wrong_trusted_public_key(tmp_path: Path):
    private_path, _trusted_dir, _public_path = _write_keypair(tmp_path / "signer")
    _other_private, other_trusted_dir, _other_public = _write_keypair(tmp_path / "other")
    output_dir = tmp_path / "out"

    code, stdout, _stderr = _run_script(
        "--output-dir",
        str(output_dir),
        "--sign-key",
        str(private_path),
        "--trusted-keys",
        str(other_trusted_dir),
        "--force",
        "--json",
    )

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert "XADM-PKG-403" in payload["error"] or "签名" in payload["error"]
    assert not (output_dir / f"{EXPECTED_PACKAGE_ID}-{EXPECTED_VERSION}.xadminpkg").exists()
    assert not (output_dir / "xadmin-plugin-index.json").exists()


def test_build_official_market_index_is_deterministic_and_requires_force(tmp_path: Path):
    private_path, trusted_dir, _public_path = _write_keypair(tmp_path / "keys")
    common = [
        "--sign-key",
        str(private_path),
        "--trusted-keys",
        str(trusted_dir),
        "--generated-at",
        "2026-12-22T00:00:00Z",
    ]
    first = tmp_path / "first"
    second = tmp_path / "second"
    for target in (first, second):
        code, stdout, stderr = _run_script("--output-dir", str(target), *common, "--json")
        assert code == 0, f"{stdout}\n{stderr}"
    archive_name = f"{EXPECTED_PACKAGE_ID}-{EXPECTED_VERSION}.xadminpkg"
    assert (first / "xadmin-plugin-index.json").read_bytes() == (second / "xadmin-plugin-index.json").read_bytes()
    assert (first / archive_name).read_bytes() == (second / archive_name).read_bytes()

    code, stdout, _stderr = _run_script("--output-dir", str(first), *common, "--json")
    assert code == 1
    assert "非空" in json.loads(stdout)["error"]

    docs_dir = tmp_path / "docs"
    docs_plugins = docs_dir / "public" / "plugins"
    docs_plugins.mkdir(parents=True)
    stale_index = docs_plugins / "xadmin-plugin-index.json"
    stale_index.write_text('{"stale": true}', encoding="utf-8")
    code, stdout, _stderr = _run_script(
        "--output-dir", str(tmp_path / "third"), *common, "--docs-dir", str(docs_dir), "--json"
    )
    assert code == 1
    assert "文档站" in json.loads(stdout)["error"]
    assert stale_index.read_text(encoding="utf-8") == '{"stale": true}'

    code, stdout, stderr = _run_script(
        "--output-dir",
        str(tmp_path / "third"),
        *common,
        "--docs-dir",
        str(docs_dir),
        "--force",
        "--json",
    )
    assert code == 0, f"{stdout}\n{stderr}"
    assert json.loads(stdout)["ok"] is True
    assert stale_index.read_bytes() == (first / "xadmin-plugin-index.json").read_bytes()


def test_workflow_wires_official_market_builder_and_only_uploads_artifact():
    workflow = REPO_ROOT / ".github" / "workflows" / "build-official-plugin-market-index.yml"
    text = workflow.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "scripts/build_official_plugin_market_index.py" in text
    assert "--output-dir dist/official-plugin-market" in text
    assert "XADMIN_OFFICIAL_MARKET_SIGNING_KEY" in text
    assert "actions/upload-artifact@" in text
    assert "retention-days: 14" in text
    assert "softprops/action-gh-release" not in text
    assert "uv publish" not in text
