# -*- coding: utf-8 -*-
"""认证类端点非对象请求体健壮性：JSON 数组 / 标量不得穿透成 500。

登录 / 注册 / 重置 / 发码 / MFA / 刷新等端点匿名可达且不走统一序列化器，
DRF 解析后的 ``request.data`` 可能是 list / str；读取前必须归一为空对象，
让「缺参数」按既有可读错误返回。守护入口见 ``identity.utils.auth.request_payload``。
"""

import pytest
from rest_framework.test import APIClient

ENDPOINTS = [
    "/api/identity/login/basic",
    "/api/identity/login/code",
    "/api/identity/login/mfa/verify",
    "/api/identity/login/mfa/send-code",
    "/api/identity/auth/token",
    "/api/identity/auth/verify",
    "/api/identity/register",
    "/api/identity/auth/reset",
    "/api/identity/auth/invite/accept",
]

NON_OBJECT_BODIES = [[], [{"username": "x"}], "garbage", 123]


@pytest.mark.django_db
@pytest.mark.parametrize("path", ENDPOINTS)
@pytest.mark.parametrize("body", NON_OBJECT_BODIES)
def test_auth_endpoints_do_not_500_on_non_object_body(path, body):
    response = APIClient().post(path, body, format="json")

    assert response.status_code < 500, f"{path} {body!r} -> {response.status_code} {response.content[:200]!r}"


@pytest.mark.django_db
def test_request_payload_normalizes_non_object_data():
    from identity.utils.auth import request_payload

    class Request:
        def __init__(self, data):
            self.data = data

    assert request_payload(Request({"a": 1})) == {"a": 1}
    assert request_payload(Request([])) == {}
    assert request_payload(Request("garbage")) == {}
    assert request_payload(None) == {}
