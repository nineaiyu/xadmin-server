#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""分片会话的合并落盘与分片清理 / 状态迁移（自 upload_chunk 拆出，仅因行数门禁）。

协议全貌（init / part / complete / abort 与两段式事务）见 :mod:`file.utils.upload_chunk`；
本模块只承担存储侧的一段实现：分片命名、合并到临时文件并交给上传内核落库、
CAS 状态迁移与分片存储清理。complete / abort / 过期清理共用同一套删除与迁移口径，
不出现第二套规则。
"""

import hashlib
import mimetypes
import os
import tempfile
from typing import Any

from django.core.files.base import File
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger
from file.models import UploadSession, UploadSessionPart
from file.utils.upload_store import INVALID_CODE, UploadError, store_upload_file

logger = get_logger(__name__)

STORAGE_DIR = "upload_sessions"

# complete 一致性校验失败业务码：分片拼合结果与声明不符（内容损坏/串分片）
CHECKSUM_MISMATCH_CODE = 1007

# MERGING 认领的过期阈值（秒）：超过即视为「合并进程崩溃」的残留——下一次
# complete 可重新认领续跑（分片未删）、abort 可作废回收、清理任务按保留期兜底。
# 取值口径：> 常规 HTTP 请求内的合并时长（受 gunicorn/网关超时约束），< 清理任务的天级兜底。
MERGE_STALE_SECONDS = 10 * 60


class ContentHashMismatch(UploadError):
    """合并结果与 init 声明的内容指纹不一致：会话里的分片属于另一份内容，不可复用。"""


def part_storage_name(session_pk: Any, index: int) -> str:
    """分片在存储侧的统一命名（local / s3 / mirror 后端同形）。"""
    return f"{STORAGE_DIR}/{session_pk}/part-{index:08d}"


def _merge_and_store(user_obj: Any, session: Any, parts: Any, declared_md5: str) -> tuple[str, Any]:
    """合并分片到临时文件并落库；md5 与内容指纹在合并时同步计算（整文件只读一遍）。

    在**会话事务之外**执行（两段式的阶段二）：不持行锁、不占数据库事务；
    ``store_upload_file`` 落临时行（is_tmp），收口失败/崩溃的孤儿由
    ``auto_clean_tmp_file`` 按保留期回收（同 md5 同属主重试会去重命中）。
    """
    digest = hashlib.md5()
    content_digest = hashlib.sha256()
    fd, temp_path = tempfile.mkstemp(prefix="xadmin-merge-")
    os.close(fd)
    try:
        with open(temp_path, "wb") as target:
            for part in parts:
                name = part_storage_name(session.pk, part.index)
                if not default_storage.exists(name):
                    raise UploadError(INVALID_CODE, _("Upload is incomplete"))
                with default_storage.open(name, "rb") as part_file:
                    for chunk in iter(lambda: part_file.read(1024 * 1024), b""):
                        target.write(chunk)
                        digest.update(chunk)
                        content_digest.update(chunk)
        # 内容指纹是断点续传的唯一正确性依据：合并结果必须与 init 声明一致，
        # 否则说明这份会话里的分片属于另一份内容（同名同大小也不能复用）
        if content_digest.hexdigest() != session.content_hash:
            raise ContentHashMismatch(CHECKSUM_MISMATCH_CODE, _("Upload checksum mismatch, please retry"))
        md5sum = digest.hexdigest()
        if declared_md5 and declared_md5 != md5sum:
            raise UploadError(CHECKSUM_MISMATCH_CODE, _("Upload checksum mismatch, please retry"))
        mime_type = session.mime_type or (mimetypes.guess_type(session.filename)[0] or "application/octet-stream")
        with open(temp_path, "rb") as raw:
            # 内核按 UploadedFile 鸭子类型消费（name / size / content_type / chunks()）：
            # File 子类注入 content_type，size 由临时文件实测（与合并结果一致）
            merged = _MergedFile(raw, name=session.filename, content_type=mime_type)
            # md5 与内容指纹都在合并期算出：传入内核避免二次全量读，指纹供秒传命中
            upload, _dedup_hit = store_upload_file(user_obj, merged, md5sum=md5sum, content_hash=session.content_hash)
        return md5sum, upload
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            logger.warning(f"merge temp file cleanup failed: {temp_path}")


class _MergedFile(File):
    """合并产物到上传内核的适配：UploadedFile 鸭子类型（content_type 注入）。"""

    def __init__(self, file: Any, name: str, content_type: str) -> None:
        super().__init__(file, name=name)
        self.content_type = content_type


def _merge_stale_cutoff() -> Any:
    """MERGING 认领的过期时刻（now - MERGE_STALE_SECONDS）。"""
    return timezone.now() - timezone.timedelta(seconds=MERGE_STALE_SECONDS)


def _merge_claim_expired(session: Any) -> bool:
    """会话的 MERGING 认领是否已过期（阶段二/三之间进程崩溃的判定口径）。"""
    updated_time = getattr(session, "updated_time", None)
    return bool(updated_time and updated_time < _merge_stale_cutoff())


def _transition_and_purge(session: Any, to_status: Any, from_status: Any = None) -> bool:
    """CAS 状态迁移并清理分片（行删除在事务内，存储对象删除在事务提交后）。

    迁移条件默认 PENDING（complete 前置校验的作废路径）；合并期作废显式传
    ``from_status=MERGING``。CAS 不命中（他方已迁移）返回 False，不清理分片。
    """
    if from_status is None:
        from_status = UploadSession.Status.PENDING
    names: list[str] = []
    with transaction.atomic():
        updated = UploadSession.objects.filter(pk=session.pk, status=from_status).update(
            status=to_status, updated_time=timezone.now()
        )
        if updated:
            names = [
                part_storage_name(session.pk, index)
                for index in UploadSessionPart.objects.filter(session_id=session.pk)
                .values_list("index", flat=True)
                .order_by("index")
            ]
            UploadSessionPart.objects.filter(session_id=session.pk).delete()
    if updated:
        _delete_storage_objects(names)
    return bool(updated)


def _purge_parts(session: Any) -> None:
    """删除会话的全部分片（存储对象 + 行）；存储清理失败只告警（行已删，不阻塞）。"""
    names = [part_storage_name(session.pk, part.index) for part in session.parts.all()]
    session.parts.all().delete()
    _delete_storage_objects(names)


def _delete_storage_objects(names: Any) -> None:
    """批量删除分片存储对象；单个失败只告警，不影响其余对象与其余流程。"""
    for name in names:
        try:
            default_storage.delete(name)
        except Exception:  # noqa: BLE001 存储清理失败不影响会话状态流转
            logger.warning(f"upload part cleanup failed: {name}")
