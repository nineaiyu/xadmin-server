#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件归档上传落盘：大小上限、分块写入与失败清理。

仅负责把 DRF 上传对象落到调用方给定的临时目录（固定文件名，不信任客户端
文件名），任何超限 / 空文件都抛 :class:`UploadRejected` 并清理半成品文件；
临时目录的生命周期由调用方以 ``TemporaryDirectory`` 管理。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from django.utils.translation import gettext_lazy as _

#: 上传归档默认大小上限（20 MB，与制品库默认上限同源）
from devtools.services.plugin_artifact_store import DEFAULT_ARTIFACT_MAX_BYTES as DEFAULT_UPLOAD_MAX_BYTES  # noqa: E402

#: 覆写上传上限的环境变量（正整数，单位字节；非法值回退默认值）
UPLOAD_MAX_BYTES_ENV = "XADMIN_PLUGIN_UPLOAD_MAX_BYTES"
#: 落盘固定文件名（不使用客户端提供的文件名，避免路径注入）
ARCHIVE_FILENAME = "archive.xadminpkg"


class UploadRejected(Exception):
    """上传校验失败（携带对外 HTTP 状态与可展示说明）。"""

    def __init__(self, detail: Any, *, status: int) -> None:
        self.detail = str(detail)
        self.status = int(status)
        super().__init__(self.detail)


def upload_max_bytes() -> int:
    """当前生效的上传大小上限（每次调用读取环境变量，便于测试与运维调整）。"""

    raw = os.environ.get(UPLOAD_MAX_BYTES_ENV, "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return DEFAULT_UPLOAD_MAX_BYTES


def _too_large(limit: int) -> UploadRejected:
    return UploadRejected(f"{_('The uploaded archive exceeds the size limit')} ({limit} bytes)", status=413)


def save_uploaded_archive(uploaded: Any, directory: Path) -> Path:
    """把上传对象分块写入 ``<directory>/archive.xadminpkg``（超过上限即拒绝并清理）。"""

    limit = upload_max_bytes()
    size = getattr(uploaded, "size", None)
    if isinstance(size, int) and size <= 0:
        raise UploadRejected(_("The uploaded archive is empty"), status=400)
    if isinstance(size, int) and size > limit:
        raise _too_large(limit)
    target = Path(directory) / ARCHIVE_FILENAME
    total = 0
    try:
        with target.open("wb") as handle:
            for chunk in uploaded.chunks():
                total += len(chunk)
                if total > limit:
                    raise _too_large(limit)
                handle.write(chunk)
        if total == 0:
            raise UploadRejected(_("The uploaded archive is empty"), status=400)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target
