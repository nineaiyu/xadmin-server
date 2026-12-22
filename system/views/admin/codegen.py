#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""代码生成器 GUI 端点：模型清单 / 字段计划 / 产物预览 / zip 下载。

适配层与安全口径见 :mod:`devtools.services.codegen.gui`（复用 generate_crud 引擎，
不落盘不写库；权限走菜单种子权限点，默认仅超管可用，授予角色即开放）。
"""

from typing import Any
from urllib.parse import quote

from django.http import HttpResponse
from django.utils.translation import gettext as _
from drf_spectacular.plumbing import build_array_type, build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import viewsets
from rest_framework.decorators import action

from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from devtools.contracts import gui as codegen_gui

logger = get_logger(__name__)

# 生成表单载荷的 schema 声明：与 codegen_gui._base_options / _prepare 实际读取的键
# 一致（GUI 表单面）；preview 单模型必填 model，download 额外支持 models 批量清单。
# build_basic_type 的 stub 返回 dict | None：与 file.py 的 `or {}` 同口径
_PAYLOAD_PROPERTIES = {
    "model": build_basic_type(OpenApiTypes.STR),
    "component": build_basic_type(OpenApiTypes.STR),
    "url_prefix": build_basic_type(OpenApiTypes.STR),
    "frontend_dir": build_basic_type(OpenApiTypes.STR),
    "menu_parent": build_basic_type(OpenApiTypes.STR),
    "menu_title": build_basic_type(OpenApiTypes.STR),
    "menu_icon": build_basic_type(OpenApiTypes.STR),
    "ordering": build_basic_type(OpenApiTypes.STR),
    # 字段级覆盖：name / include / label / required / read_only / in_table /
    # in_search / input_type（仅关联字段）/ dict_code（仅非关联字段），顺序即字段序
    "fields": build_array_type(build_object_type() or {}),
    "with_import_export": build_basic_type(OpenApiTypes.BOOL),
    "with_tags": build_basic_type(OpenApiTypes.BOOL),
    "with_tests": build_basic_type(OpenApiTypes.BOOL),
    "skip_frontend": build_basic_type(OpenApiTypes.BOOL),
    "skip_ai": build_basic_type(OpenApiTypes.BOOL),
    "with_module": build_basic_type(OpenApiTypes.BOOL),
    "module_id": build_basic_type(OpenApiTypes.STR),
    "module_level": build_basic_type(OpenApiTypes.STR),
    "skip_menu_seed": build_basic_type(OpenApiTypes.BOOL),
}


class SystemCodeGenViewSet(viewsets.ViewSet):
    """代码生成器

    GUI 化的 ``generate_crud``：只读引擎适配；产物预览与下载。
    """

    @extend_schema(
        description="可生成 CRUD 的模型清单（仓库内一级 app 的普通模型）",
        responses=get_default_response_schema(
            {
                "data": build_array_type(
                    build_object_type(
                        properties={
                            "label": build_basic_type(OpenApiTypes.STR),
                            "app_label": build_basic_type(OpenApiTypes.STR),
                            "verbose_name": build_basic_type(OpenApiTypes.STR),
                            "table": build_basic_type(OpenApiTypes.STR),
                            "field_count": build_basic_type(OpenApiTypes.NUMBER),
                        }
                    )
                )
            }
        ),
    )
    @action(methods=["get"], detail=False, url_path="models")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def models(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """可生成模型清单"""
        return ApiResponse(data=codegen_gui.list_generatable_models())

    @extend_schema(
        description="选中模型的字段计划与命名默认值（GUI 表单初始值，含可绑定字典类型）",
        responses=get_default_response_schema(
            {
                "data": build_object_type(
                    properties={
                        "label": build_basic_type(OpenApiTypes.STR),
                        "verbose_name": build_basic_type(OpenApiTypes.STR),
                        "defaults": build_object_type(
                            properties={
                                "component": build_basic_type(OpenApiTypes.STR),
                                "url_prefix": build_basic_type(OpenApiTypes.STR),
                                "frontend_dir": build_basic_type(OpenApiTypes.STR),
                            }
                        ),
                        "fields": build_array_type(
                            build_object_type(
                                properties={
                                    "name": build_basic_type(OpenApiTypes.STR),
                                    "verbose_name": build_basic_type(OpenApiTypes.STR),
                                    "type": build_basic_type(OpenApiTypes.STR),
                                    "in_table": build_basic_type(OpenApiTypes.BOOL),
                                    "in_search": build_basic_type(OpenApiTypes.BOOL),
                                    "can_search": build_basic_type(OpenApiTypes.BOOL),
                                    "required": build_basic_type(OpenApiTypes.BOOL),
                                    "is_relation": build_basic_type(OpenApiTypes.BOOL),
                                    "has_choices": build_basic_type(OpenApiTypes.BOOL),
                                    "default_input_type": build_basic_type(OpenApiTypes.STR),
                                    "can_filter_custom": build_basic_type(OpenApiTypes.BOOL),
                                }
                            )
                        ),
                        "dict_types": build_array_type(
                            build_object_type(
                                properties={
                                    "code": build_basic_type(OpenApiTypes.STR),
                                    "label": build_basic_type(OpenApiTypes.STR),
                                }
                            )
                        ),
                        # 插件模式标记：模型属于插件包时 id/frontend 非空，产物按插件包与 src/extensions 路径生成
                        "plugin": build_object_type(
                            properties={
                                "id": build_basic_type(OpenApiTypes.STR),
                                "name": build_basic_type(OpenApiTypes.STR),
                                "frontend": build_basic_type(OpenApiTypes.STR),
                            }
                        ),
                    }
                )
            }
        ),
    )
    @action(methods=["get"], detail=False, url_path="model-fields")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def model_fields(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """模型字段方案

        读取所选模型的字段清单与命名默认值；AI 预设与字段表共用同一份契约。
        """
        label = request.query_params.get("label") or ""
        try:
            return ApiResponse(data=codegen_gui.model_plan(label))
        except codegen_gui.CodegenError as exc:
            return ApiResponse(code=1001, detail=str(exc))

    @extend_schema(
        description="生成产物预览（不落盘）：按表单配置渲染全部文件内容（含 NEXT_STEPS.md）",
        request=build_object_type(properties=_PAYLOAD_PROPERTIES, required=["model"]),
        responses=get_default_response_schema(
            {
                "data": build_array_type(
                    build_object_type(
                        properties={
                            "label": build_basic_type(OpenApiTypes.STR),
                            "path": build_basic_type(OpenApiTypes.STR),
                            "content": build_basic_type(OpenApiTypes.STR),
                            "mode": build_basic_type(OpenApiTypes.STR),
                            "kind": build_basic_type(OpenApiTypes.STR),
                            "key": build_basic_type(OpenApiTypes.STR),
                            "notice": build_basic_type(OpenApiTypes.STR),
                        }
                    )
                )
            }
        ),
    )
    @action(methods=["post"], detail=False, url_path="preview")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def preview(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """生成产物预览

        返回将要落盘的文件清单与内容预览，不写磁盘。
        """
        try:
            return ApiResponse(data=codegen_gui.build_artifacts(request.data or {}))
        except codegen_gui.CodegenError as exc:
            return ApiResponse(code=1001, detail=str(exc))

    @extend_schema(
        description="AI 字段草案：自然语言 → 字段覆盖草案（服务端按字段表格同套约束过滤，人审采纳后进既有预览/下载管线）",
        request=build_object_type(
            properties={
                "model": build_basic_type(OpenApiTypes.STR),
                "description": build_basic_type(OpenApiTypes.STR),
            },
            required=["model", "description"],
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=False, url_path="ai-draft")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def ai_draft(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """AI 字段草案

        自然语言描述 → CodegenFieldOverride[] 草案 + 告警 + 摘要；AI 产物过
        人审（前端逐项采纳），不直写代码
        """
        from common.contracts import AiSdkError
        from devtools.contracts import ai_draft as codegen_ai_draft

        label = str((request.data or {}).get("model") or "")
        description = str((request.data or {}).get("description") or "").strip()
        if not description:
            return ApiResponse(code=1001, detail=str(_("Description is required")))
        try:
            return ApiResponse(data=codegen_ai_draft.generate_ai_draft(request.user, label, description))
        except codegen_gui.CodegenError as exc:
            return ApiResponse(code=1001, detail=str(exc))
        except AiSdkError as exc:
            return ApiResponse(code=1002, detail=str(exc))
        except Exception:  # noqa: BLE001 LLM 链路兜底：细节留日志，对外统一文案
            logger.warning("codegen ai draft unexpected error", exc_info=True)
            return ApiResponse(code=1002, detail=str(_("AI draft failed, please retry")))

    @extend_schema(
        description="生成产物打包下载（zip，路径 = 仓库相对路径；models 传多模型清单走批量打包）",
        request=build_object_type(
            properties={
                **_PAYLOAD_PROPERTIES,
                # 批量打包：共享表单选项 + 逐模型引擎默认字段计划（单模型时忽略）
                "models": build_array_type(build_basic_type(OpenApiTypes.STR) or {}),
            },
            required=[],
        ),
        responses={200: inline_serializer(name="zipFile", fields={})},
    )
    @action(methods=["post"], detail=False, url_path="download")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def download(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """下载生成产物

        打包为 zip 一次性返回，不落服务器磁盘。
        """
        try:
            payload = codegen_gui.build_zip(request.data or {})
        except codegen_gui.CodegenError as exc:
            return ApiResponse(code=1001, detail=str(exc))
        model_label = str((request.data or {}).get("model") or "codegen").replace(".", "-")
        response = HttpResponse(payload, content_type="application/zip")
        filename = f"generated-{model_label}.zip"
        response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
        return response
