# -*- coding: utf-8 -*-
"""通知渠道 SPI 与统一能力注册表的一致性守护。"""

import pytest

from common.core.capability import get_capability, get_capability_record, list_capabilities
from notifications.backends import BACKEND
from notifications.backends.specs import (
    CHANNEL_CAPABILITY_PREFIX,
    CHANNEL_SPECS,
    SPEC_BY_CODE,
    ChannelSpec,
    all_channel_specs,
    register_channel_spec,
    reset_channel_specs,
)


def test_builtin_channel_specs_visible_in_capability_registry():
    records = list_capabilities(prefix=CHANNEL_CAPABILITY_PREFIX)
    for spec in CHANNEL_SPECS:
        name = f"{CHANNEL_CAPABILITY_PREFIX}{spec.code}"
        assert name in records
        assert get_capability(name) is SPEC_BY_CODE[spec.code]
        record = get_capability_record(name)
        assert record is not None
        assert record.version == "1"
        assert record.package == "notifications"
        assert record.metadata == {"kind": "notification.channel", "code": spec.code}
    assert all_channel_specs() == CHANNEL_SPECS


def test_runtime_channel_spec_visible_in_capability_registry_and_resettable(monkeypatch):
    class _FakeBackend:
        values = [*BACKEND.values, "unit_push"]

    monkeypatch.setattr("notifications.backends.BACKEND", _FakeBackend)
    spec = ChannelSpec(code="unit_push", module="unit_push", renderer="get_text_msg", html=False)
    reset_channel_specs()
    try:
        register_channel_spec(spec)
        name = f"{CHANNEL_CAPABILITY_PREFIX}unit_push"
        assert get_capability(name) is spec
        assert spec in all_channel_specs()
        assert get_capability_record(name).metadata["code"] == "unit_push"
    finally:
        reset_channel_specs()
    assert get_capability(f"{CHANNEL_CAPABILITY_PREFIX}unit_push") is None
    assert all_channel_specs() == CHANNEL_SPECS
    # reset 只丢弃运行期扩展，内置渠道能力仍在
    assert get_capability(f"{CHANNEL_CAPABILITY_PREFIX}email") is SPEC_BY_CODE["email"]


class TestCrossPathChannelConflict:
    def test_runtime_spec_conflicts_with_plugin_contribution(self, caplog):
        from common.core.plugin.extension_points import reset_extension_points
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import NOTIFICATION_CHANNEL_POINT
        from notifications.backends.specs import ChannelSpec, register_channel_spec, reset_channel_specs

        reset_extension_points()
        reset_channel_specs()
        try:
            get_extension_hub().register(
                NOTIFICATION_CHANNEL_POINT,
                "unit.cross_plugin",
                lambda notice, context=None: None,
                metadata={"code": "cross_push", "label": "Cross", "renderer": "get_text_msg"},
            )
            with pytest.raises(ValueError, match="already declared"):
                register_channel_spec(ChannelSpec(code="cross_push", module="acme", renderer="get_text_msg"))
            get_extension_hub().unregister(NOTIFICATION_CHANNEL_POINT, "unit.cross_plugin")
            spec = register_channel_spec(ChannelSpec(code="cross_push", module="acme", renderer="get_text_msg"))
            assert spec.code == "cross_push"
        finally:
            reset_channel_specs()
            reset_extension_points()

    def test_plugin_contribution_yields_to_runtime_spec(self, caplog):
        from common.core.plugin.extension_points import reset_extension_points
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import NOTIFICATION_CHANNEL_POINT
        from notifications.backends.specs import (
            ChannelSpec,
            all_channel_specs,
            register_channel_spec,
            reset_channel_specs,
        )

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
