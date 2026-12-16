# -*- coding: utf-8 -*-
"""示例 runtime 扩展 acme-demo 的签名、校验和与索引守护。"""

import hashlib
import json
from pathlib import Path
from typing import Any

from devtools.services.extensions_store import load_runtime_extension_manifests
from devtools.services.extensions_trust import (
    SIGNATURE_STATUS_TRUSTED,
    is_manifest_trusted,
    load_trusted_keys,
    signature_status,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
EXTENSION_DIR = REPO_ROOT / "extensions" / "acme-demo" / "1.0.0"
MANIFEST_FILE = EXTENSION_DIR / "xadmin.extension.json"


def _load_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))


def test_manifest_signature_trusted_by_repository_public_key():
    manifest = _load_manifest()
    trusted_keys = load_trusted_keys(REPO_ROOT)

    assert "acme-demo" in trusted_keys
    assert manifest["signature"]["keyId"] == "acme-demo"
    assert signature_status(manifest, trusted_keys) == SIGNATURE_STATUS_TRUSTED
    assert is_manifest_trusted(manifest, trusted_keys) is True


def test_repository_extensions_contain_no_private_key():
    private_markers = ("PRIVATE KEY",)
    for path in (REPO_ROOT / "extensions").rglob("*"):
        if not path.is_file():
            continue
        assert path.suffix not in {".key", ".pem"}, f"扩展目录不得包含私钥文件：{path}"
        content = path.read_text(encoding="utf-8", errors="ignore")
        assert not any(marker in content for marker in private_markers), f"扩展目录不得包含私钥：{path}"


def test_declared_file_checksums_match_repository_files():
    manifest = _load_manifest()
    files: dict[str, str] = manifest["files"]
    declared = {
        manifest["entry"],
        *manifest.get("styles", []),
        *manifest.get("locales", {}).values(),
    }

    assert set(files) == declared
    for relative_path, digest in files.items():
        actual = hashlib.sha256((EXTENSION_DIR / relative_path).read_bytes()).hexdigest()
        assert digest == actual, f"{relative_path} 的清单校验和与磁盘文件不一致"


def test_repository_extension_is_listed_by_index():
    manifests = load_runtime_extension_manifests(REPO_ROOT)

    assert [(item["id"], item["version"]) for item in manifests] == [("acme-demo", "1.0.0")]
