# -*- coding: utf-8 -*-
"""字段级数据脱敏：apply_mask 纯函数 / 规则缓存与失效 / 序列化器输出掩码 / 管理接口。"""

from unittest.mock import patch

import pytest
from django.test import RequestFactory, override_settings

from audit.utils.mask import apply_mask
from common.core.mask import apply_output_mask
from common.local import set_current_request
from datamask.mask_rules import get_mask_rules, invalid_mask_cache
from datamask.models import DataMaskRule
from datamask.serializers import DataMaskRuleSerializer
from datamask.views import PREVIEW_MAX_VALUE_LENGTH, PREVIEW_MAX_VALUES
from identity.models import UserInfo
from identity.serializers.userinfo import UserInfoSerializer

pytestmark = pytest.mark.django_db

PHONE = "13812345678"


def _make_request(user, fields=None):
    request = RequestFactory().get("/api/identity/user/")
    request.user = user
    request.fields = fields or {"identity.userinfo": ["pk", "username", "nickname", "phone", "email"]}
    set_current_request(request)
    return request


def _serialize(user, instance=None, request=None, **kwargs):
    return UserInfoSerializer(instance or user, context={"request": request}, **kwargs).data


def _make_request_with_params(user, params=None, path="/api/identity/user/"):
    """带查询参数的请求（?mask=false 原文通道用例）。"""
    request = RequestFactory().get(path, params or {})
    request.user = user
    request.fields = {"identity.userinfo": ["pk", "username", "nickname", "phone", "email"]}
    set_current_request(request)
    return request


def _rule(model="identity.userinfo", field="phone", mask_type="phone", sort=0, **extra):
    rule = DataMaskRule.objects.create(model=model, field=field, mask_type=mask_type, sort=sort, **extra)
    return rule


class TestApplyMask:
    """纯函数六种掩码 + 边界。"""

    def test_phone_segment(self):
        rule = {"mask_type": "phone", "keep_head": 3, "keep_tail": 4}
        assert apply_mask(PHONE, rule) == "138****5678"

    def test_custom_keep_head_tail(self):
        rule = {"mask_type": "name", "keep_head": 1, "keep_tail": 1}
        assert apply_mask("张三丰", rule) == "张*丰"
        assert apply_mask("欧阳锋", rule) == "欧*锋"

    def test_custom_mask_char(self):
        rule = {"mask_type": "phone", "keep_head": 3, "keep_tail": 2, "mask_char": "%"}
        assert apply_mask(PHONE, rule) == "138%%%%%%78"

    def test_email_masks_local_only(self):
        rule = {"mask_type": "email", "keep_head": 1, "keep_tail": 0}
        assert apply_mask("ab@example.com", rule) == "a*@example.com"

    def test_custom_regex_pattern(self):
        rule = {"mask_type": "custom", "keep_head": 1, "keep_tail": 1, "pattern": r"\d{4}"}
        assert apply_mask("1234", rule) == "1**4"

    def test_custom_illegal_regex_returns_original(self):
        rule = {"mask_type": "custom", "keep_head": 1, "keep_tail": 1, "pattern": "("}
        assert apply_mask("1381234", rule) == "1381234"

    def test_short_value_returns_original(self):
        rule = {"mask_type": "phone", "keep_head": 3, "keep_tail": 4}
        assert apply_mask("138", rule) == "138"

    def test_empty_and_none_and_non_str(self):
        rule = {"mask_type": "phone", "keep_head": 3, "keep_tail": 4}
        assert apply_mask("", rule) == ""
        assert apply_mask(None, rule) is None
        assert apply_mask(12345, rule) == 12345


class TestCustomPatternSaveValidation:
    """自定义正则保存期试编译：非法正则入口即拒，不再流入运行时静默失效。"""

    def test_accepts_valid_custom_pattern(self):
        serializer = DataMaskRuleSerializer(
            data={"model": "identity.userinfo", "field": "phone", "mask_type": "custom", "pattern": r"1[3-9]\d{9}"}
        )
        assert serializer.is_valid(), serializer.errors

    def test_rejects_illegal_custom_pattern(self):
        serializer = DataMaskRuleSerializer(
            data={"model": "identity.userinfo", "field": "phone", "mask_type": "custom", "pattern": "("}
        )
        assert not serializer.is_valid()
        assert "pattern" in serializer.errors
        assert "(" in str(serializer.errors["pattern"])  # 报错携带正则原文

    def test_create_defaults_to_custom_and_validates(self):
        """创建时未显式携带 mask_type：按模型默认 custom 参与判定。"""
        serializer = DataMaskRuleSerializer(data={"model": "identity.userinfo", "field": "phone", "pattern": "("})
        assert not serializer.is_valid()
        assert "pattern" in serializer.errors

    def test_patch_to_custom_validates_stored_pattern(self):
        """PATCH 把 mask_type 改成 custom 时，存量非法 pattern 同样被拦截。"""
        rule = DataMaskRule.objects.create(model="identity.userinfo", field="phone", mask_type="phone", pattern="(")
        serializer = DataMaskRuleSerializer(rule, data={"mask_type": "custom"}, partial=True)
        assert not serializer.is_valid()
        assert "pattern" in serializer.errors

    def test_non_custom_type_leaves_pattern_unvalidated(self):
        """pattern 仅在 mask_type=custom 时参与脱敏：其他类型不因存量非法值卡保存。"""
        serializer = DataMaskRuleSerializer(
            data={"model": "identity.userinfo", "field": "phone", "mask_type": "phone", "pattern": "("}
        )
        assert serializer.is_valid(), serializer.errors


class TestMaskRulesCache:
    def test_load_active_rules_sorted_by_sort(self):
        _rule(model="identity.userinfo", field="email", mask_type="email", sort=2)
        _rule(model="identity.userinfo", field="phone", mask_type="phone", sort=1)
        _rule(model="identity.userinfo", field="phone", mask_type="phone", sort=0, is_active=False)
        rules = get_mask_rules("identity.userinfo")
        assert [r["field"] for r in rules] == ["phone", "email"]
        assert rules[0].get("roles") == []

    def test_post_save_signal_invalidates_cache(self):
        rule = _rule()
        assert get_mask_rules("identity.userinfo")  # 预热缓存
        rule.is_active = False
        rule.save()
        assert get_mask_rules("identity.userinfo") == []

    def test_roles_m2m_changed_invalidates_cache(self, role):
        rule = _rule()
        get_mask_rules("identity.userinfo")  # 预热
        rule.roles.add(role)
        rules = get_mask_rules("identity.userinfo")
        assert rules[0]["roles"] == [role.pk]

    def test_invalid_mask_cache_by_model(self):
        _rule(model="system.message", field="content", mask_type="name")
        assert get_mask_rules("system.message")  # 预热缓存
        invalid_mask_cache("system.message")
        from django.core.cache import cache

        assert cache.get("data_mask_system.message") is None  # 键已被显式失效
        # 规则删除后（pre_delete 信号失效）重新加载为空
        DataMaskRule.objects.filter(model="system.message").delete()
        assert get_mask_rules("system.message") == []


class TestJsonPathOutputMask:
    def test_dataset_json_column_uses_root_field_rule(self, normal_user):
        """数据集 JSON 路径列（data.phone）按根字段 data 的规则掩码。"""
        _rule(field="data", mask_type="phone")
        request = _make_request(normal_user)
        row = {"data.phone": PHONE, "data.note": "ok"}
        apply_output_mask(row, request, normal_user, UserInfo)
        assert row["data.phone"] == "138******78"


class TestSourceAwareMasking:
    """字段改名 / 点号 source：规则按模型字段声明，输出键必须还原成裸字段名再匹配。"""

    @staticmethod
    def _renamed_phone_serializer():
        from rest_framework import serializers

        from common.core.serializers import BaseModelSerializer

        class _RenamedPhoneSerializer(BaseModelSerializer):
            mobile = serializers.CharField(source="phone", read_only=True)

            class Meta:
                model = UserInfo
                fields = ["pk", "mobile"]

        return _RenamedPhoneSerializer

    @staticmethod
    def _dotted_source_serializer():
        from rest_framework import serializers

        from common.core.serializers import BaseModelSerializer

        class _DottedSourceSerializer(BaseModelSerializer):
            dept_name = serializers.CharField(source="dept.name", read_only=True)

            class Meta:
                model = UserInfo
                fields = ["pk", "dept_name"]

        return _DottedSourceSerializer

    def test_renamed_source_is_masked(self, normal_user):
        normal_user.phone = PHONE
        normal_user.save()
        _rule()
        _make_request(normal_user, fields={"identity.userinfo": ["pk", "mobile"]})
        data = self._renamed_phone_serializer()(normal_user).data
        assert data["mobile"] == "138******78"

    def test_renamed_source_exempt_for_superuser(self, superuser):
        superuser.phone = PHONE
        superuser.save()
        _rule()
        _make_request(superuser, fields={"identity.userinfo": ["pk", "mobile"]})
        assert self._renamed_phone_serializer()(superuser).data["mobile"] == PHONE

    def test_original_and_renamed_field_both_masked(self, normal_user):
        """同一字段以原名 + 改名两种形态输出时两个键都要掩码（别名不因直名命中而漏）。"""
        from rest_framework import serializers

        from common.core.serializers import BaseModelSerializer

        class _DualPhoneSerializer(BaseModelSerializer):
            mobile = serializers.CharField(source="phone", read_only=True)

            class Meta:
                model = UserInfo
                fields = ["pk", "phone", "mobile"]

        normal_user.phone = PHONE
        normal_user.save()
        _rule()
        _make_request(normal_user, fields={"identity.userinfo": ["pk", "phone", "mobile"]})
        data = _DualPhoneSerializer(normal_user).data
        assert data["phone"] == "138******78"
        assert data["mobile"] == "138******78"

    def test_dotted_source_is_masked(self, normal_user):
        from identity.models import DeptInfo

        dept = DeptInfo.objects.create(name="研发部", code="src_mask_dept")
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        _rule(field="dept", mask_type="name", keep_head=1, keep_tail=1)
        _make_request(normal_user, fields={"identity.userinfo": ["pk", "dept_name"]})
        data = self._dotted_source_serializer()(normal_user).data
        assert data["dept_name"] == "研*部"

    def test_field_rule_matches_bare_name_and_dotted_path(self):
        from common.core.mask import field_rule_matches

        assert field_rule_matches("phone", "mobile", ("phone",)) is True
        assert field_rule_matches("dept", "dept_name", ("dept", "name")) is True
        assert field_rule_matches("dept.name", "dept_name", ("dept", "name")) is True
        assert field_rule_matches("name", "dept_name", ("dept", "name")) is False


class TestMaskedWritebackWithSource:
    """掩码回写守护按 source 还原裸字段名：改名与点号 source 同样丢弃掩码值。"""

    def test_renamed_source_writeback_dropped(self, normal_user):
        from rest_framework import serializers

        from common.core.serializers import BaseModelSerializer

        class _RenamedNicknameSerializer(BaseModelSerializer):
            display_name = serializers.CharField(source="nickname")

            class Meta:
                model = UserInfo
                fields = ["pk", "display_name"]

        normal_user.nickname = "张三丰"
        normal_user.save()
        _rule(field="nickname", mask_type="name", keep_head=1, keep_tail=1)
        _make_request(normal_user, fields={"identity.userinfo": ["pk", "display_name"]})
        serializer = _RenamedNicknameSerializer(normal_user, data={"display_name": "张*丰"}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        normal_user.refresh_from_db()
        assert normal_user.nickname == "张三丰"

    def test_dotted_source_writeback_dropped(self, normal_user):
        from rest_framework import serializers

        from common.core.serializers import BaseModelSerializer
        from identity.models import DeptInfo

        class _DottedDeptSerializer(BaseModelSerializer):
            dept_name = serializers.CharField(source="dept.name")

            class Meta:
                model = UserInfo
                fields = ["pk", "dept_name"]

        dept = DeptInfo.objects.create(name="研发部", code="src_wb_dept")
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        _rule(field="dept", mask_type="name", keep_head=1, keep_tail=1)
        _make_request(normal_user, fields={"identity.userinfo": ["pk", "dept_name"]})
        serializer = _DottedDeptSerializer(normal_user, data={"dept_name": "研*部"}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        dept.refresh_from_db()
        assert dept.name == "研发部"


class TestSerializerMasking:
    def test_normal_user_phone_masked(self, normal_user):
        normal_user.phone = PHONE
        normal_user.save()
        _rule()  # 模型默认 keep_head=3 / keep_tail=2
        _make_request(normal_user)
        data = _serialize(normal_user)
        assert data["phone"] == "138******78"

    def test_superuser_exempt(self, superuser):
        superuser.phone = PHONE
        superuser.save()
        _rule()
        _make_request(superuser)
        data = _serialize(superuser)
        assert data["phone"] == PHONE

    def test_ignore_field_permission_exempt(self, normal_user):
        """编辑原文通道：ignore_field_permission 请求输出原文（前端编辑表单原文来源）。"""
        normal_user.phone = PHONE
        normal_user.save()
        _rule()
        _make_request(normal_user)
        data = UserInfoSerializer(normal_user, ignore_field_permission=True).data
        assert data["phone"] == PHONE
        # 普通通道仍掩码（对比保障）
        assert _serialize(normal_user)["phone"] == "138******78"

    def test_rule_restricted_by_roles(self, normal_user, role):
        normal_user.phone = PHONE
        normal_user.email = "nobody@example.com"
        normal_user.save()
        # phone 掩码仅对 role 生效；email 掩码（keep_head=1）无角色限制、对所有非超管生效
        _rule(field="phone", mask_type="phone", sort=0).roles.add(role)
        _rule(field="email", mask_type="email", keep_head=1, sort=1)
        user_no_role = UserInfo.objects.create_user(username="lisi", password="Test@123456")
        user_no_role.phone = "13987654321"
        user_no_role.email = "other@example.com"
        user_no_role.save()
        _make_request(user_no_role)
        data = _serialize(user_no_role)
        assert data["phone"] == "13987654321"  # 无该角色 → 不掩码
        assert data["email"] == "o****@example.com"  # 无角色限制规则生效
        _make_request(normal_user)
        data2 = _serialize(normal_user)
        assert data2["phone"] == "138******78"  # 命中角色 → 掩码
        assert data2["email"] == "n*****@example.com"

    def test_dept_role_grants_mask(self, normal_user):
        """部门挂角色与直挂角色同口径：规则命中部门角色时同样掩码。"""
        from identity.models import DeptInfo, UserRole

        normal_user.phone = PHONE
        normal_user.save()
        dept = DeptInfo.objects.create(name="脱敏部门", code="mask_dept")
        role = UserRole.objects.create(name="脱敏角色", code="mask_role")
        dept.roles.add(role)
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        _rule(field="phone", mask_type="phone", sort=0).roles.add(role)
        _make_request(normal_user)
        assert _serialize(normal_user)["phone"] == "138******78"

    def test_multi_rule_smallest_sort_wins(self, normal_user, role):
        normal_user.phone = PHONE
        normal_user.save()
        _rule(mask_type="phone", keep_head=3, keep_tail=4, sort=0).roles.add(role)
        _rule(mask_type="name", keep_head=1, keep_tail=1, sort=1)
        _make_request(normal_user)
        data = _serialize(normal_user)
        # 命中 sort=0（phone 掩码）→ 保留 3+4；不被 sort=1 的 name 规则覆盖
        assert data["phone"] == "138****5678"

    def test_write_path_keeps_original(self, normal_user):
        """只脱敏输出不脱敏输入：序列化后掩码不影响 DB 原值。"""
        normal_user.phone = PHONE
        normal_user.save()
        _rule()
        _make_request(normal_user)
        data = _serialize(normal_user)
        assert data["phone"] == "138******78"
        normal_user.refresh_from_db()
        assert normal_user.phone == PHONE


class TestNestedOutputMasking:
    """嵌套输出收口：关联字段 attrs 同过目标模型规则（历史实现只掩码主链路）。"""

    def test_related_field_attrs_masked(self, normal_user, superuser):
        """DeptSerializer.leader（attrs 含 nickname）受 identity.userinfo 规则约束。"""
        from identity.models import DeptInfo
        from identity.serializers.department import DeptSerializer

        normal_user.nickname = "张三丰"
        normal_user.save()
        dept = DeptInfo.objects.create(name="研发部", leader=normal_user)
        _rule(field="nickname", mask_type="name", keep_head=1, keep_tail=1)
        fields = {
            "identity.userinfo": ["pk", "username", "nickname"],
            "identity.deptinfo": ["pk", "name", "leader"],
        }

        _make_request(normal_user, fields=fields)
        data = DeptSerializer(dept).data
        assert data["leader"]["nickname"] == "张*丰"

        # 豁免口径与主链路一致：超管拿原文
        _make_request(superuser, fields=fields)
        assert DeptSerializer(dept).data["leader"]["nickname"] == "张三丰"

    def test_related_field_arbitrary_attrs_masked(self, normal_user):
        """自定义 attrs（含 phone）同样掩码；原文通道豁免同样生效。"""
        from common.core.fields import BasePrimaryKeyRelatedField
        from common.core.serializers import BaseModelSerializer
        from identity.models import DeptInfo

        normal_user.phone = PHONE
        normal_user.save()
        dept = DeptInfo.objects.create(name="测试部", leader=normal_user)
        _rule()  # phone 规则

        class _ProbeSerializer(BaseModelSerializer):
            leader = BasePrimaryKeyRelatedField(queryset=UserInfo.objects.all(), attrs=["pk", "nickname", "phone"])

            class Meta:
                model = DeptInfo
                fields = ["pk", "name", "leader"]

        fields = {
            "identity.userinfo": ["pk", "nickname", "phone"],
            "identity.deptinfo": ["pk", "name", "leader"],
        }
        _make_request(normal_user, fields=fields)
        data = _ProbeSerializer(dept).data
        assert data["leader"]["phone"] == "138******78"
        assert data["leader"]["pk"] == normal_user.pk

        # 显式豁免（编辑原文通道）：嵌套输出同样放行原文
        assert _ProbeSerializer(dept, ignore_field_permission=True).data["leader"]["phone"] == PHONE


class TestMaskOriginalChannel:
    """原文通道（?mask=false + 更新权限）与掩码回写守护。"""

    def test_original_channel_gated_by_update_permission(self, normal_user, role, menu_factory):
        """GET 详情请求 + 该地址的 PUT 权限 → 原文；无更新权限 → 仍掩码。

        同一 path 的 GET / PUT / PATCH 是三条主键不同的菜单，门禁必须按**请求地址**
        判定：按菜单主键比对时 GET 详情请求永远命中不了更新权限菜单（通道恒关）。
        """
        from django.core.cache import cache

        normal_user.phone = PHONE
        normal_user.save()
        _rule()
        detail_url = f"/api/identity/user/{normal_user.pk}"
        perm = menu_factory("用户更新", path="api/identity/user/(?P<pk>[^/.]+)$", method="PUT")
        role.menu.add(perm)
        # 权限查询按 {user.pk}_{method} 缓存 24h，跨用例复用需先清理
        cache.clear()

        _make_request_with_params(normal_user, {"mask": "false"}, path=detail_url)
        assert _serialize(normal_user)["phone"] == PHONE

        # 无更新权限（角色未授予 PUT 菜单）：原文通道不放行
        role.menu.remove(perm)
        cache.clear()
        _make_request_with_params(normal_user, {"mask": "false"}, path=detail_url)
        assert _serialize(normal_user)["phone"] == "138******78"

        # 未显式请求原文：即使有更新权限也掩码（列表/详情/导出口径不变）
        role.menu.add(perm)
        cache.clear()
        _make_request_with_params(normal_user, path=detail_url)
        assert _serialize(normal_user)["phone"] == "138******78"

    def test_masked_writeback_dropped(self, normal_user):
        """掩码回写守护：编辑表单原样提交掩码值时不覆盖库内原文。

        用可写字段 nickname（UserInfoSerializer 的 phone 为 read_only，写路径不适用）。
        """
        normal_user.nickname = "张三丰"
        normal_user.save()
        _rule(field="nickname", mask_type="name", keep_head=1, keep_tail=1)
        _make_request(normal_user)
        assert _serialize(normal_user)["nickname"] == "张*丰"

        serializer = UserInfoSerializer(normal_user, data={"nickname": "张*丰"}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        normal_user.refresh_from_db()
        assert normal_user.nickname == "张三丰"  # 掩码值被丢弃

    def test_original_channel_access_audited(self, normal_user, role, menu_factory):
        """原文通道放行时记审计日志：谁 / 哪个模型，且**每请求只记一次**。"""
        from django.core.cache import cache

        normal_user.phone = PHONE
        normal_user.save()
        _rule()
        perm = menu_factory("用户更新", path="api/identity/user/(?P<pk>[^/.]+)$", method="PUT")
        role.menu.add(perm)
        cache.clear()

        request = _make_request_with_params(normal_user, {"mask": "false"}, path=f"/api/identity/user/{normal_user.pk}")
        other = UserInfo.objects.create_user(username="audit_target", password="Test@123456")
        with patch("audit.utils.mask.logger") as mock_logger:
            _ = UserInfoSerializer([normal_user, other], many=True, context={"request": request}).data
        mock_logger.warning.assert_called_once()
        _, audited_user_pk, _path, model_label = mock_logger.warning.call_args[0]
        assert audited_user_pk == normal_user.pk
        assert model_label == "identity.userinfo"

        # 未走原文通道（无 ?mask=false）不记审计
        _make_request_with_params(normal_user)
        with patch("audit.utils.mask.logger") as mock_logger_plain:
            _serialize(normal_user)
        mock_logger_plain.warning.assert_not_called()

    def test_original_channel_access_persisted_to_operation_log(self, normal_user, role, menu_factory):
        """原文通道访问落库（module=mask:original，可按人/按模型检索），每请求一条。"""
        from django.core.cache import cache

        from audit.models import OperationLog

        normal_user.phone = PHONE
        normal_user.save()
        _rule()
        perm = menu_factory("用户更新", path="api/identity/user/(?P<pk>[^/.]+)$", method="PUT")
        role.menu.add(perm)
        cache.clear()
        OperationLog.objects.filter(module="mask:original").delete()

        request = _make_request_with_params(normal_user, {"mask": "false"}, path=f"/api/identity/user/{normal_user.pk}")
        other = UserInfo.objects.create_user(username="audit_target2", password="Test@123456")
        _ = UserInfoSerializer([normal_user, other], many=True, context={"request": request}).data

        rows = OperationLog.objects.filter(module="mask:original")
        assert rows.count() == 1  # 列表逐行调用只记一条
        row = rows.first()
        assert row.creator_id == normal_user.pk
        assert row.object_pk == "identity.userinfo"
        assert row.path == f"/api/identity/user/{normal_user.pk}"
        assert row.method == "GET"

        # 未走原文通道（无 ?mask=false）不落库
        _make_request_with_params(normal_user, path=f"/api/identity/user/{normal_user.pk}")
        _serialize(normal_user)
        assert OperationLog.objects.filter(module="mask:original").count() == 1

    def test_real_change_still_written(self, normal_user):
        """真实改动（提交值 != 掩码结果）照常写入。"""
        normal_user.nickname = "张三丰"
        normal_user.save()
        _rule(field="nickname", mask_type="name", keep_head=1, keep_tail=1)
        _make_request(normal_user)

        serializer = UserInfoSerializer(normal_user, data={"nickname": "李四光"}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        normal_user.refresh_from_db()
        assert normal_user.nickname == "李四光"


class TestMaskOriginalChannelAPI:
    """原文通道的真实 HTTP 链路（权限解析 → 序列化器豁免）。

    单测里直接构造 request 会绕开 IsAuthenticated 的菜单解析，掩盖
    「GET 请求 + 该地址更新权限」这一真实组合，故补一条端到端请求用例。
    """

    @override_settings(PERMISSION_FIELD_ENABLED=False)
    def test_detail_request_returns_original_with_update_permission(self, normal_user, role, menu_factory):
        """字段权限单独关闭（与本期关注点正交）：聚焦原文通道门禁本身。"""
        from django.core.cache import cache
        from rest_framework.test import APIClient

        from system.models import DataPermission

        normal_user.phone = PHONE
        normal_user.save()
        _rule()
        # 数据权限默认拒绝：列表/详情需要显式「全部数据」规则才可见
        dp = DataPermission.objects.create(
            name="E2E-全部用户数据",
            rules=[
                {
                    "table": "identity.userinfo",
                    "field": "id",
                    "type": "value.all",
                    "match": "",
                    "value": "",
                    "exclude": False,
                }
            ],
            mode_type=DataPermission.ModeChoices.OR,
            is_active=True,
        )
        dp.menu.clear()
        normal_user.rules.add(dp)
        role.menu.add(
            menu_factory("list:SystemUser", path="api/identity/user$", method="GET"),
            menu_factory("retrieve:SystemUser", path="api/identity/user/(?P<pk>[^/.]+)$", method="GET"),
            menu_factory("partialUpdate:SystemUser", path="api/identity/user/(?P<pk>[^/.]+)$", method="PATCH"),
        )
        cache.clear()

        client = APIClient()
        client.force_authenticate(user=normal_user)

        resp = client.get(f"/api/identity/user/{normal_user.pk}?mask=false")
        assert resp.status_code == 200
        assert resp.data["data"]["phone"] == PHONE

        # 未显式请求原文：即使有更新权限也掩码（列表/详情/导出口径不变）
        resp_masked = client.get(f"/api/identity/user/{normal_user.pk}")
        assert resp_masked.data["data"]["phone"] == "138******78"


class TestMaskRuleAPI:
    def test_preview_action(self, auth_client):
        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {"value": PHONE, "rule": {"mask_type": "phone", "keep_head": 3, "keep_tail": 4}},
            format="json",
        )
        assert resp.data["code"] == 1000
        assert resp.data["data"]["result"] == "138****5678"

    def test_preview_batch_values(self, auth_client):
        """批量样例：逐条 results，result 保留首条（单值调用向后兼容）。"""
        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {
                "values": [PHONE, "13900000000"],
                "rule": {"mask_type": "phone", "keep_head": 3, "keep_tail": 4},
            },
            format="json",
        )
        assert resp.data["code"] == 1000
        data = resp.data["data"]
        assert [item["input"] for item in data["results"]] == [PHONE, "13900000000"]
        assert data["results"][0]["output"] == "138****5678"
        assert data["result"] == data["results"][0]["output"]
        assert data["truncated"] is False

    def test_preview_value_newline_split(self, auth_client):
        """value 内含换行时按行拆分（尾随换行不产生空样例）。"""
        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {
                "value": f"{PHONE}\n13900000000\n",
                "rule": {"mask_type": "phone", "keep_head": 3, "keep_tail": 4},
            },
            format="json",
        )
        assert resp.data["code"] == 1000
        assert [item["input"] for item in resp.data["data"]["results"]] == [PHONE, "13900000000"]

    def test_preview_truncates_over_limit(self, auth_client):
        """样例条数超上限截断；单条超长截断后仍可脱敏。"""
        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {
                "values": [PHONE] * (PREVIEW_MAX_VALUES + 5),
                "rule": {"mask_type": "phone", "keep_head": 3, "keep_tail": 4},
            },
            format="json",
        )
        data = resp.data["data"]
        assert len(data["results"]) == PREVIEW_MAX_VALUES
        assert data["truncated"] is True

        long_resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {"values": ["1" * (PREVIEW_MAX_VALUE_LENGTH + 10)], "rule": {"mask_type": "phone"}},
            format="json",
        )
        long_data = long_resp.data["data"]
        assert long_data["truncated"] is True
        assert len(long_data["results"][0]["input"]) == PREVIEW_MAX_VALUE_LENGTH

    def test_preview_invalid_values_type(self, auth_client):
        """values 非数组：返回可读校验失败，而不是 500。"""
        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {"values": "not-a-list", "rule": {"mask_type": "phone"}},
            format="json",
        )
        assert resp.status_code == 400

    def test_preview_illegal_pattern_flags_invalid(self, auth_client):
        """非法自定义正则：预览仍返回原值不炸，但 data.invalid_pattern=true 显式标记未生效。"""
        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {"value": PHONE, "rule": {"mask_type": "custom", "keep_head": 3, "keep_tail": 2, "pattern": "("}},
            format="json",
        )
        assert resp.data["code"] == 1000
        data = resp.data["data"]
        assert data["result"] == PHONE
        assert data["invalid_pattern"] is True

    def test_preview_catastrophic_pattern_is_not_executed(self, auth_client):
        """灾难性回溯正则直接标记未生效：预览不能在请求线程里跑死正则。"""
        payload = "a" * 64 + "!"
        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {
                "value": payload,
                "rule": {"mask_type": "custom", "keep_head": 3, "keep_tail": 2, "pattern": "(a+)+$"},
            },
            format="json",
        )
        assert resp.data["code"] == 1000
        assert resp.data["data"]["invalid_pattern"] is True
        assert resp.data["data"]["result"] == payload

    def test_preview_valid_pattern_flag_false(self, auth_client):
        """合法自定义正则：正常脱敏，invalid_pattern=False（响应结构只增不改）。"""
        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {
                "value": PHONE,
                "rule": {"mask_type": "custom", "keep_head": 3, "keep_tail": 2, "pattern": r"1[3-9]\d{9}"},
            },
            format="json",
        )
        assert resp.data["code"] == 1000
        data = resp.data["data"]
        assert data["result"] == "138******78"
        assert data["invalid_pattern"] is False

    def test_create_illegal_custom_pattern_rejected(self, auth_client):
        """非法自定义正则：创建被 400 拒绝，报错含正则原文，规则不落库。"""
        resp = auth_client.post(
            "/api/audit/mask-rules",
            {"model": "identity.userinfo", "field": "phone", "mask_type": "custom", "pattern": "("},
            format="json",
        )
        assert resp.status_code == 400
        assert "(" in str(resp.data["detail"])
        assert not DataMaskRule.objects.filter(field="phone", mask_type="custom").exists()

    def test_create_valid_custom_pattern_masks_as_before(self, auth_client):
        """保存合法自定义正则成功，且按已存规则脱敏行为不变。"""
        resp = auth_client.post(
            "/api/audit/mask-rules",
            {"model": "identity.userinfo", "field": "phone", "mask_type": "custom", "pattern": r"1[3-9]\d{9}"},
            format="json",
        )
        assert resp.data["code"] == 1000
        rule = next(
            r for r in get_mask_rules("identity.userinfo") if r["field"] == "phone" and r["mask_type"] == "custom"
        )
        assert apply_mask(PHONE, rule) == "138******78"

    def test_crud_smoke(self, auth_client):
        resp = auth_client.post(
            "/api/audit/mask-rules",
            {"model": "identity.userinfo", "field": "phone", "mask_type": "phone", "keep_head": 3, "keep_tail": 4},
            format="json",
        )
        assert resp.data["code"] == 1000
        pk = resp.data["data"]["pk"]
        listing = auth_client.get("/api/audit/mask-rules")
        assert listing.data["code"] == 1000
        assert any(row["pk"] == pk for row in listing.data["data"]["results"])
        deleted = auth_client.delete(f"/api/audit/mask-rules/{pk}")
        assert deleted.data["code"] == 1000
        assert not DataMaskRule.objects.filter(pk=pk).exists()


class TestPreviewRolesContext:
    """预览的角色视角模拟：与运行时「规则 roles ∩ 查看者角色」裁剪同口径。

    运行时按「规则绑定的角色 ∩ 查看者实际角色」决定规则是否生效（超管恒豁免），
    预览端点补齐同一语义——否则配置者无法预演「某角色之外的用户看到什么」。
    """

    PREVIEW_URL = "/api/audit/mask-rules/preview"

    def _post(self, client, rule, viewer_roles=None):
        payload = {"value": PHONE, "rule": rule}
        if viewer_roles is not None:
            payload["viewer_roles"] = viewer_roles
        return client.post(self.PREVIEW_URL, payload, format="json")

    def test_rule_without_roles_applies_to_any_viewer(self, auth_client, role):
        resp = self._post(
            auth_client, {"mask_type": "phone", "keep_head": 3, "keep_tail": 2}, viewer_roles=[str(role.pk)]
        )
        data = resp.data["data"]
        assert data["applied"] is True
        assert data["result"] == "138******78"

    def test_rule_roles_intersecting_viewer_roles_applies(self, auth_client, role):
        resp = self._post(
            auth_client,
            {"mask_type": "phone", "keep_head": 3, "keep_tail": 2, "roles": [str(role.pk)]},
            viewer_roles=[str(role.pk)],
        )
        data = resp.data["data"]
        assert data["applied"] is True
        assert data["result"] == "138******78"

    def test_rule_roles_disjoint_viewer_roles_skipped(self, auth_client, role):
        from identity.models import UserRole

        other = UserRole.objects.create(name="其他角色", code="other-role")
        resp = self._post(
            auth_client,
            {"mask_type": "phone", "keep_head": 3, "keep_tail": 2, "roles": [str(role.pk)]},
            viewer_roles=[str(other.pk)],
        )
        data = resp.data["data"]
        assert data["applied"] is False
        # 原样回显：results 保持 input → input
        assert data["result"] == PHONE
        assert data["results"] == [{"input": PHONE, "output": PHONE}]

    def test_missing_viewer_roles_means_no_roles(self, auth_client, role):
        """viewer_roles 缺省 = 查看者无任何角色：绑角色规则不生效，未绑规则照常生效。"""
        resp = self._post(auth_client, {"mask_type": "phone", "keep_head": 3, "keep_tail": 2, "roles": [str(role.pk)]})
        data = resp.data["data"]
        assert data["applied"] is False
        assert data["result"] == PHONE

    def test_role_pk_types_normalized_as_strings(self, auth_client, role):
        """pk 两侧 str 化比较：int 形式的 pk 不会与 UUID 角色误判相交，str 形式正常命中。"""
        rule = {"mask_type": "phone", "keep_head": 3, "keep_tail": 2, "roles": [123]}
        resp = self._post(auth_client, rule, viewer_roles=[str(role.pk)])
        assert resp.data["data"]["applied"] is False
        assert resp.data["data"]["result"] == PHONE

    def test_viewer_roles_not_list_rejected(self, auth_client):
        resp = self._post(auth_client, {"mask_type": "phone"}, viewer_roles="admin")
        assert resp.status_code == 400

    def test_rule_roles_not_list_rejected(self, auth_client):
        resp = self._post(auth_client, {"mask_type": "phone", "roles": "admin"})
        assert resp.status_code == 400


class TestPreviewPermission:
    """preview 权限点：非超管脱敏管理员需显式授权 preview:SystemDataMaskRule。"""

    PREVIEW_URL = "/api/audit/mask-rules/preview"
    PREVIEW_PERM_PATH = "api/audit/mask-rules/preview$"

    def _post(self, client):
        return client.post(
            self.PREVIEW_URL,
            {"value": PHONE, "rule": {"mask_type": "phone", "keep_head": 3, "keep_tail": 2}},
            format="json",
        )

    def test_preview_without_code_403(self, api_client, normal_user):
        """仅持有 list 等其他权限码（或无任何码）→ 403：按钮显隐依据 preview 码。"""
        api_client.force_authenticate(user=normal_user)
        assert self._post(api_client).status_code == 403

    def test_preview_with_code_200(self, api_client, normal_user, role, menu_factory):
        role.menu.add(menu_factory(name="preview:SystemDataMaskRule", path=self.PREVIEW_PERM_PATH, method="POST"))
        api_client.force_authenticate(user=normal_user)
        resp = self._post(api_client)
        assert resp.status_code == 200, resp.data
        assert resp.data["code"] == 1000
        assert resp.data["data"]["applied"] is True

    def test_preview_method_must_match(self, api_client, normal_user, role, menu_factory):
        """权限码按方法精确匹配：仅授 GET 码打 POST preview → 403。"""
        role.menu.add(menu_factory(name="wrong-method", path=self.PREVIEW_PERM_PATH, method="GET"))
        api_client.force_authenticate(user=normal_user)
        assert self._post(api_client).status_code == 403


class TestMaskPreviewRegexSafety:
    """自定义正则预览的输入上限与灾难性回溯保护。"""

    def test_preview_rejects_overlong_pattern(self, auth_client):
        from audit.utils.mask import MAX_CUSTOM_PATTERN_LENGTH

        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {"value": PHONE, "rule": {"mask_type": "custom", "pattern": "a" * (MAX_CUSTOM_PATTERN_LENGTH + 1)}},
            format="json",
        )
        assert resp.data["code"] == 1000
        assert resp.data["data"]["invalid_pattern"] is True

    def test_preview_catastrophic_pattern_times_out(self, auth_client):
        # 交替式回溯（(a|aa)+$）不在静态启发式名单内，子进程超时应转 400 而不是挂住 worker
        resp = auth_client.post(
            "/api/audit/mask-rules/preview",
            {"value": "a" * 100 + "!", "rule": {"mask_type": "custom", "pattern": "(a|aa)+$"}},
            format="json",
        )
        assert resp.status_code == 400
        assert "timed out" in str(resp.data).lower() or "超时" in str(resp.data)


class TestRelatedLabelMasking:
    """关联字段 label 与掩码后的 data 同口径：label_builder 不得把原文带出来。"""

    def test_label_uses_masked_username(self, normal_user):
        from common.core.fields_related import DisplayRelatedField
        from common.core.serializers import BaseModelSerializer
        from system.models import DataDict

        class _DictSerializer(BaseModelSerializer):
            creator = DisplayRelatedField(
                read_only=True, allow_null=True, attrs=["pk", "username"], label_builder=lambda value: value.username
            )

            class Meta:
                model = DataDict
                fields = ["pk", "creator"]

        target = UserInfo.objects.create_user(username="alice", password="Test@123456")
        _rule(field="username", mask_type="name", keep_head=1, keep_tail=0)
        invalid_mask_cache()
        row = DataDict.objects.create(code="mask_related_label", label="L", creator=target)
        request = _make_request(
            normal_user,
            fields={"system.datadict": ["pk", "creator"], "identity.userinfo": ["pk", "username"]},
        )
        payload = _DictSerializer(row, context={"request": request}).data
        assert payload["creator"]["username"] == "a****"
        assert payload["creator"]["label"] == payload["creator"]["username"]


class TestMaskPreviewSpawnBranch:
    """请求线程（非主线程）走 spawn：子进程需自行导入本模块，必须仍能正常脱敏。

    只用主线程 fork 分支的用例无法发现「spawn 导入链失败 → 所有预览稳定 400」
    （单元测试全绿而生产请求全挂）。
    """

    def test_custom_pattern_preview_works_in_spawn_context(self, monkeypatch):
        import multiprocessing

        from audit.utils import mask

        monkeypatch.setattr(
            mask,
            "_preview_process_context",
            lambda: (multiprocessing.get_context("spawn"), 15.0),
        )
        rule = {"mask_type": "custom", "pattern": r"\d{4}", "keep_head": 0, "keep_tail": 0, "mask_char": "*"}
        outputs = mask.apply_masks_with_timeout(["13812345678"], rule)
        # 与主进程口径一致（等价于子进程成功导入模块并执行纯函数）
        assert outputs == [mask.apply_mask("13812345678", rule)]
        assert outputs and "*" in outputs[0]
