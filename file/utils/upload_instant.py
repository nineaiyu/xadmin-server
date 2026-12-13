#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""分片上传的「秒传」判定（自 upload_chunk 拆出，仅因行数门禁）。

秒传 = init 阶段按整文件内容指纹命中同属主已上传过的同内容文件，直接复用其物理
文件新建一条引用记录，客户端无需上传任何分片。协议全貌（init / part / complete /
abort 与两段式合并）见 :mod:`file.utils.upload_chunk`；本模块只承担「是否命中 +
命中后落库」，政策校验复用同一函数（``_validate_plan``），不出现第二套口径。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _

from common.core.throttle import allow_by_identity
from file.utils.upload_chunk import _validate_plan, normalize_content_hash
from file.utils.upload_store import (
    INVALID_CODE,
    UploadError,
    clone_upload_file,
    find_instant_source,
    sanitize_filename,
)


def instant_upload_from_plan(
    user_obj: Any,
    *,
    filename: str,
    filesize: Any,
    total_chunks: Any,
    chunk_size: Any,
    content_hash: Any,
    mime_type: str = "",
) -> Any:
    """秒传：init 阶段按整文件内容指纹命中已上传过的同内容文件，直接建引用记录。

    未命中返回 None（调用方继续常规分片流程）。命中时完全不传分片、不写磁盘：
    新记录复用来源文件的存储路径，归属本次上传人。政策校验与非秒传路径同一函数
    （扩展名 / 大小上限 / 配额 / 分片计划），秒传因此不能成为绕过配额与安全策略的通道。
    """
    filename = sanitize_filename(filename)
    try:
        filesize = int(filesize)
        total_chunks = int(total_chunks)
        chunk_size = int(chunk_size)
    except (TypeError, ValueError):
        raise UploadError(INVALID_CODE, _("Invalid upload plan")) from None
    _validate_plan(filename, filesize, total_chunks, chunk_size, user_obj)
    digest = normalize_content_hash(content_hash)
    # 与 init 同口径的写放大收敛：秒传每次都会新建一条记录，限流防止被刷成记录洪水
    if not allow_by_identity(user_obj.pk, scope="upload_chunk_init", limit=5, window_seconds=1):
        raise UploadError(INVALID_CODE, _("Too many requests, please retry later"))
    source = find_instant_source(user_obj, digest, filesize)
    if source is None:
        return None
    # mime_type 由客户端声明：命中秒传时以来源记录的实际类型为准（避免声明漂移）
    return clone_upload_file(user_obj, source, filename=filename)
