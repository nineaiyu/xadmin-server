#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : block_ip
# author : ly_13
# date : 8/12/2024
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.http import Http404
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext_lazy as _
from drf_spectacular.plumbing import build_array_type, build_basic_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiRequest, extend_schema
from rest_framework.decorators import action
from rest_framework.request import Request

from common.core.modelset import ListDeleteModelSet
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from common.utils.ip.utils import contains_ip
from settings.models import Setting
from settings.serializers.security import SecurityBlockIPSerializer
from settings.utils.ip_block import FilterIps, IpUtils
from settings.utils.security import LoginIpBlockUtil

logger = get_logger(__name__)


class SecurityBlockIpViewSet(ListDeleteModelSet):
    """Ip拦截名单"""

    serializer_class = SecurityBlockIPSerializer
    queryset = Setting.objects.none()
    # 管理端列表上限：拦截键来自公开攻击面，无上限扫描会拖垮管理页与 Redis；
    # 超限只展示前 N 条并告警，清理后可继续查看
    MAX_LIST_IPS = 5000

    @staticmethod
    def _block_info(value: Any) -> Any:
        if not value:
            return "N/A"
        try:
            return parse_datetime(str(value))
        except (TypeError, ValueError):
            return "N/A"

    def filter_queryset(self, obj: Any) -> FilterIps:
        # 一批 get_many 取回所有拦截时间，替代逐 IP 一次 Redis 读
        keys = {ip: LoginIpBlockUtil(ip).block_key for ip in obj}
        cached = cache.get_many(list(keys.values())) if keys else {}
        data = []
        for ip, key in keys.items():
            try:
                # 必须在守卫内求值：方法对象延迟到序列化时才被 DRF 调用（零参可调用属性），
                # 非法键会绕过这里的 except 直接 500 掉整个列表
                pk = IpUtils(ip).ip_to_int()
            except ValueError:
                # 历史键可能是 IPv6/unknown/非法值：跳过而不是让整个列表 500
                logger.warning("skip invalid block ip key: %s", ip)
                continue
            data.append({"ip": ip, "pk": pk, "created_time": self._block_info(cached.get(key))})
        return FilterIps(data)

    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        ip = self.get_object()
        rows = self.filter_queryset([ip])
        if not rows:
            raise Http404
        row = rows[0]
        return ApiResponse(
            data={
                "ip": row["ip"],
                "pk": row["pk"],
                "created_time": row["created_time"],
            }
        )

    def get_queryset(self) -> list[str]:
        ips: list[str] = []
        prefix = LoginIpBlockUtil.BLOCK_KEY_TMPL.replace("{}", "")
        # iter_keys 走 Redis SCAN 游标增量遍历；keys() 的 KEYS 命令是全库扫描，
        # 拦截键量大时会阻塞整个 Redis 实例。两者经同一套 key_func/reverse_key
        # 拼接与还原键前缀，命中范围与返回的逻辑键口径不变。
        for key in cache.iter_keys(f"{prefix}*"):
            ips.append(key.replace(prefix, ""))
            if len(ips) >= self.MAX_LIST_IPS:
                logger.warning("block ip list truncated at %s entries", self.MAX_LIST_IPS)
                break

        white_list = [str(item) for item in settings.SECURITY_LOGIN_IP_WHITE_LIST if str(item).strip()]
        ips = [ip for ip in set(ips) if ip != "*" and not contains_ip(ip, white_list)]
        return ips

    def get_object(self) -> str:
        pk = str(self.kwargs.get("pk") or "")
        try:
            return IpUtils(pk).int_to_ip()
        except (ValueError, OSError) as exc:
            # URL 段允许任意非斜杠字符：非法整数按「不存在」处理，不把 500 暴露给扫描器
            raise Http404 from exc

    def perform_destroy(self, ip: str) -> tuple[int, int]:
        LoginIpBlockUtil(ip).clean_block_if_need()
        return 1, 1

    @extend_schema(
        request=OpenApiRequest(build_array_type(build_basic_type(OpenApiTypes.STR) or {})),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=False, url_path="batch-destroy")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def batch_destroy(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """批量解除拦截

        数据源是 Redis 键列表（非 ORM queryset），逐条走 perform_destroy

        框架批量删除的非逐行分支直接调 ``queryset.delete()``——列表没有该方法，
        且解除拦截的副作用只在 perform_destroy 中；故此处自担批量语义。
        """
        if not isinstance(request.data, (list, tuple)):
            return ApiResponse(code=1004, detail=_("Operation failed. Abnormal data"))
        ips = self.filter_queryset(self.get_queryset()).filter(pk__in=request.data)
        count = 0
        for ip in ips:
            self.perform_destroy(ip)
            count += 1
        return ApiResponse(detail=_("Operation successful. Batch deleted {} data").format(count))
