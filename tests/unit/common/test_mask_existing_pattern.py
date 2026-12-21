# -*- coding: utf-8 -*-
"""存量脏脱敏 pattern 的输出侧行为：fail-closed，不再原值放行。

背景：``apply_mask`` 对非法 / 空 custom pattern 的直接调用保持原值返回（纯函数
兼容口径，另由 test_data_mask.py 钉住）；但**输出链路的规则统一经
``get_mask_rules`` 加载**——存量脏 pattern 在加载层降级为分段掩码，序列化器 /
数据集 / 操作日志 changes 等输出面因此不再把敏感字段原文放行。
"""

import pytest
from django.core.cache import cache
from django.test import RequestFactory

from audit.utils.mask import mask_operation_changes
from common.core.mask import apply_output_mask
from datamask.mask_rules import get_mask_rules
from datamask.models import DataMaskRule
from identity.models import UserInfo

pytestmark = pytest.mark.django_db

PHONE = "13812345678"


def _make_request(user, params=None):
    request = RequestFactory().get("/api/identity/user/", params or {})
    request.user = user
    return request


def _rule(pattern, mask_type="custom", field="phone", keep_head=3, keep_tail=2, **extra):
    """直写库建规则：绕过序列化器，模拟保存期校验上线前的存量脏配置。"""
    return DataMaskRule.objects.create(
        model="identity.userinfo",
        field=field,
        mask_type=mask_type,
        pattern=pattern,
        keep_head=keep_head,
        keep_tail=keep_tail,
        **extra,
    )


class TestOutputSourceMapReuse:
    """输出脱敏的「输出键 → source 链」映射按序列化器实例复用。

    改名字段（``source="phone"``）能否命中脱敏规则依赖这张映射：整页序列化时逐行
    重建纯属开销，但复用必须不改变掩码口径。这里同时钉住「同一实例复用同一映射」
    与「复用后逐行输出仍按规则掩码」。
    """

    def test_source_map_cached_and_masking_kept(self, normal_user, monkeypatch):
        from rest_framework import serializers

        import common.core.serializers as serializers_module
        from common.core.serializers import BaseModelSerializer
        from common.local import set_current_request

        # 关闭字段权限门禁：本用例只关心输出掩码，不引入字段白名单前置条件
        monkeypatch.setattr(serializers_module, "kernel_required_setting", lambda name: False)
        _rule(r"1[3-9]\d{9}")
        user = UserInfo.objects.create(username="masked_source", phone=PHONE, password="x")

        class RenamedPhoneSerializer(BaseModelSerializer):
            mobile = serializers.CharField(source="phone", read_only=True)

            class Meta:
                model = UserInfo
                fields = ["pk", "username", "mobile"]

        set_current_request(_make_request(normal_user))
        try:
            serializer = RenamedPhoneSerializer()
            first = serializer.to_representation(user)
            source_map = serializer._output_source_map
            second = serializer.to_representation(user)
        finally:
            set_current_request(None)

        assert first["mobile"] == second["mobile"] == "138******78"
        assert source_map["mobile"] == ("phone",)
        assert serializer._output_source_map is source_map, "整页序列化不应逐行重建 source 映射"


class TestExistingPatternFailClosed:
    def test_invalid_pattern_degraded_to_segment_mask(self):
        """存量非法正则：加载层降级为分段掩码（规则形态）。"""
        _rule("(")
        rules = get_mask_rules("identity.userinfo")
        assert rules[0]["mask_type"] == "name"
        assert rules[0]["field"] == "phone"

    def test_empty_pattern_degraded_to_segment_mask(self):
        """空 pattern 的 custom 规则（save 期放行过的存量形态）同样降级。"""
        _rule("")
        assert get_mask_rules("identity.userinfo")[0]["mask_type"] == "name"

    def test_catastrophic_backtracking_pattern_degraded(self):
        """灾难性回溯形态（嵌套量词）：降级，不在输出链路执行用户正则。"""
        _rule(r"(a+)+$")
        assert get_mask_rules("identity.userinfo")[0]["mask_type"] == "name"

    def test_valid_custom_pattern_unchanged(self, normal_user):
        """合法 pattern 不降级：custom 掩码按正则生效（对比「不误伤」面）。"""
        _rule(r"1[3-9]\d{9}")
        rules = get_mask_rules("identity.userinfo")
        assert rules[0]["mask_type"] == "custom"

        data = {"phone": PHONE}
        apply_output_mask(data, _make_request(normal_user), normal_user, UserInfo)
        assert data["phone"] == "138******78"

    def test_output_mask_masks_value_for_dirty_pattern(self, normal_user):
        """端到端：脏 pattern 规则下，非超管查看者拿到的是掩码而非原文。"""
        _rule("(")
        user = normal_user
        data = {"phone": PHONE}
        apply_output_mask(data, _make_request(user), user, UserInfo)
        assert data["phone"] == "138******78"  # 掩码输出，不再是 13812345678

    def test_operation_log_changes_masked_for_dirty_pattern(self, normal_user):
        """操作日志 changes JSON 输出：同样经规则加载层，脏 pattern 不原值放行。"""
        _rule("(")
        user = normal_user
        value = '{"phone": {"old": null, "new": "%s"}}'.replace("%s", PHONE)
        masked = mask_operation_changes(value, "identity.userinfo", _make_request(user), user)
        assert PHONE not in masked
        assert "138******78" in masked

    def test_operation_log_changes_masked_for_batch_row_key(self, normal_user):
        """批量更新的 diff 键形如 ``字段@pk``：取规则按裸字段名匹配，敏感值不得原样放行。"""
        _rule("(")
        cache.delete("data_mask_identity.userinfo")
        user = normal_user
        value = '{"phone@12": {"old": "13800000000", "new": "%s"}}'.replace("%s", PHONE)
        masked = mask_operation_changes(value, "identity.userinfo", _make_request(user), user)
        assert PHONE not in masked
        assert "138******78" in masked
