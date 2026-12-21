#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件托管 HTTP 管理端点（与 ``xadmin runtime`` CLI 能力对齐）。

路由（无尾斜杠，遵循项目 DRF 路由惯例，统一挂在 ``/api/xadmin/plugins`` 下）：

- ``GET  /api/xadmin/plugins`` 列表（``id`` / ``version`` / ``state`` / ``enabled`` /
  ``path`` / ``error`` 等，附 ``order`` 与宿主问题）；
- ``GET  /api/xadmin/plugins/health`` 健康摘要（计数 / 轮询 / 管理器健康）；
- ``GET  /api/xadmin/plugins/routes`` 运行时插件路由表（只读快照）；
- ``GET  /api/xadmin/plugins/<id>`` 单插件状态与扩展贡献；
- ``POST /api/xadmin/plugins/<id>/enable|disable|reload|rollback|remove`` 启停 / 热重载 / 回滚上一版本 / 卸载；
- ``POST /api/xadmin/plugins/install`` 上传 ``.xadminpkg`` 安装（可选 ``enable`` / ``force``）；
- ``POST /api/xadmin/plugins/upgrade`` 上传 ``.xadminpkg`` 升级（保留启用状态）。

鉴权：走项目默认 DRF 权限链（``IsAuthenticated`` + 菜单权限点），权限点由
``system/seeds/menu.json`` 手工维护在 ``SystemPlugin`` 页面下（``api/xadmin/plugins``
不在 ``PERMISSION_SHOW_PREFIX`` 的自动生成面内，口径同聊天室）；
运行时根目录取进程级默认宿主（尊重 ``XADMIN_PLUGIN_RUNTIME_DIR``），
上传落盘到独立临时目录并随请求结束清理。
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from django.utils.translation import gettext_lazy as _
from drf_spectacular.plumbing import build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiRequest, extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.routers import SimpleRouter

from common.core.package import Problem
from common.core.plugin.routes import describe_runtime_routes
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from devtools.services.plugin_audit import record_plugin_audit
from devtools.services.plugin_control_plane import get_installation, list_grants
from devtools.services.plugin_runtime_admin import set_package_grants
from devtools.services.plugin_runtime_host import RuntimePluginHost, get_runtime_host
from devtools.services.plugin_runtime_store import problem_dict
from devtools.services.trust_store import package_signature_policy, trusted_keys
from devtools.views.plugin_runtime_upload import UploadRejected, save_uploaded_archive

__all__ = ["PluginRuntimeViewSet", "router", "urlpatterns"]

#: 上传请求校验失败（缺文件 / 过大 / 空文件）使用的通用问题码
UPLOAD_PROBLEM_CODE = "XADM-PKG-001"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})

_ARCHIVE_FILE_PROPERTY = {"file": build_basic_type(OpenApiTypes.BINARY)}
_INSTALL_REQUEST = OpenApiRequest(
    build_object_type(
        properties={
            **_ARCHIVE_FILE_PROPERTY,
            "enable": build_basic_type(OpenApiTypes.BOOL),
            "force": build_basic_type(OpenApiTypes.BOOL),
        },
        required=["file"],
    )
)
_UPGRADE_REQUEST = OpenApiRequest(build_object_type(properties=_ARCHIVE_FILE_PROPERTY, required=["file"]))


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in _TRUE_VALUES


def _list_payload(host: RuntimePluginHost) -> dict[str, Any]:
    """列表响应载荷（与 CLI ``runtime list --json`` 同口径）。"""

    plugins = host.list_plugins()
    problems = [problem_dict(item) for item in host.problems]
    return {
        "ok": not problems,
        "dir": str(host.root),
        "order": list(host.order),
        "plugins": plugins,
        "problems": problems,
    }


def _failure_codes(payload: dict[str, Any]) -> set[str]:
    return {str(item.get("code") or "") for item in payload.get("problems") or [] if isinstance(item, dict)}


def _failure_status(payload: dict[str, Any]) -> int:
    """问题码 → HTTP 状态：未找到 404、冲突 / 写入失败 409，其余按请求 / 操作失败 400。"""

    codes = _failure_codes(payload)
    if "XADM-PKG-301" in codes:
        return 404
    if "XADM-PKG-409" in codes:
        return 409
    if "XADM-PKG-407" in codes:
        return 409
    return 400


def _failure_detail(payload: dict[str, Any]) -> str:
    error = str(payload.get("error") or "").strip()
    if error:
        return error
    for item in payload.get("problems") or []:
        if isinstance(item, dict) and item.get("message"):
            return str(item["message"])
    return str(_("Operation failed"))


def _operation_response(payload: dict[str, Any]) -> Response:
    """宿主操作结果 → 统一信封：成功 200 / 失败按问题码映射 HTTP 状态。"""

    if payload.get("ok"):
        return ApiResponse(data=payload)
    return ApiResponse(
        code=1001,
        detail=_failure_detail(payload),
        data=payload,
        status=_failure_status(payload),
    )


def _upload_rejection_response(rejected: UploadRejected) -> Response:
    payload = {
        "ok": False,
        "error": rejected.detail,
        "problems": [{"code": UPLOAD_PROBLEM_CODE, "message": rejected.detail}],
    }
    return ApiResponse(code=1001, detail=rejected.detail, data=payload, status=rejected.status)


def _grants_payload(package_id: str, grants: list[dict[str, Any]]) -> dict[str, Any]:
    """授权读写成功载荷（``grants`` 为显式授权记录列表）。"""

    return {"ok": True, "package_id": package_id, "grants": grants, "problems": []}


def _grants_failure(package_id: str, problem: Problem) -> dict[str, Any]:
    return {
        "ok": False,
        "package_id": package_id,
        "grants": [],
        "error": problem.message,
        "problems": [problem_dict(problem)],
    }


def _managed_grants_failure(package_id: str) -> dict[str, Any] | None:
    """校验包标识非空且存在托管安装记录（与 CLI ``grants`` 同口径）。"""

    if not package_id:
        return _grants_failure(package_id, Problem(code="XADM-PKG-103", message="package_id 不能为空"))
    if get_installation(package_id) is None:
        problem = Problem(code="XADM-PKG-301", message=f"未找到托管包安装记录：{package_id}", package=package_id)
        return _grants_failure(package_id, problem)
    return None


class PluginRuntimeViewSet(viewsets.ViewSet):
    """运行时插件管理

    进程内运行时插件的只读查询、启停 / 热重载与 ``.xadminpkg`` 离线包安装升级。
    """

    @extend_schema(responses=get_default_response_schema())
    def list(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """运行时插件列表

        只读扫描运行时根目录，返回插件条目、依赖加载顺序与宿主问题。
        """
        return ApiResponse(data=_list_payload(get_runtime_host()))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="health")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def health(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """运行时插件健康

        返回插件计数、轮询状态、管理顺序、宿主问题与管理器健康快照；
        宿主存在插件问题时仍返回 200（由载荷 ``ok`` 反映健康状态）。
        """
        return ApiResponse(data=get_runtime_host().health())

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="routes")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def routes(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """运行时插件路由表

        只读返回进程内 runtime 路由表快照（pattern / methods / package / 鉴权与权限点），
        不加载插件、不改状态。
        """
        return ApiResponse(data={"routes": describe_runtime_routes()})

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get", "put"], detail=True, url_path="grants")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def grants(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """查看插件授权

        返回指定托管包当前的显式权限授权记录；``PUT`` 按请求体 ``permissions`` 全量替换
        该包授权（``reason`` 可选）：校验权限名列表，未知插件返回 404（``XADM-PKG-301``），
        权限校验失败返回 400（``XADM-PKG-103``），变更推进权限代次并写插件审计。
        """
        package_id = str(kwargs.get("pk") or "").strip()
        failure = _managed_grants_failure(package_id)
        if failure is not None:
            return _operation_response(failure)
        if request.method.upper() == "PUT":
            return self._replace_grants(request, package_id)
        return ApiResponse(data=_grants_payload(package_id, list_grants(package_id)))

    @staticmethod
    def _replace_grants(request: Any, package_id: str) -> Response:
        data = request.data if isinstance(request.data, dict) else {}
        permissions = data.get("permissions")
        if isinstance(permissions, str):
            permissions = [permissions]
        if permissions is None:
            permissions = []
        if not isinstance(permissions, list) or any(not isinstance(item, str) for item in permissions):
            invalid = _grants_failure(package_id, Problem(code="XADM-PKG-103", message="permissions 必须是字符串数组"))
            return _operation_response(invalid)
        try:
            grants = set_package_grants(
                package_id,
                permissions,
                actor=getattr(request, "user", None),
                reason=str(data.get("reason") or ""),
            )
        except ValueError as exc:
            rejected = _grants_failure(package_id, Problem(code="XADM-PKG-103", message=f"权限校验失败：{exc}"))
            return _operation_response(rejected)
        except Exception as exc:  # noqa: BLE001 授权写入异常转结构化失败
            failed = _grants_failure(package_id, Problem(code="XADM-PKG-424", message=f"授权记录写入失败：{exc}"))
            return _operation_response(failed)
        return ApiResponse(data=_grants_payload(package_id, grants))

    @extend_schema(responses=get_default_response_schema())
    def retrieve(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """运行时插件详情

        返回单插件清单摘要、启用态、管理器状态、扩展贡献统计与健康快照；
        未知插件返回 404（问题码 ``XADM-PKG-301``）。
        """
        payload = get_runtime_host().status(str(kwargs.get("pk") or ""))
        return _operation_response(payload)

    @extend_schema(request=None, responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="enable")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def enable(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """启用运行时插件

        校验存在与依赖后持久化启用意图并加载；失败回滚状态文件。
        """
        payload = get_runtime_host().enable(str(kwargs.get("pk") or ""), actor=getattr(request, "user", None))
        return _operation_response(payload)

    @extend_schema(request=None, responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="disable")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def disable(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """禁用运行时插件

        持久化移除启用意图并停用 / 卸载；未知插件返回 404（``XADM-PKG-301``）。
        """
        payload = get_runtime_host().disable(str(kwargs.get("pk") or ""), actor=getattr(request, "user", None))
        return _operation_response(payload)

    @extend_schema(request=None, responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="reload")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def reload(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """重载运行时插件

        热重载保留启用状态；未注册时先按磁盘清单同步注册，失败由管理器回滚旧版本。
        """
        payload = get_runtime_host().reload(str(kwargs.get("pk") or ""), actor=getattr(request, "user", None))
        return _operation_response(payload)

    @extend_schema(request=None, responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="rollback")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def rollback(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """回滚运行时插件

        按 ``<root>/.history/<id>/`` 的历史版本恢复上一版本（保留启用状态并触发同步）；
        无可用历史版本或写入失败返回 409（``XADM-PKG-409``），未知插件返回 404
        （``XADM-PKG-301``），同步失败会换回原版本后返回失败。
        """
        payload = get_runtime_host().rollback(str(kwargs.get("pk") or ""), actor=getattr(request, "user", None))
        return _operation_response(payload)

    @extend_schema(request=None, responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="remove")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def remove(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """卸载运行时插件

        需请求体或查询参数 ``confirm`` 与 package id 精确一致（否则 409 / ``XADM-PKG-407``）；
        调用 ``RuntimePluginHost.remove_archive`` 删除目录 / 历史 / 启用意图 / 安装记录 / 制品。
        """
        package_id = str(kwargs.get("pk") or "")
        data = request.data if isinstance(request.data, dict) else {}
        confirm = str(data.get("confirm") or request.query_params.get("confirm") or "")
        if confirm != package_id:
            problem = Problem(code="XADM-PKG-407", message=f"卸载插件需要 confirm={package_id}")
            payload = {
                "ok": False,
                "action": "remove",
                "package_id": package_id,
                "error": problem.message,
                "problems": [problem_dict(problem)],
            }
            return _operation_response(payload)
        payload = get_runtime_host().remove_archive(package_id)
        raw_problems = payload.get("problems")
        problems = list(raw_problems) if isinstance(raw_problems, list) else []
        record_plugin_audit(
            "remove",
            package_id,
            state="removed" if payload.get("ok") else "failed",
            error=str(payload.get("error") or ""),
            detail={"source": "http", "ok": bool(payload.get("ok")), "problems": problems},
            actor=getattr(request, "user", None),
        )
        return _operation_response(payload)

    @extend_schema(request=_INSTALL_REQUEST, responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="install",
        parser_classes=(MultiPartParser,),
    )
    def install(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """安装运行时插件

        ``multipart/form-data`` 上传 ``file``（``.xadminpkg``，默认上限 20 MB）：
        校验归档（``401``/``402``/``403``）→ 安全解包 → 清单兼容校验 → 原子替换
        ``<root>/<package_id>/``；已存在且未传 ``force=true`` 返回 409（``XADM-PKG-409``），
        ``enable=true`` 时安装后启用（失败回滚状态文件）。
        """
        return self._archive_operation(request, upgrade=False)

    @extend_schema(request=_UPGRADE_REQUEST, responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="upgrade",
        parser_classes=(MultiPartParser,),
    )
    def upgrade(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """升级运行时插件

        ``multipart/form-data`` 上传 ``file``（``.xadminpkg``，默认上限 20 MB）：
        覆盖落盘到 ``<root>/<package_id>/`` 并保留原启用状态；版本变化由管理器热更新，
        同版本重装触发热重载。
        """
        return self._archive_operation(request, upgrade=True)

    @staticmethod
    def _archive_operation(request: Any, *, upgrade: bool) -> Response:
        uploaded = request.FILES.get("file")
        if uploaded is None:
            return _upload_rejection_response(UploadRejected(_("No file uploaded"), status=400))
        data = request.data or {}
        try:
            with tempfile.TemporaryDirectory(prefix="xadmin-plugin-upload-") as temp_dir:
                archive_path = save_uploaded_archive(uploaded, Path(temp_dir))
                host = get_runtime_host()
                keys = trusted_keys()
                policy = package_signature_policy()
                actor = getattr(request, "user", None)
                if upgrade:
                    payload = host.upgrade_archive(archive_path, trusted_keys=keys, policy=policy, actor=actor)
                else:
                    payload = host.install_archive(
                        archive_path,
                        enable=_as_bool(data.get("enable")),
                        overwrite=_as_bool(data.get("force")),
                        trusted_keys=keys,
                        policy=policy,
                        actor=actor,
                    )
        except UploadRejected as rejected:
            return _upload_rejection_response(rejected)
        return _operation_response(payload)


router = SimpleRouter(False)
router.register("plugins", PluginRuntimeViewSet, basename="plugin_runtime")
urlpatterns = router.urls
