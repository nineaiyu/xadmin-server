#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : sms
# author : ly_13
# date : 8/6/2024
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from drf_spectacular.plumbing import build_array_type, build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.request import Request

from common.base.crypto import get_choices_dict
from common.contracts import SMS_BACKENDS as BACKENDS
from common.contracts import load_sms_provider
from common.core.package.availability import is_package_enabled
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from settings.models import Setting
from settings.serializers.sms import AlibabaSMSSettingSerializer, BaseSMSSettingSerializer, SMSSettingSerializer
from settings.services import build_setting_effective
from settings.views.settings import BaseSettingViewSet

logger = get_logger(__name__)

#: 测试短信验证码的固定数字（长度仍取 VERIFY_CODE_LENGTH，保持与真实校验码同格式）
TEST_CODE_DIGIT = "6"


def _sms_component_unavailable() -> Any:
    """短信组件（integrations 包）被摘除时的统一业务错误回执。"""
    return ApiResponse(code=1001, detail=_("SMS service component is not installed"))


class SmsSettingViewSet(BaseSettingViewSet):
    """短信配置"""

    serializer_class = SMSSettingSerializer
    category = "sms"

    def get_readonly_values(self, values: dict[str, Any]) -> dict[str, Any]:
        """附加「实际生效状态」诊断(服务开关 + 凭据完整性软提示)。"""
        return {"effective": build_setting_effective("sms")}

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """短信组件被摘除时拒绝写入。

        返回可读业务错误，避免枚举校验炸成异常。
        """
        if not is_package_enabled("integrations"):
            return _sms_component_unavailable()
        return super().update(request, *args, **kwargs)

    @extend_schema(
        parameters=None,
        responses=get_default_response_schema(
            {
                "data": build_array_type(
                    build_object_type(
                        properties={
                            "value": build_basic_type(OpenApiTypes.STR),
                            "label": build_basic_type(OpenApiTypes.STR),
                        }
                    )
                )
            }
        ),
    )
    @action(methods=["get"], detail=False)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def backends(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """获取可配置短信后端"""
        if not is_package_enabled("integrations"):
            return _sms_component_unavailable()
        return ApiResponse(data=get_choices_dict(BACKENDS.choices))


class SmsConfigViewSet(BaseSettingViewSet):
    """短信服务"""

    # 无 ?category= 的直连调用默认按 Alibaba 口径（此前回落 basic → provider not support）
    category = "alibaba"
    # 字段面按供应商显式收敛：有专属配置项的供应商在 mapper 里给专属序列化器，
    # 未收录的已注册供应商回落短信公共字段面（仅测试手机号），不再错配
    # 基础设置序列化器导致取字段面/校验对不上
    serializer_class = BaseSMSSettingSerializer
    serializer_class_mapper = {
        "alibaba": AlibabaSMSSettingSerializer,
    }
    # 已注册供应商（含未收录专属字段面、回落公共字段面的渠道）均可作为 category
    category_whitelist = frozenset(value for value, _label in BACKENDS.choices)

    def get_serializer_class(self) -> Any:
        if not is_package_enabled("integrations"):
            # 组件未安装：字段面回落公共测试字段面（元数据端点不因空枚举抛 400），
            # 实际读写/连通性测试由下方显式守卫返回业务错误
            return BaseSMSSettingSerializer
        requested = self.request.query_params.get("category")
        if requested and requested not in {value for value, _label in BACKENDS.choices}:
            raise ValidationError(_("Unknown SMS provider: {}").format(requested))
        return super().get_serializer_class()

    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """服务商配置读取（组件被摘除时降级）。

        无可用服务商可配置时返回业务错误。
        """
        if not is_package_enabled("integrations"):
            return _sms_component_unavailable()
        return super().retrieve(request, *args, **kwargs)

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """服务商配置保存：组件被摘除时拒绝写入。"""
        if not is_package_enabled("integrations"):
            return _sms_component_unavailable()
        return super().update(request, *args, **kwargs)

    @property
    def test_code(self) -> str:
        length: int = settings.VERIFY_CODE_LENGTH
        return TEST_CODE_DIGIT * length

    @staticmethod
    def get_or_from_setting(key: str, value: Any = "") -> Any:
        if not value:
            secret = Setting.objects.filter(name=key).first()
            if secret:
                value = secret.cleaned_value

        return value or ""

    def get_alibaba_params(self, data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        init_params = {
            "access_key_id": data["ALIBABA_ACCESS_KEY_ID"],
            "access_key_secret": self.get_or_from_setting(
                "ALIBABA_ACCESS_KEY_SECRET", data.get("ALIBABA_ACCESS_KEY_SECRET")
            ),
        }
        send_sms_params = {
            "sign_name": data["ALIBABA_VERIFY_SIGN_NAME"],
            "template_code": data["ALIBABA_VERIFY_TEMPLATE_CODE"],
            "template_param": {"code": self.test_code},
        }
        return init_params, send_sms_params

    def get_params_by_backend(self, backend: str, data: dict[str, Any]) -> Any:
        """
        返回两部分参数
            1、实例化参数
            2、发送测试短信参数
        """
        get_params_func = getattr(self, f"get_{backend}_params", None)
        if get_params_func is None:
            # 已注册但尚未接入测试发送的供应商：给出受控报错，不让 AttributeError 变成 500
            raise APIException(
                code="sms_provider_not_support", detail=_("SMS provider not support: {}").format(backend)
            )
        return get_params_func(data)

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """测试{cls}"""
        if not is_package_enabled("integrations"):
            return _sms_component_unavailable()
        serializer = self.get_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)

        test_phone = serializer.validated_data.get("SMS_TEST_PHONE")
        if not test_phone:
            return ApiResponse(code=1001, detail=_("test_phone is required"))

        try:
            init_params, send_sms_params = self.get_params_by_backend(self.category, serializer.validated_data)
            provider = load_sms_provider(self.category)
            client = provider.client(**init_params)
            client.send_sms(phone_numbers=[test_phone], **send_sms_params)
        except APIException as e:
            # 供应商侧拒绝（模板/签名/配额）：回显可读原因，业务码 1001（参数校验失败）
            try:
                error = e.detail["errmsg"]
            except (KeyError, IndexError, TypeError):
                error = e.detail
            return ApiResponse(code=1001, detail=error)
        except Exception:  # noqa: BLE001 测试入口兜底：原始异常只进服务端日志，对外统一文案
            logger.warning("SMS test send unexpected error", exc_info=True)
            return ApiResponse(code=1002, detail=_("SMS test failed, please check the SMS configuration"))
        # 成功必须走默认业务码（1000）：前端按 code 判定成败，HTTP 200 会被当成业务失败
        # 提示「测试失败」，管理员会重复点击造成重复发送/计费。
        return ApiResponse(detail=_("Test success"))
