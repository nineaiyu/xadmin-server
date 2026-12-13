#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""加密与签名基座（多 master 密钥派生 / AES / 签名 / 缓存键函数）。

原名 base/utils.py，按域更名为 crypto（「三处 utils 同名异义」收敛：本文件只做
加密，URL 枚举在 core/url_inventory.py，杂项在 common/utils/ 包）。
"""

# project : server
# filename : utils
# author : ly_13
# date : 6/2/2023
import base64
import hashlib
import os
import sys
from collections.abc import Iterable
from functools import lru_cache
from typing import Any

from Cryptodome import Random
from Cryptodome.Cipher import AES
from Cryptodome.Hash import SHA256
from Cryptodome.Protocol.KDF import HKDF
from django.forms.models import ModelChoiceIteratorValue

from common.settings_contract import kernel_required_setting, kernel_setting
from common.utils import get_logger

logger = get_logger(__name__)


class AESCipher:
    def __init__(self, key: str) -> None:
        self.key = hashlib.sha256(key.encode()).digest()

    def encrypt(self, raw: bytes | str) -> bytes:
        raw = self._pack_data(raw)
        iv = Random.new().read(AES.block_size)
        cipher = AES.new(self.key, AES.MODE_CBC, iv)
        return base64.b64encode(iv + cipher.encrypt(raw))

    def decrypt(self, enc: str | bytes) -> str:
        enc = base64.b64decode(enc)
        iv = enc[: AES.block_size]
        cipher = AES.new(self.key, AES.MODE_CBC, iv)
        return self._unpack_data(cipher.decrypt(enc[AES.block_size :]))

    @staticmethod
    def _pack_data(s: bytes | str) -> bytes:
        if isinstance(s, str):
            s = s.encode("utf-8")
        padding = (AES.block_size - len(s) % AES.block_size) * chr(AES.block_size - len(s) % AES.block_size)
        return s + padding.encode("utf-8")

    @staticmethod
    def _unpack_data(s: bytes) -> str:
        pad = s[len(s) - 1]
        return s[:-pad].decode("utf-8")


class AESCipherV3:
    """字段级加密 v3：HKDF 派生独立数据密钥 + AES-256-GCM，写新读旧。

    动机：旧 ``AESCipher`` 以 ``sha256(SECRET_KEY)`` 直接派生、AES-CBC 无完整性校验——
    SECRET_KEY 一处泄露即可同时伪造 JWT 并解密全部落库密钥，且密文可被篡改。

    格式：``v3:`` + base64(salt[16] | nonce[12] | ct | tag[16])

    - 数据密钥 = HKDF-SHA256(master=SECRET_KEY, salt=每次随机, info="xadmin-field-encryption")，
      与 JWT 签名/前端传输加密（``AESCipherV2`` 的 PBKDF2 域）密钥隔离，互不派生；
    - AES-256-GCM 同时提供机密性与完整性：密文篡改/错误密钥在解密时抛异常。

    向后兼容：``decrypt`` 对无 ``v3:`` 前缀的旧 CBC 密文回退旧实现解析，
    存量数据无需迁移（下次写入自动升级为 v3 格式）。
    """

    PREFIX = "v3:"
    SALT_LENGTH = 16
    NONCE_LENGTH = 12
    TAG_LENGTH = 16
    KEY_LENGTH = 32
    HKDF_INFO = b"xadmin-field-encryption"

    def __init__(self, key: str | bytes, legacy_masters: tuple[str | bytes, ...] = ()) -> None:
        """:param key: 当前主密钥（写路径）；:param legacy_masters: 历史主密钥（读路径兜底，
        用于 FIELD_ENCRYPTION_KEY 与 SECRET_KEY 分离后的平滑轮换——存量 v3 密文
        不记录生成密钥，解密时按「当前 → 历史」逐个尝试）。"""
        self.key = key.encode("utf-8") if isinstance(key, str) else key
        self.legacy_masters = tuple(m.encode("utf-8") if isinstance(m, str) else m for m in legacy_masters)
        # v1（CBC）密文不记录生成密钥：按「当前 → 历史」逐个尝试，与 v3 同口径。
        # 历史实现固定用当前主密钥构造，FIELD_ENCRYPTION_KEY 分离后 4.x 遗留密文
        # 会被错钥解成空串（padding 碰巧合法）或直接抛异常
        self._legacy_ciphers = [
            AESCipher(master.decode("utf-8") if isinstance(master, bytes) else master)
            for master in (self.key, *self.legacy_masters)
        ]

    def _derive_key(self, salt: bytes, master: bytes | None = None) -> bytes:
        derived = HKDF(
            master=master if master is not None else self.key,
            key_len=self.KEY_LENGTH,
            salt=salt,
            hashmod=SHA256,
            context=self.HKDF_INFO,
        )
        assert isinstance(derived, bytes)  # num_keys 缺省为 1，返回单段密钥
        return derived

    def encrypt(self, raw: bytes | str) -> bytes:
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        salt = Random.new().read(self.SALT_LENGTH)
        nonce = Random.new().read(self.NONCE_LENGTH)
        cipher = AES.new(self._derive_key(salt), AES.MODE_GCM, nonce=nonce)
        ciphertext, tag = cipher.encrypt_and_digest(raw)
        payload = base64.b64encode(salt + nonce + ciphertext + tag)
        return self.PREFIX.encode("utf-8") + payload

    def decrypt(self, enc: str | bytes) -> str:
        text = enc.decode("utf-8", "ignore") if isinstance(enc, bytes) else enc
        if not text.startswith(self.PREFIX):
            # 旧格式（v1 CBC）回落：存量密文继续可读；错钥可能「成功」解出空串，
            # 因此空结果继续尝试下一个历史主密钥，全部失败才按旧行为返回空值
            legacy_error: Exception | None = None
            for legacy in self._legacy_ciphers:
                try:
                    plain = legacy.decrypt(enc)
                except Exception as exc:  # noqa: BLE001 错钥/畸形密文：尝试下一个主密钥
                    legacy_error = exc
                    continue
                if plain:
                    return plain
            if legacy_error is not None:
                raise legacy_error
            return ""
        data = base64.b64decode(text[len(self.PREFIX) :])
        salt = data[: self.SALT_LENGTH]
        nonce = data[self.SALT_LENGTH : self.SALT_LENGTH + self.NONCE_LENGTH]
        body = data[self.SALT_LENGTH + self.NONCE_LENGTH :]
        # 主密钥轮换的「读旧」：当前主密钥认证失败时逐个尝试历史主密钥；
        # 全部失败（篡改/错钥）抛最后一个 ValueError，由调用方按解密失败处理
        last_error: ValueError | None = None
        for master in (self.key, *self.legacy_masters):
            cipher = AES.new(self._derive_key(salt, master), AES.MODE_GCM, nonce=nonce)
            try:
                verified = cipher.decrypt_and_verify(body[: -self.TAG_LENGTH], body[-self.TAG_LENGTH :])
                return verified.decode("utf-8") if isinstance(verified, bytes) else str(verified)
            except ValueError as exc:
                last_error = exc
        assert last_error is not None  # 循环至少尝试一次当前主密钥
        raise last_error


@lru_cache(maxsize=8)
def _cached_signer(primary: str, legacy: tuple[str, ...]) -> AESCipherV3:
    return AESCipherV3(primary, legacy_masters=legacy)


def get_signer() -> AESCipherV3:
    """字段级加解密器：写路径统一 v3（HKDF + AES-GCM），读路径兼容旧 v1 密文。

    主密钥分离（3.4）：``FIELD_ENCRYPTION_KEY`` 显式配置后作为字段加密主密钥
    （与 JWT 签名 / Django 会话的 SECRET_KEY 解耦，可独立轮换）；
    轮换时把旧 SECRET_KEY（或旧 FIELD_ENCRYPTION_KEY）保留在
    ``FIELD_ENCRYPTION_LEGACY_KEYS`` 中即可读出存量密文（写新读旧，逐项试钥）。
    未配置时维持旧行为（主密钥 = SECRET_KEY）。改动密钥需重启进程。

    结果按密钥材料缓存：字段读写是高频热路径，不能每行重建 HKDF/CBC 派生器。
    """
    encryption_key = kernel_setting("FIELD_ENCRYPTION_KEY")
    secret_key = kernel_required_setting("SECRET_KEY")
    primary = str(encryption_key or secret_key)
    legacy: tuple[str, ...] = ()
    if encryption_key:
        legacy = tuple(
            str(key)
            for key in (secret_key, *kernel_setting("FIELD_ENCRYPTION_LEGACY_KEYS"))
            if key and str(key) != primary
        )
    return _cached_signer(primary, legacy)


signer: AESCipherV3 = get_signer()


def get_choices_dict(choices: Iterable[Any], disabled_choices: list[Any] | None = None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    choices_org_list = list(choices)
    for choice in choices_org_list:
        c0 = choice[0]
        if isinstance(c0, ModelChoiceIteratorValue):
            c0 = str(c0)
        val = {"value": c0, "label": choice[1]}
        if disabled_choices and isinstance(disabled_choices, list) and choice[0] in disabled_choices:
            val["disabled"] = True
        result.append(val)
    return result


def get_choices_name_from_key(choices: Iterable[Any], key: Any) -> Any:
    choices_org_list = list(choices)
    for choice in choices_org_list:
        if choice[0] == key:
            return choice[1]
    return ""


def redis_key_func(key: str, key_prefix: str, version: int) -> str:
    """
    Default function to generate keys.

    Construct the key used by all other methods. By default, prepend
    the `key_prefix`. KEY_FUNCTION can be used to specify an alternate
    function with custom key making behavior.
    """
    return key


def redis_reverse_key_func(key: str) -> str:
    return key


def menu_list_to_tree(data: list[dict[str, Any]], root_field: str = "parent") -> list[dict[str, Any]]:
    """
    将权限菜单转换为树状结构
    """
    mapping: dict[str, dict[str, Any]] = dict(zip([str(i["pk"]) for i in data], data, strict=True))

    # 树容器
    container: list[dict[str, Any]] = []

    for d in data:
        # 如果找不到父级项，则是根节点
        parent_key = d.get(root_field)
        if isinstance(parent_key, dict) and "pk" in parent_key:
            parent_key = parent_key.get("pk")
        parent: dict[str, Any] | None = mapping.get(str(parent_key))
        if parent is None:
            container.append(d)
        else:
            children: list[dict[str, Any]] = parent.get("children") or []
            children.append(d)
            parent.update({"children": children, "count": len(children)})
    return container


def format_menu_meta(meta: dict[str, Any]) -> dict[str, Any]:
    new_meta: dict[str, Any] = {}
    for key in ["icon", "title", "rank", "showLink"]:
        new_meta[key] = meta.get(key)
    return new_meta


def format_menu_data(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    new_result: list[dict[str, Any]] = []
    for d in data:
        if d.get("count", -1) < 1:
            route = {
                "path": f"/default{d.get('path')}",
                "title": d.get("title"),
                "meta": format_menu_meta(d.get("meta", {})),
                "children": [d],
            }
        else:
            route = d
        new_result.append(route)
    return new_result


def remove_file(name: str) -> None:
    try:
        if os.path.isdir(name):
            os.rmdir(name)
        else:
            os.remove(name)
        logger.info(f"remove {name} success")
    except OSError as e:
        # FileNotFoundError is raised if the file or directory was removed
        # concurrently.
        logger.warning(f"remove {name} failed {e}")


class AESCipherV2:
    """
    前端凭证加密解密，三格式自适应：

    - 旧格式：OpenSSL ``Salted__`` 兼容格式（EVP_BytesToKey(MD5) + AES-256-CBC），
      无前缀，由前端 crypto-es（原 crypto-js）产出；
    - v2 格式：以 ``v2:`` 前缀标记，payload 为 base64(salt[16] | iv[12] | ct | tag[16])，
      PBKDF2-HMAC-SHA256（100k 迭代）派生 AES-256-GCM 密钥，与浏览器 WebCrypto
      subtle 对齐；
    - v4 格式：以 ``v4:`` 前缀标记，payload 与 v2 同构（算法完全一致），差异只在
      密钥材料——v2/v1 以可预测的 username 为密钥，v4 以**服务端下发的一次性
      随机挑战**为密钥（改密链路先经 password-challenge 端点领取，见
      ``identity/serializers/userinfo.py``）。解密端按前缀选算法，密钥由调用方
      构造 cipher 时传入；v4 密文认证失败按解密失败处理，不回退低版本密钥
      （防降级：挑战密文不得被 username 密钥解）。

    加密端（前端）优先 v4/v2、无 WebCrypto 环境回退旧格式；解密端按前缀自适应，
    认证失败/格式非法统一返回空串（与旧格式非法输入行为一致）。

    旧格式前端操作（已由 crypto-es 替换，协议不变）：
    import CryptoJS from "crypto-js";

    export function AesEncrypted(key: string, msg: string): string {
      return CryptoJS.AES.encrypt(msg, key).toString();
    }

    export function AesDecrypted(key: string, encryptedMessage: string): string {
      return CryptoJS.AES.decrypt(encryptedMessage, key).toString(
        CryptoJS.enc.Utf8
      );
    }
    """

    V2_PREFIX = "v2:"
    V4_PREFIX = "v4:"
    V2_SALT_LENGTH = 16
    V2_IV_LENGTH = 12
    V2_TAG_LENGTH = 16
    V2_PBKDF2_ITERATIONS = 100_000
    V2_KEY_LENGTH = 32

    def __init__(self, key: str | bytes) -> None:
        self.key = key.encode("utf-8") if isinstance(key, str) else key

    def _make_key(self, salt: bytes, output: int = 48) -> bytes:
        key = hashlib.md5(self.key + salt).digest()
        final_key = key
        while len(final_key) < output:
            key = hashlib.md5(key + self.key + salt).digest()
            final_key += key
        return final_key[:output]

    def encrypt(self, raw: bytes) -> bytes:
        salt = Random.new().read(8)
        key_iv = self._make_key(salt, 32 + 16)
        key = key_iv[:32]
        iv = key_iv[32:]
        cipher = AES.new(key, AES.MODE_CBC, iv)
        return base64.b64encode(b"Salted__" + salt + cipher.encrypt(self._pack_data(raw)))

    def decrypt(self, enc: str | bytes) -> str:
        text = enc.decode("utf-8", "ignore") if isinstance(enc, bytes) else enc
        if text.startswith(self.V2_PREFIX):
            return self._decrypt_v2(text[len(self.V2_PREFIX) :])
        if text.startswith(self.V4_PREFIX):
            # v4 与 v2 payload 同构：算法复用，密钥差异由调用方构造 cipher 决定
            return self._decrypt_v2(text[len(self.V4_PREFIX) :])
        if not self._v1_decrypt_enabled():
            # 灰度开关关闭后拒绝旧格式，与非法输入同语义返回空串
            return ""
        data = base64.b64decode(enc)
        if data[:8] != b"Salted__":
            return ""
        # v1 退役观测点（发布窗口 checklist 前置条件的核验依据）：仅对「合法旧格式密文」
        # 留痕，运维按该标记确认观察窗口内命中清零后再关闭 SECURITY_AES_V1_DECRYPT_ENABLED；
        # 非 Salted__ 的任意输入不会触发本日志，避免日志放大。
        # 带 caller 是定位前提：只报「命中了」无法区分是未刷新的浏览器缓存、遗留调用点
        # 还是探测流量，而清零路径的第一步正是「定位读取源」。
        logger.warning(
            "aes_v1_decrypt_used: 旧格式（Salted__）密文命中，v1 退役观察期标记 caller=%s",
            self._caller(),
        )
        salt = data[8:16]
        key_iv = self._make_key(salt, 32 + 16)
        key = key_iv[:32]
        iv = key_iv[32:]
        cipher = AES.new(key, AES.MODE_CBC, iv)
        return self._unpack_data(cipher.decrypt(data[AES.block_size :]))

    def _decrypt_v2(self, payload_b64: str) -> str:
        try:
            data = base64.b64decode(payload_b64)
            salt = data[: self.V2_SALT_LENGTH]
            iv = data[self.V2_SALT_LENGTH : self.V2_SALT_LENGTH + self.V2_IV_LENGTH]
            body = data[self.V2_SALT_LENGTH + self.V2_IV_LENGTH :]
            if len(body) <= self.V2_TAG_LENGTH:
                return ""
            key = hashlib.pbkdf2_hmac("sha256", self.key, salt, self.V2_PBKDF2_ITERATIONS, dklen=self.V2_KEY_LENGTH)
            cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
            plain = cipher.decrypt_and_verify(body[: -self.V2_TAG_LENGTH], body[-self.V2_TAG_LENGTH :])
            return plain.decode("utf-8")
        except (ValueError, TypeError):
            # GCM 认证失败 / 格式非法：返回空串，交由业务层按解密失败处理
            return ""

    @staticmethod
    def _caller(depth: int = 2) -> str:
        """命中点调用来源（`文件名:行号 函数名`），供 v1 退役观测定位读取源。

        depth=2 对应「调用 decrypt 的那一行」（0=_caller / 1=decrypt / 2=调用方）。
        仅在旧格式命中时取栈，不在主路径上，成本可忽略。
        """
        try:
            frame = sys._getframe(depth)
            code = frame.f_code
            return f"{code.co_filename.rsplit('/', 1)[-1]}:{frame.f_lineno} {code.co_name}"
        except (AttributeError, ValueError):  # 栈深度不足或实现无 _getframe：观测信息降级，不影响解密
            return "unknown"

    @staticmethod
    def _v1_decrypt_enabled() -> bool:
        """旧格式（Salted__）解密灰度开关（SECURITY_AES_V1_DECRYPT_ENABLED）。

        默认开启保持存量前端兼容；配置缺失（Settings 尚未加载的极端场景）按开启处理，
        宁可多兼容不误杀。确认全量用户升级至 v2 优先前端后由运维关闭。
        """
        try:
            return bool(kernel_setting("SECURITY_AES_V1_DECRYPT_ENABLED"))
        except Exception:  # noqa: BLE001 读不到配置时保持默认开启（兼容存量前端密文）
            # 读不到配置时保持默认开启（兼容存量前端密文；显式关闭要求配置可达）
            return True

    @staticmethod
    def _pack_data(s: bytes) -> bytes:
        return s + ((AES.block_size - len(s) % AES.block_size) * chr(AES.block_size - len(s) % AES.block_size)).encode(
            "utf-8"
        )

    @staticmethod
    def _unpack_data(s: bytes) -> str:
        pad = s[len(s) - 1]
        return s[:-pad].decode("utf-8")
