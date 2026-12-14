#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""审计归档校验：sha256 / 行数比对 + 结果短缓存。

公开入口仍是 ``log_archive.verify_archive``；本模块只承载校验实现与缓存，
避免主模块超过行数门禁。缓存键以「归档目录 + 模型 + 月份」定位，结果值带
三件产物的 size/mtime 签名——归档重建或外部改动即失效。
"""

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

from django.core.cache import cache

from common.utils import get_logger

logger = get_logger(__name__)

#: 归档校验结果缓存（键内带目录哈希，避免不同归档目录互相串结果）
ARCHIVE_VERIFY_CACHE_PREFIX = "audit_archive_verify"
ARCHIVE_VERIFY_CACHE_TTL = 24 * 3600


def verify_archive(
    model_key: str,
    month: str,
    gz_path: Path,
    sha_path: Path,
    manifest_path: Path,
    use_cache: bool = True,
) -> dict[str, Any]:
    """校验归档完整性：文件存在、sha256 一致、行数与清单一致。

    ``use_cache`` 默认走 24h 结果缓存；``--verify`` 等权威巡检入口显式传
    ``False`` 强制全量重算。
    """
    cache_key = _verify_cache_key(model_key, month, gz_path)
    signature = _archive_signature(gz_path, sha_path, manifest_path)
    if use_cache:
        cached = _cache_get(cache_key)
        if (
            isinstance(cached, dict)
            and cached.get("signature") == signature
            and isinstance(cached.get("verdict"), dict)
        ):
            return dict(cached["verdict"])
    verdict = _verify_archive_uncached(gz_path, sha_path, manifest_path, model_key, month)
    if use_cache:
        _cache_set(cache_key, {"signature": signature, "verdict": verdict})
    return verdict


def invalidate_verify_cache(model_key: str, month: str, gz_path: Path) -> None:
    """归档重建/替换后删除旧校验结果，避免同秒覆盖时命中陈旧结论。"""
    try:
        cache.delete(_verify_cache_key(model_key, month, gz_path))
    except Exception:  # noqa: BLE001 缓存不可用无需处理
        pass


def _verify_cache_key(model_key: str, month: str, gz_path: Path) -> str:
    directory = hashlib.sha1(str(gz_path.parent).encode("utf-8")).hexdigest()[:12]
    return f"{ARCHIVE_VERIFY_CACHE_PREFIX}_{model_key}_{month}_{directory}"


def _archive_signature(gz_path: Path, sha_path: Path, manifest_path: Path) -> str:
    """三件产物的 size/mtime 签名；缺失也纳入签名（文件补上后自然失效）。"""
    parts = []
    for path in (gz_path, sha_path, manifest_path):
        try:
            stat = path.stat()
        except OSError:
            parts.append(f"{path.name}:missing")
        else:
            parts.append(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}")
    return "|".join(parts)


def _cache_get(key: str) -> Any:
    try:
        return cache.get(key)
    except Exception:  # noqa: BLE001 缓存不可用 = 直接全量校验
        return None


def _cache_set(key: str, value: Any) -> None:
    try:
        cache.set(key, value, ARCHIVE_VERIFY_CACHE_TTL)
    except Exception:  # noqa: BLE001 缓存写入失败不影响校验结果
        logger.debug("cache archive verify result failed", exc_info=True)


def _verify_archive_uncached(
    gz_path: Path, sha_path: Path, manifest_path: Path, model_key: str, month: str
) -> dict[str, Any]:
    if not gz_path.exists() or not manifest_path.exists():
        return {"model": model_key, "month": month, "ok": False, "reason": "归档文件或清单缺失"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        sidecar = sha_path.read_text(encoding="utf-8").split()[0] if sha_path.exists() else ""
        digest = hashlib.sha256()
        rows = 0
        with gzip.open(gz_path, "rb") as gz:
            for raw_line in gz:
                digest.update(raw_line)
                rows += 1
        checksum = digest.hexdigest()
    except (OSError, json.JSONDecodeError, IndexError, EOFError):
        # 单份归档损坏只判本次校验失败，不中断整批清理（否则一个坏文件停摆全部保留期）
        logger.warning("归档校验失败：%s/%s", model_key, month, exc_info=True)
        return {"model": model_key, "month": month, "ok": False, "reason": "归档文件损坏"}
    ok = checksum == manifest.get("sha256") == sidecar and rows == manifest.get("rows")
    return {
        "model": model_key,
        "month": month,
        "ok": ok,
        "rows": rows,
        "expected_rows": manifest.get("rows"),
        "sha256": checksum,
        "expected_sha256": manifest.get("sha256"),
    }
