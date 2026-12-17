# -*- coding: utf-8 -*-
"""审批业务摘要渲染器 SPI 与统一能力注册表的一致性守护。"""

import pytest

from common.core.capability import get_capability, get_capability_record


class TestBizRendererCapabilityRegistry:
    def test_builtin_renderers_visible_in_capability_registry(self):
        from approval.services.approval_flow.biz import RENDERERS

        for biz_type in ("leave", "dform_submission", "demo_book"):
            name = f"approval.biz_renderer.{biz_type}"
            assert callable(get_capability(name))
            record = get_capability_record(name)
            assert record is not None
            assert record.version == "1"
            assert record.package == "approval"
            assert record.metadata == {"kind": "approval.biz_renderer", "biz_type": biz_type}
            assert RENDERERS.get(biz_type) is get_capability(name)

    def test_registered_renderer_visible_and_resettable(self):
        from approval.services.approval_flow.biz import RENDERERS, biz_summary, register_biz_renderer

        class _Inst:
            biz_type = "unit_cap_biz"
            biz_id = "1"

        @register_biz_renderer("unit_cap_biz")
        def _render(instance):
            return {
                "type": "unit_cap_biz",
                "label": "单测",
                "title": "cap",
                "status": "s",
                "fields": [],
                "missing": False,
            }

        try:
            assert get_capability("approval.biz_renderer.unit_cap_biz") is _render
            assert biz_summary(_Inst())["title"] == "cap"
            with pytest.raises(ValueError, match="already declared"):
                register_biz_renderer("unit_cap_biz")(_render)
        finally:
            RENDERERS.reset()
        assert get_capability("approval.biz_renderer.unit_cap_biz") is None
        assert biz_summary(_Inst())["missing"] is True
        # reset 保留内置能力
        assert callable(get_capability("approval.biz_renderer.leave"))


class TestBizRendererExtensionPointFallback:
    @pytest.fixture(autouse=True)
    def _reset_extensions(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    def test_capability_renderer_takes_precedence_over_extension(self):
        from approval.services.approval_flow.biz import RENDERERS, biz_summary, register_biz_renderer
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import APPROVAL_BIZ_RENDERER_POINT

        class _Inst:
            biz_type = "unit_ext_priority_biz"
            biz_id = "7"

        def _summary(title):
            return {
                "type": "unit_ext_priority_biz",
                "label": "单测",
                "title": title,
                "status": "s",
                "fields": [],
                "missing": False,
            }

        seen = {}

        def extension_renderer(instance, context=None):
            seen["context"] = context
            return _summary("ext")

        get_extension_hub().register(
            APPROVAL_BIZ_RENDERER_POINT,
            "unit.ext_priority",
            extension_renderer,
            metadata={"biz_type": "unit_ext_priority_biz"},
        )
        assert biz_summary(_Inst())["title"] == "ext"
        assert seen["context"] == {"biz_type": "unit_ext_priority_biz"}

        @register_biz_renderer("unit_ext_priority_biz")
        def _render(instance):
            return _summary("cap")

        try:
            assert biz_summary(_Inst())["title"] == "cap"
        finally:
            RENDERERS.reset()
        # 能力渲染器移除后回退到扩展点贡献
        assert biz_summary(_Inst())["title"] == "ext"
