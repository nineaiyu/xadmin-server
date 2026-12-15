# -*- coding: utf-8 -*-
"""日志页 IP 过滤：完整 IP 走等值（命中 B-tree），部分串保持 icontains。

``idx_oplog_ip`` 是 inet 列上的 B-tree；``icontains`` 会编译成
``UPPER(HOST(column)) LIKE ...``，函数表达式用不上该索引。本用例同时锁定 SQL 形态
与结果语义（精确 IP 不再误匹配 ``10.1.1.10``），防止后续改回纯 icontains。
"""

import pytest

from audit.models import OperationLog, UserLoginLog
from audit.views.admin.loginlog import LoginLogFilter
from audit.views.admin.operationlog import OperationLogFilter
from audit.views.user.login_log import UserLoginLogFilter
from common.core.filter import IPAddressSearchFilter

pytestmark = pytest.mark.django_db


def _query(filterset_class, model, value):
    return filterset_class(data={"ipaddress": value}, queryset=model.objects.all()).qs


class TestFilterWiring:
    @pytest.mark.parametrize("filterset_class", [OperationLogFilter, LoginLogFilter, UserLoginLogFilter])
    def test_ipaddress_uses_shared_filter(self, filterset_class):
        assert isinstance(filterset_class.base_filters["ipaddress"], IPAddressSearchFilter)


class TestOperationLogIpFilter:
    @pytest.fixture
    def logs(self):
        OperationLog.objects.create(ipaddress="10.1.1.1")
        OperationLog.objects.create(ipaddress="10.1.1.10")
        OperationLog.objects.create(ipaddress="2001:db8::1")

    def test_complete_ip_matches_exactly(self, logs):
        queryset = _query(OperationLogFilter, OperationLog, "10.1.1.1")
        assert list(queryset.values_list("ipaddress", flat=True)) == ["10.1.1.1"]
        sql = str(queryset.query)
        assert "LIKE" not in sql and "UPPER" not in sql, sql

    def test_partial_keyword_keeps_icontains_semantics(self, logs):
        queryset = _query(OperationLogFilter, OperationLog, "10.1.1")
        assert set(queryset.values_list("ipaddress", flat=True)) == {"10.1.1.1", "10.1.1.10"}
        assert "LIKE" in str(queryset.query)

    def test_invalid_ip_falls_back_without_error(self, logs):
        queryset = _query(OperationLogFilter, OperationLog, "not-an-ip")
        assert list(queryset) == []
        assert "LIKE" in str(queryset.query)

    def test_ipv6_complete_ip_matches_canonical_form(self, logs):
        queryset = _query(OperationLogFilter, OperationLog, "2001:db8::1")
        assert list(queryset.values_list("ipaddress", flat=True)) == ["2001:db8::1"]


class TestLoginLogIpFilter:
    def test_complete_ip_is_exact(self):
        UserLoginLog.objects.create(ipaddress="10.1.1.1")
        UserLoginLog.objects.create(ipaddress="10.1.1.10")
        queryset = _query(LoginLogFilter, UserLoginLog, "10.1.1.1")
        assert list(queryset.values_list("ipaddress", flat=True)) == ["10.1.1.1"]
