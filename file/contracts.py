#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""文件域对外契约门面（``file.contracts``）。

跨 app 消费文件域能力统一经此导入：上传模型、清理实现体、上传内核（分类 / 配额 /
落库）、预览与审计工具，以及存储搬迁子模块。实现落在 ``file.services`` /
``file.utils``；本模块只做 PEP 562 惰性同源再导出（对象 ``is`` 恒等，不复制实现）。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "CATEGORY_AUDIO",  # noqa: F822
    "CATEGORY_VIDEO",  # noqa: F822
    "KIND_IMAGE",  # noqa: F822
    "SIZE_PREVIEW",  # noqa: F822
    "SIZE_THUMB",  # noqa: F822
    "UploadError",  # noqa: F822
    "UploadFile",  # noqa: F822
    "auto_clean_preview_cache",  # noqa: F822
    "auto_clean_tmp_file",  # noqa: F822
    "auto_clean_upload_file",  # noqa: F822
    "auto_clean_upload_sessions",  # noqa: F822
    "available_upload_categories",  # noqa: F822
    "check_upload_limits",  # noqa: F822
    "clean_expired_file_access_logs",  # noqa: F822
    "convert_office_to_pdf",  # noqa: F822
    "ensure_image_cache",  # noqa: F822
    "guess_upload_category",  # noqa: F822
    "invalidate_upload_stats_cache",  # noqa: F822
    "log_file_access",  # noqa: F822
    "preview_kind",  # noqa: F822
    "resolve_upload_category",  # noqa: F822
    "sanitize_filename",  # noqa: F822
    "storage_migrate",  # noqa: F822
    "store_upload_file",  # noqa: F822
    "touch_preview_cache",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块（属性名与契约名一致）
_LAZY_EXPORTS = {
    "UploadFile": "file.services",
    "auto_clean_preview_cache": "file.services",
    "auto_clean_tmp_file": "file.services",
    "auto_clean_upload_file": "file.services",
    "auto_clean_upload_sessions": "file.services",
    "CATEGORY_AUDIO": "file.utils.upload_category",
    "CATEGORY_VIDEO": "file.utils.upload_category",
    "available_upload_categories": "file.utils.upload_category",
    "guess_upload_category": "file.utils.upload_category",
    "resolve_upload_category": "file.utils.upload_category",
    "KIND_IMAGE": "file.utils.preview",
    "SIZE_PREVIEW": "file.utils.preview",
    "SIZE_THUMB": "file.utils.preview",
    "convert_office_to_pdf": "file.utils.preview",
    "ensure_image_cache": "file.utils.preview",
    "preview_kind": "file.utils.preview",
    "touch_preview_cache": "file.utils.preview",
    "UploadError": "file.utils.upload_store",
    "check_upload_limits": "file.utils.upload_store",
    "invalidate_upload_stats_cache": "file.utils.upload_store",
    "sanitize_filename": "file.utils.upload_store",
    "store_upload_file": "file.utils.upload_store",
    "clean_expired_file_access_logs": "file.utils.file_audit",
    "log_file_access": "file.utils.file_audit",
}

# 子模块型导出的惰性映射：契约名 -> 子模块路径（返回模块对象本身）
_LAZY_MODULES = {
    "storage_migrate": "file.utils.storage_migrate",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    import file.utils.storage_migrate as storage_migrate  # noqa: F401
    from file.services import UploadFile as UploadFile  # noqa: F401
    from file.services import auto_clean_preview_cache as auto_clean_preview_cache  # noqa: F401
    from file.services import auto_clean_tmp_file as auto_clean_tmp_file  # noqa: F401
    from file.services import auto_clean_upload_file as auto_clean_upload_file  # noqa: F401
    from file.services import auto_clean_upload_sessions as auto_clean_upload_sessions  # noqa: F401
    from file.utils.file_audit import clean_expired_file_access_logs as clean_expired_file_access_logs  # noqa: F401
    from file.utils.file_audit import log_file_access as log_file_access  # noqa: F401
    from file.utils.preview import KIND_IMAGE as KIND_IMAGE  # noqa: F401
    from file.utils.preview import SIZE_PREVIEW as SIZE_PREVIEW  # noqa: F401
    from file.utils.preview import SIZE_THUMB as SIZE_THUMB  # noqa: F401
    from file.utils.preview import convert_office_to_pdf as convert_office_to_pdf  # noqa: F401
    from file.utils.preview import ensure_image_cache as ensure_image_cache  # noqa: F401
    from file.utils.preview import preview_kind as preview_kind  # noqa: F401
    from file.utils.preview import touch_preview_cache as touch_preview_cache  # noqa: F401
    from file.utils.upload_category import CATEGORY_AUDIO as CATEGORY_AUDIO  # noqa: F401
    from file.utils.upload_category import CATEGORY_VIDEO as CATEGORY_VIDEO  # noqa: F401
    from file.utils.upload_category import available_upload_categories as available_upload_categories  # noqa: F401
    from file.utils.upload_category import guess_upload_category as guess_upload_category  # noqa: F401
    from file.utils.upload_category import resolve_upload_category as resolve_upload_category  # noqa: F401
    from file.utils.upload_store import UploadError as UploadError  # noqa: F401
    from file.utils.upload_store import check_upload_limits as check_upload_limits  # noqa: F401
    from file.utils.upload_store import invalidate_upload_stats_cache as invalidate_upload_stats_cache  # noqa: F401
    from file.utils.upload_store import sanitize_filename as sanitize_filename  # noqa: F401
    from file.utils.upload_store import store_upload_file as store_upload_file  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_MODULES.get(name)
    if module_path is not None:
        from importlib import import_module

        return import_module(module_path)
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS) | set(_LAZY_MODULES))
