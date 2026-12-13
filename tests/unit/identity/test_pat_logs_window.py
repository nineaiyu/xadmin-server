# -*- coding: utf-8 -*-
"""个人访问令牌调用日志的时间窗入参：非法格式必须 400，不能被当成 500。

历史行为：``?start=`` / ``?end=`` 的原始字符串直接进 ``filter(created_time__gte=...)``，
取值期抛 ``DjangoValidationError``（不是 DRF 异常）→ 统一异常处理器兜成 500。
"""

import pytest

from identity.models import PersonalAccessToken

pytestmark = pytest.mark.django_db

LOGS_URL = "/api/identity/personal-access-tokens/{pk}/logs"


@pytest.fixture
def pat(superuser):
    return PersonalAccessToken.objects.create(
        name="cli", token_hash="a" * 64, token_prefix="pat_abcdef", creator=superuser
    )


def _client(api_client, user):
    api_client.force_authenticate(user=user)
    return api_client


def test_invalid_window_bound_is_rejected(api_client, superuser, pat):
    client = _client(api_client, superuser)
    url = LOGS_URL.format(pk=pat.pk)
    for param in ("start", "end"):
        response = client.get(f"{url}?{param}=not-a-datetime")
        assert response.status_code == 400, response.json()


def test_valid_window_bound_is_accepted(api_client, superuser, pat):
    client = _client(api_client, superuser)
    url = LOGS_URL.format(pk=pat.pk)
    response = client.get(f"{url}?start=2026-01-01T00:00:00Z&end=2026-12-31T23:59:59Z")
    assert response.status_code == 200, response.json()
