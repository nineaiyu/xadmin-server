# -*- coding: utf-8 -*-
"""runtime 扩展签名信任策略守护（可信公钥目录、signed-only 与开发模式）。"""

import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from django.test import RequestFactory

from devtools.services.extensions_store import (
    load_runtime_extension_manifests,
    resolve_runtime_extension_asset,
)
from devtools.services.extensions_trust import (
    SIGNATURE_STATUS_TRUSTED,
    SIGNATURE_STATUS_UNSIGNED,
    SIGNATURE_STATUS_UNTRUSTED,
    canonical_signature_payload,
    is_manifest_trusted,
    load_trusted_keys,
    signature_status,
)
from devtools.views.extensions import runtime_extension_asset, runtime_extension_index

MANIFEST_FILENAME = "xadmin.extension.json"
ASSET_CONTENTS: dict[str, bytes] = {
    "entry.js": b"export default {};",
    "style.css": b".acme { color: red; }",
    "extra.css": b".extra { color: blue; }",
}


def _base_manifest(**overrides: Any) -> dict[str, Any]:
    import hashlib

    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "id": "acme-demo",
        "name": "Acme Demo",
        "version": "1.0.0",
        "entry": "entry.js",
        "styles": ["style.css"],
        "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in ASSET_CONTENTS.items()},
    }
    manifest.update(overrides)
    return manifest


def _sign_manifest(
    manifest: dict[str, Any], private_key: Ed25519PrivateKey, key_id: str = "acme-demo"
) -> dict[str, Any]:
    unsigned = {key: value for key, value in manifest.items() if key != "signature"}
    signature = private_key.sign(canonical_signature_payload(unsigned))
    signed = dict(unsigned)
    signed["signature"] = {
        "algorithm": "ed25519",
        "keyId": key_id,
        "value": base64.b64encode(signature).decode("ascii"),
    }
    return signed


def _public_key_bytes(public_key: Ed25519PublicKey, key_format: str) -> bytes:
    if key_format == "raw":
        return public_key.public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
    return public_key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _write_trusted_key(base: Path, key_id: str, public_key: Ed25519PublicKey, key_format: str = "pem") -> Path:
    trusted_dir = base / "extensions" / "trusted_keys"
    trusted_dir.mkdir(parents=True, exist_ok=True)
    path = trusted_dir / f"{key_id}.pub"
    path.write_bytes(_public_key_bytes(public_key, key_format))
    return path


def _write_extension(
    base: Path,
    manifest: dict[str, Any],
    *,
    extension_id: str = "acme-demo",
    version: str = "1.0.0",
) -> Path:
    ext_dir = base / "extensions" / extension_id / version
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / MANIFEST_FILENAME).write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    for relative_path, content in ASSET_CONTENTS.items():
        target = ext_dir / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return ext_dir


def _index_extensions() -> list[dict[str, Any]]:
    request = RequestFactory().get("/api/xadmin/extensions/index.json")
    response = runtime_extension_index(request)
    body = json.loads(response.content)
    return list(body["extensions"])


def _asset_response(
    extension_id: str = "acme-demo",
    version: str = "1.0.0",
    path: str = "entry.js",
) -> Any:
    request = RequestFactory().get(f"/api/xadmin/extensions/{extension_id}/{version}/{path}")
    return runtime_extension_asset(request, extension_id=extension_id, version=version, path=path)


def _response_bytes(response: Any) -> bytes:
    if getattr(response, "streaming", False):
        return b"".join(response.streaming_content)
    return bytes(response.content)


@pytest.fixture
def key_pair() -> tuple[Ed25519PrivateKey, Ed25519PublicKey]:
    private_key = Ed25519PrivateKey.generate()
    return private_key, private_key.public_key()


def test_canonical_payload_normalizes_and_excludes_signature():
    manifest = {
        "name": "演示 扩展",
        "id": "demo",
        "version": "1.0.0",
        "entry": "entry.js",
    }
    expected = '{"entry":"entry.js","id":"demo","name":"演示 扩展","version":"1.0.0"}'.encode()
    assert canonical_signature_payload({**manifest, "signature": {"algorithm": "ed25519"}}) == expected
    reordered = {key: manifest[key] for key in reversed(list(manifest))}
    assert canonical_signature_payload(reordered) == expected
    assert canonical_signature_payload({"b": 1, "a": [True, None]}) == b'{"a":[true,null],"b":1}'


def test_signature_status_and_trust_policy_truth_table(key_pair, tmp_path: Path):
    private_key, public_key = key_pair
    trusted_keys = load_trusted_keys(tmp_path)
    assert trusted_keys == {}

    unsigned = _base_manifest()
    assert signature_status(unsigned, {}) == SIGNATURE_STATUS_UNSIGNED
    assert is_manifest_trusted(unsigned, {}, policy="signed-only") is False
    assert is_manifest_trusted(unsigned, {}, policy="allow-unsigned") is True
    assert is_manifest_trusted(unsigned, trusted_keys, policy="signed-only") is False
    assert is_manifest_trusted(unsigned, trusted_keys, policy="allow-unsigned") is True

    valid = _sign_manifest(unsigned, private_key)
    loaded_keys = {"acme-demo": public_key}
    assert signature_status(valid, loaded_keys) == SIGNATURE_STATUS_TRUSTED
    assert is_manifest_trusted(valid, loaded_keys, policy="signed-only") is True
    assert is_manifest_trusted(valid, loaded_keys, policy="allow-unsigned") is True
    assert is_manifest_trusted(valid, {}) is False
    assert is_manifest_trusted(valid, {}, policy="allow-unsigned") is False
    assert is_manifest_trusted(unsigned, loaded_keys, policy="signed-only") is False

    forged = {**unsigned, "signature": {"algorithm": "ed25519", "keyId": "acme-demo", "value": "AAAA"}}
    assert signature_status(forged, {}) == SIGNATURE_STATUS_UNTRUSTED
    assert signature_status(forged, loaded_keys) == SIGNATURE_STATUS_UNTRUSTED
    assert is_manifest_trusted(forged, loaded_keys) is False
    assert is_manifest_trusted(forged, loaded_keys, policy="allow-unsigned") is False


def test_load_trusted_keys_parses_pem_and_raw_and_ignores_invalid(tmp_path: Path, key_pair):
    private_key, public_key = key_pair
    _write_trusted_key(tmp_path, "pem-key", public_key, "pem")
    _write_trusted_key(tmp_path, "raw-key", public_key, "raw")
    trusted_dir = tmp_path / "extensions" / "trusted_keys"
    (trusted_dir / "broken.pub").write_bytes(b"not a public key")
    (trusted_dir / "truncated.pub").write_bytes(b"\x01" * 31)
    (trusted_dir / "ignored.txt").write_bytes(_public_key_bytes(public_key, "pem"))
    _write_trusted_key(tmp_path, "second-pem-key", public_key, "pem")

    keys = load_trusted_keys(tmp_path)

    assert sorted(keys) == ["pem-key", "raw-key", "second-pem-key"]
    signed = _sign_manifest(_base_manifest(), private_key, key_id="raw-key")
    assert is_manifest_trusted(signed, keys) is True
    assert is_manifest_trusted(_base_manifest(), keys, policy="signed-only") is False


def test_non_ed25519_pem_key_is_ignored(tmp_path: Path):
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = rsa_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    trusted_dir = tmp_path / "extensions" / "trusted_keys"
    trusted_dir.mkdir(parents=True)
    (trusted_dir / "rsa-key.pub").write_bytes(pem)

    assert load_trusted_keys(tmp_path) == {}
    unsigned = _base_manifest()
    _write_extension(tmp_path, unsigned)
    assert load_runtime_extension_manifests(tmp_path) == [unsigned]


def test_invalid_public_keys_alone_keep_dev_mode(tmp_path: Path, settings):
    settings.BASE_DIR = str(tmp_path)
    trusted_dir = tmp_path / "extensions" / "trusted_keys"
    trusted_dir.mkdir(parents=True)
    (trusted_dir / "broken.pub").write_bytes(b"definitely not a key")
    _write_extension(tmp_path, _base_manifest())

    assert load_trusted_keys(tmp_path) == {}
    assert [item["id"] for item in _index_extensions()] == ["acme-demo"]
    assert _asset_response().status_code == 200


@pytest.mark.parametrize("key_format", ["pem", "raw"])
def test_valid_signature_passes_index_and_asset(tmp_path: Path, settings, key_pair, key_format: str):
    settings.BASE_DIR = str(tmp_path)
    private_key, public_key = key_pair
    _write_trusted_key(tmp_path, "acme-demo", public_key, key_format)
    signed = _sign_manifest(_base_manifest(), private_key)
    _write_extension(tmp_path, signed)

    assert load_runtime_extension_manifests(tmp_path) == [signed]
    assert _index_extensions() == [signed]
    response = _asset_response()
    assert response.status_code == 200
    assert _response_bytes(response) == ASSET_CONTENTS["entry.js"]
    assert _asset_response(path=MANIFEST_FILENAME).status_code == 200
    asset = resolve_runtime_extension_asset(tmp_path, "acme-demo", "1.0.0", "entry.js")
    assert asset is not None
    assert asset.relative_path == "entry.js"


def test_signed_only_mode_filters_unsigned_and_untrusted(tmp_path: Path, settings, key_pair, monkeypatch):
    settings.BASE_DIR = str(tmp_path)
    monkeypatch.setenv("XADMIN_PACKAGE_SIGNATURE_POLICY", "signed-only")
    private_key, public_key = key_pair
    _write_trusted_key(tmp_path, "acme-demo", public_key)
    signed = _sign_manifest(_base_manifest(), private_key)
    _write_extension(tmp_path, signed, extension_id="acme-demo")
    unsigned = _base_manifest(id="unsigned-ext")
    _write_extension(tmp_path, unsigned, extension_id="unsigned-ext")
    unknown_key = _sign_manifest(_base_manifest(id="unknown-key"), private_key, key_id="other-key")
    _write_extension(tmp_path, unknown_key, extension_id="unknown-key")

    assert load_runtime_extension_manifests(tmp_path) == [signed]
    assert _index_extensions() == [signed]
    assert _asset_response("acme-demo").status_code == 200
    assert _asset_response("unsigned-ext").status_code == 404
    assert _asset_response("unknown-key").status_code == 404
    assert resolve_runtime_extension_asset(tmp_path, "unsigned-ext", "1.0.0", "entry.js") is None


def test_dev_mode_allows_unsigned_but_rejects_forged_signature(tmp_path: Path, settings):
    settings.BASE_DIR = str(tmp_path)
    unsigned = _base_manifest(id="unsigned-ext")
    _write_extension(tmp_path, unsigned, extension_id="unsigned-ext")
    forged = {
        **_base_manifest(id="forged-ext"),
        "signature": {
            "algorithm": "ed25519",
            "keyId": "acme-demo",
            "value": base64.b64encode(b"\x00" * 64).decode("ascii"),
        },
    }
    _write_extension(tmp_path, forged, extension_id="forged-ext")

    assert load_runtime_extension_manifests(tmp_path) == [unsigned]
    assert _index_extensions() == [unsigned]
    assert _asset_response("unsigned-ext").status_code == 200
    assert _asset_response("forged-ext").status_code == 404


TAMPER_CASES: list[tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]] = [
    ("name", lambda m: {**m, "name": "Tampered"}),
    ("version", lambda m: {**m, "version": "1.0.1"}),
    ("entry", lambda m: {**m, "entry": "entry.js", "styles": ["style.css", "extra.css"]}),
    ("files", lambda m: {**m, "files": {"entry.js": "1" * 64, "style.css": "0" * 64}}),
    ("extra-field", lambda m: {**m, "host": ">=5.1,<6"}),
]


@pytest.mark.parametrize(("label", "tamper"), TAMPER_CASES)
def test_tampered_manifest_is_untrusted(tmp_path: Path, settings, key_pair, label: str, tamper):
    settings.BASE_DIR = str(tmp_path)
    private_key, public_key = key_pair
    _write_trusted_key(tmp_path, "acme-demo", public_key)
    signed = _sign_manifest(_base_manifest(), private_key)
    tampered = tamper(dict(signed))
    _write_extension(tmp_path, tampered)

    trusted_keys = load_trusted_keys(tmp_path)
    assert signature_status(tampered, trusted_keys) == SIGNATURE_STATUS_UNTRUSTED, label
    assert is_manifest_trusted(tampered, trusted_keys) is False
    assert load_runtime_extension_manifests(tmp_path) == []
    assert _asset_response().status_code == 404


def test_structural_signature_violations_are_untrusted(tmp_path: Path, key_pair):
    private_key, public_key = key_pair
    trusted_keys = {"acme-demo": public_key}
    valid = _sign_manifest(_base_manifest(), private_key)
    valid_signature = dict(valid["signature"])

    bad_signature_values: list[tuple[str, Any]] = [
        ("非对象", "not-object"),
        ("数组", []),
        ("空对象", {}),
        ("未知算法", {**valid_signature, "algorithm": "rsa"}),
        ("缺失 keyId", {k: v for k, v in valid_signature.items() if k != "keyId"}),
        ("空 keyId", {**valid_signature, "keyId": ""}),
        ("空白 keyId", {**valid_signature, "keyId": "   "}),
        ("未知 keyId", {**valid_signature, "keyId": "missing"}),
        ("缺失 value", {k: v for k, v in valid_signature.items() if k != "value"}),
        ("空 value", {**valid_signature, "value": ""}),
        ("非法 base64 字符", {**valid_signature, "value": "!!!!"}),
        ("非法 base64 填充", {**valid_signature, "value": "abc"}),
        ("多余字段", {**valid_signature, "extra": True}),
    ]
    for _label, bad_signature in bad_signature_values:
        candidate = {**_base_manifest(), "signature": bad_signature}
        assert is_manifest_trusted(candidate, trusted_keys) is False

    wrong_signature = dict(valid)
    wrong_signature["signature"] = {
        **valid_signature,
        "value": base64.b64encode(b"\x01" * 64).decode("ascii"),
    }
    assert is_manifest_trusted(wrong_signature, trusted_keys) is False


def test_default_policy_reads_trust_store_and_falls_back_conservatively(monkeypatch):
    from devtools.services import trust_store

    unsigned = _base_manifest()
    monkeypatch.setattr(trust_store, "package_signature_policy", lambda: "allow-unsigned")
    assert is_manifest_trusted(unsigned, {}) is True
    monkeypatch.setattr(trust_store, "package_signature_policy", lambda: "signed-only")
    assert is_manifest_trusted(unsigned, {}) is False

    def _boom() -> str:
        raise RuntimeError("trust store unavailable")

    monkeypatch.setattr(trust_store, "package_signature_policy", _boom)
    assert is_manifest_trusted(unsigned, {}) is False


def test_load_runtime_extension_manifests_respects_policy(tmp_path: Path, monkeypatch):
    from devtools.services import trust_store

    unsigned = _base_manifest(id="unsigned-ext")
    _write_extension(tmp_path, unsigned, extension_id="unsigned-ext")

    monkeypatch.setattr(trust_store, "package_signature_policy", lambda: "signed-only")
    assert load_runtime_extension_manifests(tmp_path) == []
    assert resolve_runtime_extension_asset(tmp_path, "unsigned-ext", "1.0.0", "entry.js") is None

    monkeypatch.setattr(trust_store, "package_signature_policy", lambda: "allow-unsigned")
    assert load_runtime_extension_manifests(tmp_path) == [unsigned]
    assert resolve_runtime_extension_asset(tmp_path, "unsigned-ext", "1.0.0", "entry.js") is not None


def test_sample_acme_demo_signature_is_trusted():
    repo_root = Path(__file__).resolve().parents[3]
    ext_root = repo_root / "extensions"
    if not (ext_root / "acme-demo" / "1.0.0" / MANIFEST_FILENAME).is_file():
        pytest.skip("示例扩展目录缺失")

    manifests = load_runtime_extension_manifests(repo_root)
    sample = [item for item in manifests if item.get("id") == "acme-demo"]
    assert sample, "签名示例 acme-demo 应通过信任校验并出现在索引中"
    assert sample[0]["signature"]["algorithm"] == "ed25519"
    assert sample[0]["signature"]["keyId"] == "acme-demo"
    assert is_manifest_trusted(sample[0], load_trusted_keys(repo_root)) is True
    asset = resolve_runtime_extension_asset(repo_root, "acme-demo", "1.0.0", "entry.js")
    assert asset is not None
    assert asset.relative_path == "entry.js"


def test_manifest_and_trust_cache_invalidate_on_file_changes(tmp_path: Path, settings, key_pair):
    from devtools.services.extensions_store import reset_extension_caches

    reset_extension_caches()
    settings.BASE_DIR = str(tmp_path)
    private_key, public_key = key_pair
    _write_trusted_key(tmp_path, "acme-demo", public_key)
    signed = _sign_manifest(_base_manifest(), private_key)
    _write_extension(tmp_path, signed)

    assert [item["id"] for item in load_runtime_extension_manifests(tmp_path)] == ["acme-demo"]
    assert _asset_response().status_code == 200

    # 清单信任/内容变化（同路径改写、mtime/size 变化）后缓存失效
    changed = dict(signed)
    changed["version"] = "1.1.0"
    changed = _sign_manifest(changed, private_key)
    ext_dir_v2 = tmp_path / "extensions" / "acme-demo" / "1.1.0"
    ext_dir_v2.mkdir(parents=True)
    (ext_dir_v2 / MANIFEST_FILENAME).write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
    for relative_path, content in ASSET_CONTENTS.items():
        target = ext_dir_v2 / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    assert "1.1.0" in [item["version"] for item in load_runtime_extension_manifests(tmp_path)]

    # 可信公钥目录变化（删除公钥）后缓存失效，清单不再可信
    for path in (tmp_path / "extensions" / "trusted_keys").glob("*.pub"):
        path.unlink()
    assert load_runtime_extension_manifests(tmp_path) == []
    assert _asset_response().status_code == 404


def test_index_skips_manifest_missing_files_or_entry(tmp_path: Path, settings):
    settings.BASE_DIR = str(tmp_path)
    missing_files = tmp_path / "extensions" / "no-files" / "1.0.0"
    missing_files.mkdir(parents=True)
    (missing_files / MANIFEST_FILENAME).write_text(
        json.dumps({"id": "no-files", "version": "1.0.0", "entry": "entry.js"}), encoding="utf-8"
    )
    missing_entry = tmp_path / "extensions" / "no-entry" / "1.0.0"
    missing_entry.mkdir(parents=True)
    (missing_entry / MANIFEST_FILENAME).write_text(
        json.dumps({"id": "no-entry", "version": "1.0.0", "files": {"entry.js": "0" * 64}}), encoding="utf-8"
    )
    assert load_runtime_extension_manifests(tmp_path) == []
