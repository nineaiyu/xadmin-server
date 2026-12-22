"""AESCipherV2 双格式（旧 Salted__ / v2 WebCrypto PBKDF2+AES-GCM）单测。

v2 跨端互操作向量由 Node WebCrypto（与浏览器同源实现）生成：
key = "e2e-cross-check-token"，明文 = "CrossCheck@2026 密码"。
"""

import base64
import hashlib
import logging

import pytest
from Cryptodome.Cipher import AES
from Cryptodome.Random import get_random_bytes

from common.base.crypto import AESCipherV2

# Node webcrypto 生成：PBKDF2-HMAC-SHA256 100k / AES-256-GCM / salt[16]+iv[12]+ct+tag[16]
WEBCRYPTO_VECTOR = "RgM6se8zz0QERDwTWB7MNqY7W7oCQaQrAnENQ6EyHhinCeHdP147wLAJGeO4UQTtV5C+Q74OtMq/LghhsoiEvASa"
WEBCRYPTO_KEY = "e2e-cross-check-token"
WEBCRYPTO_PLAINTEXT = "CrossCheck@2026 密码"


def _encrypt_v2(key: str, plain: str, salt: bytes | None = None, iv: bytes | None = None) -> str:
    """按 v2 协议格式构造密文（与服务端 _decrypt_v2 对偶，参数可注入便于篡改用例）。"""
    salt = salt or get_random_bytes(16)
    iv = iv or get_random_bytes(12)
    derived = hashlib.pbkdf2_hmac("sha256", key.encode(), salt, 100_000, dklen=32)
    cipher = AES.new(derived, AES.MODE_GCM, nonce=iv)
    body, tag = cipher.encrypt_and_digest(plain.encode("utf-8"))
    return AESCipherV2.V2_PREFIX + base64.b64encode(salt + iv + body + tag).decode()


class TestLegacySaltedFormat:
    def test_roundtrip(self):
        cipher = AESCipherV2("some-key")
        encrypted = cipher.encrypt("Hello 世界 123".encode()).decode()
        assert cipher.decrypt(encrypted) == "Hello 世界 123"

    def test_non_salted_input_returns_empty(self):
        assert AESCipherV2("some-key").decrypt("bm90LXNhbHRlZA==") == ""

    def test_invalid_base64_returns_empty(self):
        assert AESCipherV2("some-key").decrypt("v2:!!!not-base64!!!") == ""


class TestLegacyDecryptGate:
    """SECURITY_AES_V1_DECRYPT_ENABLED 灰度开关（v1 退役路径）。"""

    def test_legacy_rejected_when_disabled(self, settings):
        encrypted = AESCipherV2("some-key").encrypt(b"legacy-payload").decode()
        settings.SECURITY_AES_V1_DECRYPT_ENABLED = False
        assert AESCipherV2("some-key").decrypt(encrypted) == ""

    def test_v2_unaffected_when_disabled(self, settings):
        """关闭旧格式只影响 Salted__ 路径，v2 主路径不受牵连。"""
        encrypted = _encrypt_v2("some-key", "v2-payload")
        settings.SECURITY_AES_V1_DECRYPT_ENABLED = False
        assert AESCipherV2("some-key").decrypt(encrypted) == "v2-payload"

    def test_missing_setting_defaults_to_enabled(self, settings):
        """配置缺失（Settings 未加载的极端场景）按开启处理，宁可多兼容不误杀。"""
        encrypted = AESCipherV2("some-key").encrypt(b"legacy-payload").decode()
        delattr(settings, "SECURITY_AES_V1_DECRYPT_ENABLED")
        assert AESCipherV2("some-key").decrypt(encrypted) == "legacy-payload"

    def test_enabled_by_default_in_real_settings(self):
        """真实 settings（conf.py 默认值注入）下旧格式仍可解密——默认行为不变。"""
        encrypted = AESCipherV2("some-key").encrypt(b"legacy-payload").decode()
        assert AESCipherV2("some-key").decrypt(encrypted) == "legacy-payload"


class TestLegacyDecryptObservability:
    """v1 退役观测点：合法旧格式命中时留 WARNING 标记，供运维确认清零后再关闭开关。"""

    def test_legacy_hit_warns(self, caplog):
        encrypted = AESCipherV2("some-key").encrypt(b"legacy-payload").decode()
        with caplog.at_level(logging.WARNING):
            assert AESCipherV2("some-key").decrypt(encrypted) == "legacy-payload"
        assert "aes_v1_decrypt_used" in caplog.text

    def test_legacy_hit_records_caller(self, caplog):
        """命中日志带调用来源：清零路径第一步是「定位读取源」，只报命中无法定位。

        caller 指向的模块可区分「前端未升级的遗留调用点」与「未刷新的浏览器缓存」，
        缺失时运维只能看到计数，无法收敛到具体入口（2026-09-15 实测 572 条/天）。
        """
        encrypted = AESCipherV2("some-key").encrypt(b"legacy-payload").decode()
        with caplog.at_level(logging.WARNING):
            AESCipherV2("some-key").decrypt(encrypted)
        messages = [record.getMessage() for record in caplog.records if "aes_v1_decrypt_used" in record.getMessage()]
        assert len(messages) == 1
        # 本用例所在文件与函数名即调用来源
        assert "test_aes_cipher_v2.py" in messages[0]
        assert "test_legacy_hit_records_caller" in messages[0]

    def test_caller_degrades_gracefully(self):
        """栈深度不足时降级为 unknown，不影响解密结果。"""
        assert AESCipherV2._caller(depth=999) == "unknown"

    def test_v2_and_arbitrary_input_do_not_warn(self, caplog):
        """v2 主路径与任意非法输入（含非 Salted__ 的 base64）都不触发退役标记，避免日志放大。"""
        with caplog.at_level(logging.WARNING):
            assert AESCipherV2("some-key").decrypt(_encrypt_v2("some-key", "v2-payload")) == "v2-payload"
            assert AESCipherV2("some-key").decrypt("bm90LXNhbHRlZA==") == ""
            assert AESCipherV2("some-key").decrypt("v2:!!!not-base64!!!") == ""
        assert "aes_v1_decrypt_used" not in caplog.text


class TestV2Format:
    def test_cross_compat_with_webcrypto_vector(self):
        """真实 WebCrypto（浏览器同源实现）产出的 v2 密文可被服务端解密。"""
        assert AESCipherV2(WEBCRYPTO_KEY).decrypt(f"v2:{WEBCRYPTO_VECTOR}") == WEBCRYPTO_PLAINTEXT

    def test_roundtrip(self):
        encrypted = _encrypt_v2("some-key", "CrossCheck@2026 密码")
        assert encrypted.startswith("v2:")
        assert AESCipherV2("some-key").decrypt(encrypted) == "CrossCheck@2026 密码"

    def test_bytes_input_with_v2_prefix(self):
        encrypted = _encrypt_v2("some-key", "payload").encode()
        assert AESCipherV2("some-key").decrypt(encrypted) == "payload"

    def test_wrong_key_returns_empty(self):
        encrypted = _encrypt_v2("key-a", "payload")
        assert AESCipherV2("key-b").decrypt(encrypted) == ""

    def test_tampered_ciphertext_returns_empty(self):
        encrypted = _encrypt_v2("some-key", "payload")
        raw = bytearray(base64.b64decode(encrypted[len(AESCipherV2.V2_PREFIX) :]))
        raw[-1] ^= 0x01  # 破坏 GCM tag
        tampered = AESCipherV2.V2_PREFIX + base64.b64encode(bytes(raw)).decode()
        assert AESCipherV2("some-key").decrypt(tampered) == ""

    def test_truncated_body_returns_empty(self):
        encrypted = _encrypt_v2("some-key", "payload")
        raw = base64.b64decode(encrypted[len(AESCipherV2.V2_PREFIX) :])[:20]
        truncated = AESCipherV2.V2_PREFIX + base64.b64encode(raw).decode()
        assert AESCipherV2("some-key").decrypt(truncated) == ""

    def test_random_iv_produces_unique_ciphertext(self):
        assert _encrypt_v2("key", "same") != _encrypt_v2("key", "same")


@pytest.mark.parametrize(
    "key,plain",
    [
        ("verify-token-uuid-like", "P@ssw0rd!2026"),
        ("admin", "管理员密码 ABC123"),
    ],
)
def test_both_formats_share_decrypt_entry(key, plain):
    """同一密钥下旧格式与 v2 格式均能通过 decrypt 入口解出原文。"""
    cipher = AESCipherV2(key)
    legacy = cipher.encrypt(plain.encode()).decode()
    v2 = _encrypt_v2(key, plain)
    assert cipher.decrypt(legacy) == plain
    assert cipher.decrypt(v2) == plain


class TestV3LegacyMasterFallback:
    """v3 密文的主密钥回落：FIELD_ENCRYPTION_KEY 分离后旧密文必须仍可读。"""

    def test_v3_ciphertext_decrypts_with_legacy_master(self):
        from common.base.crypto import AESCipherV3

        old = AESCipherV3("old-secret")
        ciphertext = old.encrypt("sk-legacy-value")

        signer = AESCipherV3("new-master", legacy_masters=("old-secret",))

        assert signer.decrypt(ciphertext) == "sk-legacy-value"

    def test_v3_tries_all_legacy_masters(self):
        """当前主密钥认证失败时逐个尝试历史主密钥直到成功。"""
        from common.base.crypto import AESCipherV3

        old = AESCipherV3("old-secret")
        ciphertext = old.encrypt("sk-legacy-value")

        signer = AESCipherV3("new-master", legacy_masters=("other-old", "old-secret"))

        assert signer.decrypt(ciphertext) == "sk-legacy-value"

    def test_v1_cbc_ciphertext_is_rejected(self):
        """旧 CBC（Salted__）字段密文不再接受，只识别 v3 前缀。"""
        from common.base.crypto import AESCipher, AESCipherV3

        ciphertext = AESCipher("old-secret").encrypt("sk-legacy-value")

        with pytest.raises(ValueError, match="missing v3 prefix"):
            AESCipherV3("old-secret").decrypt(ciphertext)


class TestV4ChallengeFormat:
    """v4（服务端挑战密钥）格式：payload 与 v2 同构，按前缀选算法、密钥由调用方传入。"""

    def test_v4_prefix_decrypts_with_challenge_key(self):
        challenge = "srv-issued-random-challenge"
        encrypted = _encrypt_v2(challenge, "NewP@ss2026")
        v4 = AESCipherV2.V4_PREFIX + encrypted[len(AESCipherV2.V2_PREFIX) :]
        assert AESCipherV2(challenge).decrypt(v4) == "NewP@ss2026"

    def test_v4_rejects_username_key(self):
        """防降级：v4 密文不得被其它密钥（如可预测的 username）解出。"""
        challenge = "srv-issued-random-challenge"
        encrypted = _encrypt_v2(challenge, "secret-value")
        v4 = AESCipherV2.V4_PREFIX + encrypted[len(AESCipherV2.V2_PREFIX) :]
        assert AESCipherV2("predictable-username").decrypt(v4) == ""

    def test_v4_wrong_challenge_returns_empty(self):
        encrypted = _encrypt_v2("challenge-a", "payload")
        v4 = AESCipherV2.V4_PREFIX + encrypted[len(AESCipherV2.V2_PREFIX) :]
        assert AESCipherV2("challenge-b").decrypt(v4) == ""

    def test_v4_tampered_returns_empty(self):
        challenge = "srv-challenge"
        encrypted = _encrypt_v2(challenge, "payload")
        raw = bytearray(base64.b64decode(encrypted[len(AESCipherV2.V2_PREFIX) :]))
        raw[-1] ^= 0x01
        v4 = AESCipherV2.V4_PREFIX + base64.b64encode(bytes(raw)).decode()
        assert AESCipherV2(challenge).decrypt(v4) == ""
