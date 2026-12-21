# -*- coding: utf-8 -*-
"""审批业务摘要渲染器标准扩展点（宿主内置 / 运行期 / 插件回退）守护。"""

import pytest

from common.core.plugin.extension_points import get_extension_registry
from common.core.plugin.host_contributions import (
    HOST_ORIGIN_BUILTIN,
    HOST_ORIGIN_RUNTIME,
    host_contribution_id,
    host_contribution_origin,
)
from common.core.plugin.standard_points import APPROVAL_BIZ_RENDERER_POINT


class TestBizRendererHostContributions:
    def test_builtin_renderers_are_host_contributions_on_standard_point(self):
        from approval.services.approval_flow.biz import RENDERERS

        for biz_type in ("leave", "dform_submission", "demo_book"):
            cid = host_contribution_id("approval.biz_renderer", HOST_ORIGIN_BUILTIN, biz_type)
            contribution = get_extension_registry().get(APPROVAL_BIZ_RENDERER_POINT, cid)
            assert contribution is not None
            assert host_contribution_origin(contribution) == HOST_ORIGIN_BUILTIN
            assert contribution.version == "1"
            assert contribution.package == "approval"
            assert contribution.metadata["kind"] == "approval.biz_renderer"
            assert contribution.metadata["biz_type"] == biz_type
            assert contribution.metadata["origin"] == HOST_ORIGIN_BUILTIN
            assert RENDERERS.get(biz_type) is contribution.provider

    def test_registered_renderer_is_host_contribution_and_resettable(self):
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

        cid = host_contribution_id("approval.biz_renderer", HOST_ORIGIN_RUNTIME, "unit_cap_biz")
        try:
            contribution = get_extension_registry().get(APPROVAL_BIZ_RENDERER_POINT, cid)
            assert contribution is not None
            assert host_contribution_origin(contribution) == HOST_ORIGIN_RUNTIME
            assert contribution.provider is _render
            assert biz_summary(_Inst())["title"] == "cap"
            with pytest.raises(ValueError, match="already declared"):
                register_biz_renderer("unit_cap_biz")(_render)
        finally:
            RENDERERS.reset()
        assert get_extension_registry().get(APPROVAL_BIZ_RENDERER_POINT, cid) is None
        assert biz_summary(_Inst())["missing"] is True
        builtin_cid = host_contribution_id("approval.biz_renderer", HOST_ORIGIN_BUILTIN, "leave")
        assert get_extension_registry().get(APPROVAL_BIZ_RENDERER_POINT, builtin_cid) is not None


class TestBizRendererExtensionPointFallback:
    @pytest.fixture(autouse=True)
    def _reset_extensions(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    def test_runtime_renderer_takes_precedence_over_extension(self):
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
        # 运行期宿主渲染器移除后回退到扩展点贡献
        assert biz_summary(_Inst())["title"] == "ext"


class TestBizRendererSandbox:
    @pytest.fixture(autouse=True)
    def _reset(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    @staticmethod
    def _register_renderer(cid, provider, biz_type, *, priority=0):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import APPROVAL_BIZ_RENDERER_POINT

        return get_extension_hub().register(
            APPROVAL_BIZ_RENDERER_POINT,
            cid,
            provider,
            priority=priority,
            metadata={"biz_type": biz_type},
        )

    def test_extension_renderer_sandbox_timeout_degrades_to_missing(self, monkeypatch):
        import time

        from approval.services.approval_flow.biz import biz_summary
        from common.core.plugin.sandbox import SandboxManager, SandboxPolicy

        class _Inst:
            biz_type = "unit_timeout_biz"
            biz_id = "1"

        entered = []

        def slow(instance, context=None):
            entered.append(1)
            time.sleep(0.2)
            return {"type": "unit_timeout_biz", "title": "late"}

        self._register_renderer("unit.slow_renderer", slow, "unit_timeout_biz")
        manager = SandboxManager(SandboxPolicy(timeout_ms=20, circuit_breaker_threshold=5))
        monkeypatch.setattr("common.core.plugin.sandbox.get_sandbox_manager", lambda: manager)
        monkeypatch.setattr(
            "common.core.plugin.hub.ExtensionHub._policy_for_point",
            lambda self, point_id: SandboxPolicy(timeout_ms=20, circuit_breaker_threshold=5),
        )
        try:
            summary = biz_summary(_Inst())
            assert summary is not None
            assert summary["missing"] is True
            assert entered == [1]
        finally:
            manager.shutdown(wait=False)

    def test_extension_renderer_circuit_breaker_isolates_broken_provider(self, monkeypatch):
        from approval.services.approval_flow.biz import biz_summary
        from common.core.plugin.sandbox import SandboxManager, SandboxPolicy

        class _Inst:
            biz_type = "unit_circuit_biz"
            biz_id = "1"

        calls = []

        def broken(instance, context=None):
            calls.append(1)
            raise RuntimeError("renderer boom")

        self._register_renderer("unit.broken_renderer", broken, "unit_circuit_biz")
        manager = SandboxManager(SandboxPolicy(timeout_ms=1000, circuit_breaker_threshold=1, reset_ms=60000))
        monkeypatch.setattr("common.core.plugin.sandbox.get_sandbox_manager", lambda: manager)
        monkeypatch.setattr(
            "common.core.plugin.hub.ExtensionHub._policy_for_point",
            lambda self, point_id: SandboxPolicy(timeout_ms=20, circuit_breaker_threshold=5),
        )
        monkeypatch.setattr(
            "common.core.plugin.hub.ExtensionHub._policy_for_point",
            lambda self, point_id: SandboxPolicy(timeout_ms=1000, circuit_breaker_threshold=1, reset_ms=60000),
        )
        try:
            first = biz_summary(_Inst())
            second = biz_summary(_Inst())
            assert first is not None and first["missing"] is True
            assert second is not None and second["missing"] is True
            assert len(calls) == 1
        finally:
            manager.shutdown(wait=False)

    def test_runtime_register_over_extension_shadows_extension(self):
        from approval.services.approval_flow.biz import RENDERERS, biz_summary, register_biz_renderer

        class _Inst:
            biz_type = "unit_shadow_biz"
            biz_id = "1"

        self._register_renderer(
            "unit.shadow_ext",
            lambda instance, context=None: {"type": "unit_shadow_biz", "title": "ext", "missing": False},
            "unit_shadow_biz",
        )

        @register_biz_renderer("unit_shadow_biz")
        def _render(instance):
            return {"type": "unit_shadow_biz", "title": "cap", "missing": False}

        try:
            assert biz_summary(_Inst())["title"] == "cap"
        finally:
            RENDERERS.reset()
        assert biz_summary(_Inst())["title"] == "ext"
