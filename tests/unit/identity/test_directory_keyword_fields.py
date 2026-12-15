# -*- coding: utf-8 -*-
"""通讯录关键字搜索：被字段权限裁剪的手机号/邮箱不得参与匹配。"""

from types import SimpleNamespace

import pytest

from identity.models import UserInfo
from identity.views.user.directory import DirectoryFilter

pytestmark = pytest.mark.django_db


@pytest.fixture
def member():
    return UserInfo.objects.create_user(
        username="dir_kw_member",
        password="Test@123456",
        nickname="关键字成员",
        email="kw-member@example.com",
        phone="13800001111",
    )


def _request(*, fields=None, superuser=False):
    user = SimpleNamespace(is_authenticated=True, is_superuser=superuser)
    return SimpleNamespace(user=user, fields=fields)


def _search(request, keyword):
    filterset = DirectoryFilter(data={"keyword": keyword}, queryset=UserInfo.objects.all(), request=request)
    return list(filterset.qs)


def test_hidden_contact_fields_do_not_match(member):
    """字段白名单为空：手机号/邮箱不参与关键字匹配，避免隐藏值被探测。"""
    request = _request(fields={})
    assert _search(request, "13800001111") == []
    assert _search(request, "kw-member@example.com") == []
    assert [row.pk for row in _search(request, "关键字成员")] == [member.pk]
    assert [row.pk for row in _search(request, "dir_kw_member")] == [member.pk]


def test_authorized_contact_fields_match(member):
    """授权 phone 后关键字才能命中手机号；未授权的 email 仍不可探测。"""
    request = _request(fields={UserInfo._meta.label_lower: ["pk", "username", "phone"]})
    assert [row.pk for row in _search(request, "13800001111")] == [member.pk]
    assert _search(request, "kw-member@example.com") == []


def test_superuser_searches_all_contact_fields(member):
    request = _request(fields=None, superuser=True)
    assert [row.pk for row in _search(request, "13800001111")] == [member.pk]
    assert [row.pk for row in _search(request, "kw-member@example.com")] == [member.pk]
