# -*- coding: utf-8 -*-
"""通知渠道标准扩展点注册与内置 / 运行期 / 插件来源区分守护。"""

import pytest

from common.core.plugin.extension_points import get_extension_registry, reset_extension_points
from common.core.plugin.host_contributions import (
    HOST_ORIGIN_BUILTIN,
    HOST_ORIGIN_RUNTIME,
    host_contribution_id,
    host_contribution_origin,
    is_host_contribution,
)
from common.core.plugin.hub import get_extension_hub
from common.core.plugin.standard_points import NOTIFICATION_CHANNEL_POINT
from notifications.backends import BACKEND
from notifications.backends.specs import (
    CHANNEL_SPECS,
    SPEC_BY_CODE,
    ChannelSpec,
    all_channel_specs,
    channel_spec_by_code,
    register_channel_spec,
    reset_channel_specs,
)


def _contribution(contribution_id):
    return get_extension_registry().get(NOTIFICATION_CHANNEL_POINT, contribution_id)


def test_builtin_channel_specs_are_host_contributions_on_standard_point():
    for spec in CHANNEL_SPECS:
        cid = host_contribution_id("notifications.channel", HOST_ORIGIN_BUILTIN, spec.code)
        contribution = _contribution(cid)
        assert contribution is not None
        assert host_contribution_origin(contribution) == HOST_ORIGIN_BUILTIN
        assert contribution.package == "notifications"
        assert contribution.version == "1"
        assert contribution.metadata["kind"] == "notification.channel"
        assert contribution.metadata["code"] == spec.code
        assert callable(contribution.provider)
    assert all_channel_specs() == CHANNEL_SPECS
    assert channel_spec_by_code("email") == SPEC_BY_CODE["email"]


def test_runtime_channel_spec_is_host_contribution_and_resettable(monkeypatch):
    class _FakeBackend:
        values = [*BACKEND.values, "unit_push"]

    monkeypatch.setattr("notifications.backends.BACKEND", _FakeBackend)
    spec = ChannelSpec(code="unit_push", module="unit_push", renderer="get_text_msg", html=False)
    reset_channel_specs()
    try:
        register_channel_spec(spec)
        cid = host_contribution_id("notifications.channel", HOST_ORIGIN_RUNTIME, "unit_push")
        contribution = _contribution(cid)
        assert contribution is not None
        assert host_contribution_origin(contribution) == HOST_ORIGIN_RUNTIME
        assert contribution.metadata["origin"] == HOST_ORIGIN_RUNTIME
        assert contribution.metadata["code"] == "unit_push"
        assert spec in all_channel_specs()
        assert channel_spec_by_code("unit_push") == spec
    finally:
        reset_channel_specs()
    assert _contribution(cid) is None
    assert channel_spec_by_code("unit_push") is None
    assert all_channel_specs() == CHANNEL_SPECS
    # reset 只丢弃运行期扩展，内置宿主贡献仍在
    builtin_cid = host_contribution_id("notifications.channel", HOST_ORIGIN_BUILTIN, "email")
    assert _contribution(builtin_cid) is not None


class TestCrossPathChannelConflict:
    def test_runtime_spec_conflicts_with_plugin_contribution(self, caplog):
        reset_extension_points()
        reset_channel_specs()
        try:
            get_extension_hub().register(
                NOTIFICATION_CHANNEL_POINT,
                "unit.cross_plugin",
                lambda notice, context=None: None,
                metadata={"code": "cross_push", "label": "Cross", "renderer": "get_text_msg"},
            )
            plugin_contrib = get_extension_registry().get(NOTIFICATION_CHANNEL_POINT, "unit.cross_plugin")
            assert plugin_contrib is not None
            assert is_host_contribution(plugin_contrib) is False
            with pytest.raises(ValueError, match="already declared"):
                register_channel_spec(ChannelSpec(code="cross_push", module="acme", renderer="get_text_msg"))
            get_extension_hub().unregister(NOTIFICATION_CHANNEL_POINT, "unit.cross_plugin")
            spec = register_channel_spec(ChannelSpec(code="cross_push", module="acme", renderer="get_text_msg"))
            assert spec.code == "cross_push"
        finally:
            reset_channel_specs()
            reset_extension_points()

    def test_plugin_contribution_yields_to_runtime_spec(self, caplog):
        reset_extension_points()
        reset_channel_specs()
        try:
            register_channel_spec(ChannelSpec(code="cross_runtime", module="acme", renderer="get_text_msg"))
            get_extension_hub().register(
                NOTIFICATION_CHANNEL_POINT,
                "unit.cross_runtime_plugin",
                lambda notice, context=None: None,
                priority=5,
                metadata={"code": "cross_runtime", "label": "Plugin", "renderer": "get_text_msg"},
            )
            specs = [item for item in all_channel_specs() if item.code == "cross_runtime"]
            assert len(specs) == 1
            assert specs[0].plugin is False
            assert specs[0].module == "acme"
            assert any("conflicts with existing channel" in record.getMessage() for record in caplog.records)
        finally:
            reset_channel_specs()
            reset_extension_points()
