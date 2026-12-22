# -*- coding: utf-8 -*-
"""归档信任库守护：可信公钥目录、签名策略、HTTP 签名包安装、CLI 透传与可选审计。"""

from __future__ import annotations

import io
import json
import sys
import types
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings

from devtools.services import trust_store
from devtools.services.plugin_runtime_host import RuntimePluginHost, reset_runtime_host
from devtools.services.trust_store import (
    DEFAULT_SIGNATURE_POLICY,
    POLICY_ALLOW_UNSIGNED,
    POLICY_SIGNED_ONLY,
    normalize_signature_policy,
    package_signature_policy,
    policy_source,
    trust_store_summary,
    trusted_keys,
    verify_archive_with_trust,
)
from devtools.services.xadmin_cli.package_archive import verify_archive
from tests.unit.devtools._plugin_runtime_helpers import (
    build_plugin_archive,
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)

BASE = "/api/xadmin/plugins"
POLICY_ENV = "XADMIN_PACKAGE_SIGNATURE_POLICY"


def _write_keypair(root: Path, prefix: str = "release-2026") -> tuple[Path, bytes]:
    """生成 Ed25519 密钥对：返回 raw 私钥路径与 PEM 公钥字节（文件名即签名 keyId）。"""

    private = Ed25519PrivateKey.generate()
    private_path = root / f"{prefix}.priv"
    private_path.write_bytes(
        private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_path, public_pem


def _write_trusted_key(base: Path, key_id: str, public_pem: bytes) -> Path:
    directory = base / "extensions" / "trusted_keys"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{key_id}.pub"
    path.write_bytes(public_pem)
    return path


def _archive(
    tmp_path: Path,
    *,
    signed_with: Path | None = None,
    version: str = "1.0.0",
    value: str = "v1",
) -> Path:
    tag = signed_with.name if signed_with is not None else "unsigned"
    staging = tmp_path / f"staging-{version}-{value}-{tag}"
    plugin_dir = write_plugin(staging, "acme_signed", version=version, source=plugin_source(value))
    archive = tmp_path / "archives" / f"acme_signed-{version}-{value}-{tag}.xadminpkg"
    return build_plugin_archive(plugin_dir, archive, sign_key=signed_with)


def _rewrite_zip(source: Path, target: Path, mutate) -> Path:
    with zipfile.ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    mutate(entries)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(entries):
            archive.writestr(name, entries[name])
    return target


def _upload(data: bytes, name: str = "acme.xadminpkg") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, data, content_type="application/zip")


def _run(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def test_signature_policy_pytest_default_and_debug_flags(monkeypatch, settings):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/unit/devtools/test_plugin_trust_store.py::test (call)")
    monkeypatch.delenv(POLICY_ENV, raising=False)
    settings.XADMIN_PACKAGE_SIGNATURE_POLICY = ""
    assert DEFAULT_SIGNATURE_POLICY == POLICY_SIGNED_ONLY
    with override_settings(DEBUG=False, DEBUG_DEV=False):
        assert package_signature_policy() == POLICY_ALLOW_UNSIGNED
        assert policy_source() == "test"

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    with override_settings(DEBUG=False, DEBUG_DEV=False):
        assert package_signature_policy() == POLICY_SIGNED_ONLY
        assert policy_source() == "default"
    with override_settings(DEBUG=True, DEBUG_DEV=False):
        assert package_signature_policy() == POLICY_ALLOW_UNSIGNED
        assert policy_source() == "debug"
    with override_settings(DEBUG=False, DEBUG_DEV=True):
        assert package_signature_policy() == POLICY_ALLOW_UNSIGNED
        assert policy_source() == "debug"


def test_signature_policy_explicit_env_and_settings(monkeypatch, settings):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv(POLICY_ENV, raising=False)
    settings.XADMIN_PACKAGE_SIGNATURE_POLICY = ""
    with override_settings(DEBUG=False, DEBUG_DEV=False):
        monkeypatch.setenv(POLICY_ENV, "  Signed-Only  ")
        settings.XADMIN_PACKAGE_SIGNATURE_POLICY = POLICY_ALLOW_UNSIGNED
        assert package_signature_policy() == POLICY_SIGNED_ONLY
        assert policy_source() == "env"

        # 非法环境变量告警并忽略，继续读取 settings
        monkeypatch.setenv(POLICY_ENV, "unknown-policy")
        assert package_signature_policy() == POLICY_ALLOW_UNSIGNED
        assert policy_source() == "settings"

        # 环境变量与 settings 均非法时回落到生产默认 signed-only
        settings.XADMIN_PACKAGE_SIGNATURE_POLICY = "bogus"
        assert package_signature_policy() == POLICY_SIGNED_ONLY
        assert policy_source() == "default"

        monkeypatch.delenv(POLICY_ENV, raising=False)
        settings.XADMIN_PACKAGE_SIGNATURE_POLICY = " ALLOW_UNSIGNED "
        assert package_signature_policy() == POLICY_ALLOW_UNSIGNED
        assert policy_source() == "settings"


def test_signature_policy_without_django_settings_is_conservative(monkeypatch):
    monkeypatch.delenv(POLICY_ENV, raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(trust_store, "_settings_value", lambda name: None)
    assert package_signature_policy() == POLICY_SIGNED_ONLY
    assert policy_source() == "default"

    monkeypatch.setenv(POLICY_ENV, POLICY_ALLOW_UNSIGNED)
    assert package_signature_policy() == POLICY_ALLOW_UNSIGNED
    assert policy_source() == "env"


def test_normalize_signature_policy_fallback_and_normalization():
    assert normalize_signature_policy(None) == POLICY_SIGNED_ONLY
    assert normalize_signature_policy("") == POLICY_SIGNED_ONLY
    assert normalize_signature_policy("unknown") == POLICY_SIGNED_ONLY
    assert normalize_signature_policy(" ALLOW_UNSIGNED ") == POLICY_ALLOW_UNSIGNED
    assert normalize_signature_policy("Signed-Only") == POLICY_SIGNED_ONLY


def test_trusted_keys_and_summary_from_base_dir(tmp_path: Path, settings, monkeypatch):
    monkeypatch.delenv(POLICY_ENV, raising=False)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/unit/devtools/test_plugin_trust_store.py::test (call)")
    settings.XADMIN_PACKAGE_SIGNATURE_POLICY = ""
    _private, public_pem = _write_keypair(tmp_path)
    _write_trusted_key(tmp_path, "release-2026", public_pem)
    settings.BASE_DIR = str(tmp_path)

    keys = trusted_keys()
    assert sorted(keys) == ["release-2026"]

    summary = trust_store_summary()
    assert summary["policy"] == POLICY_ALLOW_UNSIGNED
    assert summary["policy_source"] == "test"
    assert summary["trusted_key_ids"] == ["release-2026"]
    assert summary["trusted_key_count"] == 1
    assert str(tmp_path / "extensions" / "trusted_keys") == summary["trusted_keys_dir"]
    assert "BEGIN PUBLIC KEY" not in json.dumps(summary, ensure_ascii=False)


def test_verify_signed_archive_with_trusted_key_dir(tmp_path: Path, settings):
    private, public_pem = _write_keypair(tmp_path)
    _write_trusted_key(tmp_path, "release-2026", public_pem)
    settings.BASE_DIR = str(tmp_path)
    archive = _archive(tmp_path, signed_with=private)

    verified = verify_archive_with_trust(archive, policy=POLICY_SIGNED_ONLY)
    assert verified.problems == ()
    assert verified.signature == "ed25519"
    assert verified.signature_ok is True

    keys = trusted_keys()
    direct = verify_archive(archive, trusted_keys=keys, policy=POLICY_SIGNED_ONLY)
    assert direct.problems == ()
    assert direct.signature_ok is True

    other_private, other_pem = _write_keypair(tmp_path, prefix="other")
    other_archive = _archive(tmp_path, signed_with=other_private, version="1.1.0", value="v2")
    wrong = verify_archive_with_trust(other_archive, policy=POLICY_SIGNED_ONLY)
    assert wrong.problems[0].code == "XADM-PKG-403"
    assert wrong.signature_ok is False

    missing = verify_archive_with_trust(other_archive, policy=POLICY_SIGNED_ONLY, trusted_keys={})
    assert missing.problems[0].code == "XADM-PKG-403"

    assert other_pem != public_pem


def test_verify_signed_archive_tamper_detection(tmp_path: Path, settings):
    private, public_pem = _write_keypair(tmp_path)
    _write_trusted_key(tmp_path, "release-2026", public_pem)
    settings.BASE_DIR = str(tmp_path)
    archive = _archive(tmp_path, signed_with=private)

    tampered_content = _rewrite_zip(
        archive,
        tmp_path / "tampered-content.xadminpkg",
        lambda entries: entries.__setitem__("files/plugin.py", b"raise RuntimeError('evil')\n"),
    )
    content_result = verify_archive_with_trust(tampered_content, policy=POLICY_SIGNED_ONLY)
    assert content_result.signature_ok is True
    assert "XADM-PKG-402" in {item.code for item in content_result.problems}

    def tamper_signature(entries):
        entries["signature.ed25519"] = b"AAAA" + entries["signature.ed25519"][4:]

    tampered_sig = _rewrite_zip(archive, tmp_path / "tampered-sig.xadminpkg", tamper_signature)
    sig_result = verify_archive_with_trust(tampered_sig, policy=POLICY_SIGNED_ONLY)
    assert sig_result.signature_ok is False
    assert sig_result.problems[0].code == "XADM-PKG-403"


def test_unsigned_archive_policy(tmp_path: Path, settings, monkeypatch):
    settings.BASE_DIR = str(tmp_path)
    monkeypatch.delenv(POLICY_ENV, raising=False)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/unit/devtools/test_plugin_trust_store.py::test (call)")
    settings.XADMIN_PACKAGE_SIGNATURE_POLICY = ""
    archive = _archive(tmp_path)

    # pytest 环境下信任库默认仍为 allow-unsigned
    default_result = verify_archive_with_trust(archive)
    assert default_result.problems == ()
    assert default_result.signature == "none"
    assert default_result.signature_ok is None

    # 直接调用 verify_archive 且未传 policy 时回退保守默认 signed-only
    strict_default = verify_archive(archive)
    assert strict_default.problems[0].code == "XADM-PKG-403"
    assert strict_default.signature_ok is False

    allowed = verify_archive_with_trust(archive, policy=POLICY_ALLOW_UNSIGNED)
    assert allowed.problems == ()

    rejected = verify_archive(archive, policy=POLICY_SIGNED_ONLY)
    assert rejected.problems[0].code == "XADM-PKG-403"
    assert "signed-only" in rejected.problems[0].message
    assert rejected.signature_ok is False

    monkeypatch.setenv(POLICY_ENV, POLICY_SIGNED_ONLY)
    env_rejected = verify_archive_with_trust(archive)
    assert env_rejected.problems[0].code == "XADM-PKG-403"


@pytest.mark.django_db
def test_http_install_signed_archive_with_trusted_key_dir(auth_client, tmp_path: Path, monkeypatch):
    runtime_root = tmp_path / "runtime"
    monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(runtime_root))
    monkeypatch.setenv(POLICY_ENV, POLICY_SIGNED_ONLY)
    reset_runtime_host()
    try:
        private, public_pem = _write_keypair(tmp_path)
        _write_trusted_key(tmp_path, "release-2026", public_pem)
        signed = _archive(tmp_path, signed_with=private)

        with override_settings(BASE_DIR=str(tmp_path)):
            response = auth_client.post(
                f"{BASE}/install",
                {"file": _upload(signed.read_bytes())},
                format="multipart",
            )

        assert response.status_code == 200, response.data
        assert response.data["data"]["ok"] is True
        assert (runtime_root / "acme_signed" / "xadmin.json").is_file()

        unsigned = _archive(tmp_path, version="1.1.0", value="v2")
        with override_settings(BASE_DIR=str(tmp_path)):
            rejected = auth_client.post(
                f"{BASE}/install",
                {"file": _upload(unsigned.read_bytes())},
                format="multipart",
            )

        assert rejected.status_code == 400
        assert rejected.data["data"]["problems"][0]["code"] == "XADM-PKG-403"
    finally:
        reset_runtime_host()


def test_archive_audit_is_optional_and_non_blocking(tmp_path: Path, monkeypatch):
    host = RuntimePluginHost(tmp_path / "runtime")
    archive = _archive(tmp_path)
    recorded: list[dict] = []
    fake = types.ModuleType("devtools.services.plugin_audit")

    def record_plugin_audit(**kwargs):
        recorded.append(kwargs)

    fake.record_plugin_audit = record_plugin_audit  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "devtools.services.plugin_audit", fake)

    installed = host.install_archive(archive)
    assert installed["ok"] is True, installed
    assert recorded[-1]["action"] == "install"
    assert recorded[-1]["package_id"] == "acme_signed"
    assert recorded[-1]["version"] == "1.0.0"
    assert recorded[-1]["error"] == ""

    missing = host.install_archive(tmp_path / "absent.xadminpkg")
    assert missing["ok"] is False
    assert recorded[-1]["action"] == "install"
    assert recorded[-1]["error"]

    def boom(**kwargs):
        raise RuntimeError("audit down")

    fake.record_plugin_audit = boom  # type: ignore[attr-defined]
    upgraded = host.upgrade_archive(archive)
    assert upgraded["ok"] is True, upgraded
    assert recorded[-1]["action"] == "install"

    monkeypatch.setitem(sys.modules, "devtools.services.plugin_audit", None)
    no_audit = host.upgrade_archive(archive)
    assert no_audit["ok"] is True, no_audit


def test_cli_runtime_install_and_package_verify_trusted_keys(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(POLICY_ENV, raising=False)
    private, public_pem = _write_keypair(tmp_path)
    keys_dir = tmp_path / "keys"
    keys_dir.mkdir()
    (keys_dir / "release-2026.pub").write_bytes(public_pem)
    archive = _archive(tmp_path, signed_with=private)
    runtime_root = tmp_path / "runtime"

    code, stdout, stderr = _run(
        "runtime",
        "install",
        str(archive),
        "--dir",
        str(runtime_root),
        "--trusted-keys",
        str(keys_dir),
        "--signature-policy",
        POLICY_SIGNED_ONLY,
        "--json",
    )
    assert code == 0, stderr
    assert json.loads(stdout)["ok"] is True

    unsigned = _archive(tmp_path, version="1.2.0", value="unsigned")
    code, stdout, _stderr = _run(
        "runtime",
        "install",
        str(unsigned),
        "--dir",
        str(runtime_root),
        "--trusted-keys",
        str(keys_dir),
        "--signature-policy",
        POLICY_SIGNED_ONLY,
        "--json",
    )
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-403"

    code, stdout, stderr = _run("package", "verify", str(archive), "--trusted-keys", str(keys_dir), "--json")
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["signature_ok"] is True
    assert payload["signer_key_id"] == "release-2026"


def test_verify_envelope_returns_key_id_and_bare_signature_rejected(tmp_path: Path, settings):
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private, public_pem = _write_keypair(tmp_path)
    _write_trusted_key(tmp_path, "release-2026", public_pem)
    settings.BASE_DIR = str(tmp_path)
    archive = _archive(tmp_path, signed_with=private)

    verified = verify_archive_with_trust(archive, policy=POLICY_SIGNED_ONLY)
    assert verified.problems == ()
    assert verified.signer_key_id == "release-2026"

    with zipfile.ZipFile(archive) as handle:
        checksums = handle.read("checksums.txt")
    raw_signature = Ed25519PrivateKey.from_private_bytes(private.read_bytes()).sign(checksums)
    legacy = _rewrite_zip(
        archive,
        tmp_path / "legacy-bare.xadminpkg",
        lambda entries: entries.__setitem__("signature.ed25519", base64.b64encode(raw_signature) + b"\n"),
    )
    legacy_result = verify_archive_with_trust(legacy, policy=POLICY_SIGNED_ONLY)
    assert legacy_result.signature_ok is False
    assert legacy_result.signer_key_id is None
    assert any("JSON 封装" in problem.message for problem in legacy_result.problems)
