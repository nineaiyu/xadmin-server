#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""前端 runtime 扩展索引与资产托管端点。

- ``GET /api/xadmin/extensions/index.json``：扫描两种目录布局返回扩展清单索引；
- ``GET/HEAD /api/xadmin/extensions/<id>/<version>/<path>``：仅托管清单已声明文件，
  校验路径安全、版本一致性与扩展根目录边界。

只读公开（公开元数据与静态资产；索引与资产均经服务端签名信任策略过滤，
不可信清单跳过、资产 404）、不访问数据库。
"""

from __future__ import annotations

from django.conf import settings
from django.http import FileResponse, HttpRequest, HttpResponse, HttpResponseNotAllowed, JsonResponse

from devtools.services.extensions_store import (
    EXTENSION_MANIFEST_FILENAME as EXTENSION_MANIFEST_FILENAME,
)
from devtools.services.extensions_store import (
    EXTENSIONS_DIR_NAME as EXTENSIONS_DIR_NAME,
)
from devtools.services.extensions_store import (
    ResolvedExtensionAsset,
    resolve_runtime_extension_asset,
)
from devtools.services.extensions_store import (
    load_runtime_extension_manifests as load_runtime_extension_manifests,
)

__all__ = [
    "EXTENSION_MANIFEST_FILENAME",
    "EXTENSIONS_DIR_NAME",
    "load_runtime_extension_manifests",
    "runtime_extension_asset",
    "runtime_extension_index",
]

EXTENSION_ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"
_ALLOWED_ASSET_METHODS = ("GET", "HEAD")
_ENCODED_TRAVERSAL_MARKERS = ("%2e", "%2f", "%5c", "%00")


def _validated_asset_relative_path(
    request: HttpRequest, extension_id: str, version: str, captured_path: str
) -> str | None:
    """结合请求原始路径与 URL 捕获做额外穿越校验，返回用于解析的相对路径。"""

    raw_path_info = str(getattr(request, "path_info", "") or "")
    lowered = raw_path_info.lower()
    if any(marker in lowered for marker in _ENCODED_TRAVERSAL_MARKERS):
        return None
    if not isinstance(captured_path, str) or "\\" in captured_path or "\x00" in captured_path:
        return None
    if "?" in captured_path or "#" in captured_path:
        return None
    if any(segment in ("", ".", "..") for segment in captured_path.split("/")):
        return None
    if "\\" in raw_path_info or "\x00" in raw_path_info:
        return None
    if any(segment in ("", ".", "..") for segment in raw_path_info.lstrip("/").split("/")):
        return None
    if not raw_path_info.endswith(f"/{extension_id}/{version}/{captured_path}"):
        return None
    return captured_path


def runtime_extension_index(_request: HttpRequest) -> JsonResponse:
    """返回已放置的 runtime 扩展清单索引（无扩展目录时为空列表）。"""

    return JsonResponse({"extensions": load_runtime_extension_manifests()})


def _asset_headers(asset: ResolvedExtensionAsset) -> dict[str, str]:
    return {
        "Content-Type": asset.content_type,
        "Content-Length": str(asset.size),
        "Cache-Control": EXTENSION_ASSET_CACHE_CONTROL,
        "X-Content-Type-Options": "nosniff",
    }


def runtime_extension_asset(request: HttpRequest, extension_id: str, version: str, path: str) -> HttpResponse:
    """托管 runtime 扩展的已声明静态资产（仅 GET/HEAD）。"""

    if request.method not in _ALLOWED_ASSET_METHODS:
        return HttpResponseNotAllowed(list(_ALLOWED_ASSET_METHODS))
    relative_path = _validated_asset_relative_path(request, extension_id, version, path)
    if relative_path is None:
        return HttpResponse(status=404)
    asset = resolve_runtime_extension_asset(settings.BASE_DIR, extension_id, version, relative_path)
    if asset is None:
        return HttpResponse(status=404)
    headers = _asset_headers(asset)
    if request.method == "HEAD":
        response = HttpResponse(b"", status=200)
        for name, value in headers.items():
            response[name] = value
        return response
    try:
        file_handle = asset.absolute_path.open("rb")
    except OSError:
        return HttpResponse(status=404)
    response = FileResponse(file_handle, status=200, content_type=asset.content_type)
    for name, value in headers.items():
        response[name] = value
    return response
