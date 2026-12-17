# -*- coding: utf-8 -*-
"""报表定时投递的插件渠道边界测试。

覆盖：动态渠道清单（内置四渠道在前 + 插件渠道 user_selectable 口径）、
序列化器校验 / choices 接口 / report_notify_channels 过滤、_deliver_im 解析
PluginBackend 并调用 provider。
"""

import pytest
from rest_framework.exceptions import ValidationError

from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.hub import get_extension_hub
from common.core.plugin.standard_points import NOTIFICATION_CHANNEL_POINT
from dataset.models.dataset import Report
from dataset.report_render import _deliver_im, report_notify_channels
from dataset.serializers.report import (
    IM_NOTIFY_CHANNELS,
    REPORT_NOTIFY_CHANNELS,
    ReportSerializer,
    report_im_channel_codes,
    report_notify_channel_codes,
    report_notify_channel_labels,
)
from notifications.backends import PluginBackend, resolve_backend

pytestmark = pytest.mark.django_db

REPORTS_URL = "/api/dataset/reports"


@pytest.fixture(autouse=True)
def _reset_extensions():
    reset_extension_points()
    yield
    reset_extension_points()


def _register(code="acme_push", *, cid=None, provider=None, metadata=None):
    meta = {"code": code, "label": "Acme Push", "renderer": "get_text_msg", **(metadata or {})}
    if provider is None:

        def provider(notice, context=None):
            return None

    return get_extension_hub().register(
        NOTIFICATION_CHANNEL_POINT,
        cid or f"unit.report_{code}",
        provider,
        priority=0,
        package="unit_plugin",
        metadata=meta,
    )


class TestReportNotifyChannelCodes:
    def test_builtin_only_matches_constant(self):
        assert report_notify_channel_codes() == list(REPORT_NOTIFY_CHANNELS)

    def test_builtin_labels_and_im_codes(self):
        labels = report_notify_channel_labels()
        assert list(labels) == list(REPORT_NOTIFY_CHANNELS)
        for code in REPORT_NOTIFY_CHANNELS:
            assert isinstance(labels[code], str)
            assert labels[code]
        assert report_im_channel_codes() == list(IM_NOTIFY_CHANNELS)

    def test_appends_user_selectable_plugin_channel_only(self):
        _register("acme_push")
        _register("acme_site", metadata={"user_selectable": False})
        codes = report_notify_channel_codes()
        assert codes == [*REPORT_NOTIFY_CHANNELS, "acme_push"]
        assert "acme_site" not in codes
        labels = report_notify_channel_labels()
        assert labels["acme_push"] == "Acme Push"
        assert "acme_site" not in labels
        assert report_im_channel_codes() == [*IM_NOTIFY_CHANNELS, "acme_push"]

    def test_serializer_accepts_plugin_channel_and_rejects_unknown(self):
        _register("acme_push")
        serializer = ReportSerializer()
        assert serializer.validate_notify_channels(["email", "acme_push"]) == ["email", "acme_push"]
        with pytest.raises(ValidationError):
            serializer.validate_notify_channels(["telegram"])
        get_extension_hub().unregister(NOTIFICATION_CHANNEL_POINT, "unit.report_acme_push")
        with pytest.raises(ValidationError):
            serializer.validate_notify_channels(["acme_push"])

    def test_report_notify_channels_keeps_plugin_channel(self):
        _register("acme_push")
        report = Report(notify_channels=["email", "acme_push", "unknown"])
        assert report_notify_channels(report) == ["email", "acme_push"]
        assert report_notify_channels(Report(notify_channels=[])) == ["email"]

    def test_choices_endpoint_lists_plugin_channel(self, auth_client):
        _register("acme_push")
        _register("acme_site", metadata={"user_selectable": False})
        response = auth_client.get(f"{REPORTS_URL}/choices")
        assert response.status_code == 200, response.data
        choices = response.data["choices_dict"]
        assert choices["notify_channels"] == [*REPORT_NOTIFY_CHANNELS, "acme_push"]
        assert "acme_site" not in choices["notify_channels"]
        assert choices["notify_channel_labels"]["acme_push"] == "Acme Push"
        assert "acme_site" not in choices["notify_channel_labels"]
        assert choices["im_notify_channels"] == [*IM_NOTIFY_CHANNELS, "acme_push"]
        assert "acme_site" not in choices["im_notify_channels"]


class TestReportRuntimeCustomChannel:
    def test_runtime_custom_channel_in_choices_and_report_render(self, auth_client):
        from notifications.backends.specs import ChannelSpec, reset_channel_specs
        from notifications.registry import register_channel

        reset_channel_specs()
        try:
            register_channel(ChannelSpec(code="acme_sms", module="acme", renderer="get_text_msg", label="Acme SMS"))
            report = Report(notify_channels=["email", "acme_sms", "unknown"])
            assert report_notify_channels(report) == ["email", "acme_sms"]
            response = auth_client.get(f"{REPORTS_URL}/choices")
            assert response.status_code == 200, response.data
            choices = response.data["choices_dict"]
            assert choices["notify_channels"] == [*REPORT_NOTIFY_CHANNELS, "acme_sms"]
            assert choices["notify_channel_labels"]["acme_sms"] == "Acme SMS"
            assert choices["im_notify_channels"] == [*IM_NOTIFY_CHANNELS, "acme_sms"]
        finally:
            reset_channel_specs()
        assert report_notify_channel_codes() == list(REPORT_NOTIFY_CHANNELS)
        assert set(report_notify_channel_labels()) == set(REPORT_NOTIFY_CHANNELS)
        assert report_im_channel_codes() == list(IM_NOTIFY_CHANNELS)

    def test_deliver_im_runtime_custom_channel_without_provider_is_skipped(self, superuser, caplog):
        from notifications.backends.specs import ChannelSpec, reset_channel_specs
        from notifications.registry import register_channel

        reset_channel_specs()
        try:
            register_channel(ChannelSpec(code="acme_sms", module="acme", renderer="get_text_msg"))
            report = Report(
                name="运行期自定义渠道报表",
                notify_channels=["acme_sms"],
                im_recipients=[superuser.pk],
            )
            assert _deliver_im(report, 3) == []
            messages = [record.getMessage() for record in caplog.records]
            assert any("has no delivery provider registered" in message for message in messages)
        finally:
            reset_channel_specs()

    def test_deliver_im_runtime_custom_channel_uses_provider(self, superuser):
        from notifications.backends.specs import ChannelSpec, reset_channel_specs
        from notifications.registry import register_channel

        calls = []

        def provider(notice, context=None):
            calls.append((notice, context))

        reset_channel_specs()
        try:
            register_channel(
                ChannelSpec(code="acme_sms", module="acme", renderer="get_text_msg"),
                provider=provider,
            )
            report = Report(
                name="运行期自定义渠道报表",
                notify_channels=["acme_sms"],
                im_recipients=[superuser.pk],
            )
            assert _deliver_im(report, 7) == []
            assert len(calls) == 1
            notice, context = calls[0]
            assert notice["code"] == "acme_sms"
            assert [user.pk for user in notice["users"]] == [superuser.pk]
            assert notice["message_type"] == ""
            assert "7" in notice["msg"]["message"]
            assert context == {
                "code": "acme_sms",
                "message_type": "",
                "contribution_id": "runtime",
            }
        finally:
            reset_channel_specs()

    def test_deliver_im_runtime_provider_exception_reported_per_channel(self, superuser):
        from notifications.backends.specs import ChannelSpec, reset_channel_specs
        from notifications.registry import register_channel

        def broken(notice, context=None):
            raise RuntimeError("provider boom")

        reset_channel_specs()
        try:
            register_channel(
                ChannelSpec(code="acme_sms", module="acme", renderer="get_text_msg"),
                provider=broken,
            )
            report = Report(
                name="运行期自定义渠道报表",
                notify_channels=["acme_sms"],
                im_recipients=[superuser.pk],
            )
            assert _deliver_im(report, 3) == ["acme_sms: provider boom"]
        finally:
            reset_channel_specs()


class TestReportPluginChannelDelivery:
    def test_deliver_im_resolves_plugin_backend(self, superuser):
        calls = []

        def provider(notice, context=None):
            calls.append(notice)

        _register("acme_push", provider=provider)
        assert isinstance(resolve_backend("acme_push"), PluginBackend)
        report = Report(
            name="插件渠道报表",
            notify_channels=["acme_push"],
            im_recipients=[superuser.pk],
        )
        errors = _deliver_im(report, 5)
        assert errors == []
        assert len(calls) == 1
        notice = calls[0]
        assert notice["code"] == "acme_push"
        assert [user.pk for user in notice["users"]] == [superuser.pk]
        assert "5" in notice["msg"]["message"]
