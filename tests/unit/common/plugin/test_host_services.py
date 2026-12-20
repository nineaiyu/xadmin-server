# -*- coding: utf-8 -*-
"""宿主服务注入通道（PM-31）：宿主服务接线 / 权限校验 / token 列表 / PEP 563 提示."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from common.core.events import reset_event_handlers, unregister_event_handler
from common.core.package import PackageManifest
from common.core.plugin.container import (
    ServiceContainer,
    ServiceError,
    ServiceNotRegisteredError,
    ServiceResolutionError,
    reset_container,
)
from common.core.plugin.context import create_plugin_context
from common.core.plugin.contracts_runtime import reset_contract_registry
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.host_services import (
    HOST_EVENT_PUBLISHER_TOKEN,
    HOST_REQUEST_SERVICE_TOKEN,
    HOST_SERVICE_TOKENS,
    HOST_SETTINGS_READER_TOKEN,
    HostEventPublisher,
    HostRequestService,
    HostSettingsReader,
    register_host_services,
)
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState, reset_plugin_manager
from common.core.plugin.permissions import (
    PluginPermissionError,
    reset_permission_audit_hooks,
)
from common.core.plugin.sandbox import reset_sandbox_manager
from common.local import set_current_request
from tests.unit.common.plugin._runtime_plugin_fixtures import write_plugin


@pytest.fixture(autouse=True)
def _clean_plugin_state():
    def _reset() -> None:
        set_current_request(None)
        reset_contract_registry()
        reset_container()
        reset_extension_points()
        reset_event_handlers()
        reset_permission_audit_hooks()
        reset_sandbox_manager()
        reset_plugin_manager()

    _reset()
    yield
    _reset()


def _manifest(package_id="acme_host", *, permissions=()):
    return PackageManifest(
        id=package_id,
        name=package_id,
        version="1.0.0",
        permissions=tuple(permissions),
    )


class TestHostServiceWiring:
    def test_manager_registers_first_batch_host_services(self):
        manager = PluginRuntimeManager()
        tokens = manager.container.plugin_accessible_tokens()
        assert set(HOST_SERVICE_TOKENS) <= set(tokens)
        metadata = manager.container.plugin_service_metadata(HOST_EVENT_PUBLISHER_TOKEN)
        assert metadata["plugin_accessible"] is True
        assert metadata["required_permission"] == "event.publish"
        assert (
            manager.container.plugin_service_metadata(HOST_SETTINGS_READER_TOKEN)["required_permission"]
            == "settings.read"
        )
        assert (
            manager.container.plugin_service_metadata(HOST_REQUEST_SERVICE_TOKEN)["required_permission"] == "data.read"
        )
        assert register_host_services(manager.container) is manager.container

    def test_plugin_resolves_event_publisher_and_publishes(self):
        manager = PluginRuntimeManager()
        context = create_plugin_context(
            _manifest("acme_evt", permissions=("event.publish",)),
            host_container=manager.container,
        )
        publisher = context.resolve_service(HOST_EVENT_PUBLISHER_TOKEN)
        assert isinstance(publisher, HostEventPublisher)
        received = []
        handler = lambda event: received.append(event)  # noqa: E731 测试订阅回调
        from common.core.events import register_event_handler

        register_event_handler("acme.host.published", handler)
        try:
            delivered = publisher.publish("acme.host.published", {"value": 7})
        finally:
            unregister_event_handler("acme.host.published", handler)
        assert delivered == 1
        assert received[0].payload == {"value": 7}
        assert received[0].source == "acme_evt"
        context.cleanup()

    def test_resolve_host_service_requires_permission(self):
        manager = PluginRuntimeManager()
        context = create_plugin_context(_manifest("acme_no_perm"), host_container=manager.container)
        with pytest.raises(PluginPermissionError) as exc_info:
            context.resolve_service(HOST_EVENT_PUBLISHER_TOKEN)
        assert exc_info.value.code == "XADM-PKG-410"
        assert "event.publish" in str(exc_info.value)
        context.cleanup()

    def test_settings_reader_uses_package_settings_schema(self, tmp_path, monkeypatch):
        package_dir = write_plugin(
            tmp_path,
            "acme_settings",
            permissions=("settings.read",),
            extra={"backend": {"apps": [], "settingsSchema": "settings.schema.json"}},
        )
        schema = {
            "version": 1,
            "entries": [
                {
                    "key": "acme.demo.greeting",
                    "type": "string",
                    "title": "问候语",
                    "default": "hello",
                    "secret": False,
                }
            ],
        }
        (package_dir / "settings.schema.json").write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        manager = PluginRuntimeManager()
        manager.register(package_dir)
        assert manager.enable("acme_settings").state is PluginState.ENABLED
        context = manager._records["acme_settings"].context  # noqa: SLF001 读取启用上下文

        from common.core.config import SysConfig

        monkeypatch.setattr(type(SysConfig), "get_data", lambda self, key, default_data=None, ignore_access=True: None)
        reader = context.resolve_service(HOST_SETTINGS_READER_TOKEN)
        assert isinstance(reader, HostSettingsReader)
        assert reader.get("acme.demo.greeting") == "hello"
        assert reader.get("acme.demo.missing", "fallback") == "fallback"
        manager.disable("acme_settings")

    def test_settings_reader_denied_without_settings_read(self):
        manager = PluginRuntimeManager()
        context = create_plugin_context(
            _manifest("acme_no_settings", permissions=("data.read",)),
            host_container=manager.container,
        )
        with pytest.raises(PluginPermissionError) as exc_info:
            context.resolve_service(HOST_SETTINGS_READER_TOKEN)
        assert exc_info.value.code == "XADM-PKG-410"
        assert "settings.read" in str(exc_info.value)
        context.cleanup()

    def test_request_service_reads_current_request_and_enforces_permission(self):
        manager = PluginRuntimeManager()
        context = create_plugin_context(
            _manifest("acme_req", permissions=("data.read",)),
            host_container=manager.container,
        )
        user = SimpleNamespace(username="alice")
        request = SimpleNamespace(user=user, request_uuid="req-123")
        set_current_request(request)
        service = context.resolve_service(HOST_REQUEST_SERVICE_TOKEN)
        assert isinstance(service, HostRequestService)
        assert service.current_request() is request
        assert service.current_user() is user
        assert service.request_id() == "req-123"

        denied = create_plugin_context(_manifest("acme_req_denied"), host_container=manager.container)
        with pytest.raises(PluginPermissionError) as exc_info:
            denied.resolve_service(HOST_REQUEST_SERVICE_TOKEN)
        assert exc_info.value.code == "XADM-PKG-410"
        assert "data.read" in str(exc_info.value)
        denied.cleanup()
        context.cleanup()

    def test_non_accessible_service_not_resolvable_and_lists_available_tokens(self):
        manager = PluginRuntimeManager()
        manager.container.register("host.hidden", lambda: "hidden")
        context = create_plugin_context(_manifest("acme_hidden"), host_container=manager.container)

        with pytest.raises(ServiceNotRegisteredError) as exc_info:
            context.resolve_service("host.hidden")
        message = str(exc_info.value)
        assert "host.hidden" in message
        assert "plugin_accessible" in message and "未标记" in message
        for token in HOST_SERVICE_TOKENS:
            assert token in message

        empty = ServiceContainer()
        other = create_plugin_context(_manifest("acme_empty"), host_container=empty)
        with pytest.raises(ServiceNotRegisteredError) as empty_info:
            other.resolve_service("host.missing")
        assert "当前宿主未提供服务 token" in str(empty_info.value)
        assert "no host service tokens" in str(empty_info.value)
        context.cleanup()
        other.cleanup()


class TestPep563Resolution:
    def test_future_annotations_class_token_fails_with_guidance(self):
        namespace: dict = {}
        exec(
            "from __future__ import annotations\n"
            "class TokenService: pass\n"
            "def factory(service: TokenService):\n"
            "    return service\n",
            namespace,
        )
        container = ServiceContainer()
        container.register_instance(namespace["TokenService"], object())
        container.register("svc", namespace["factory"])
        with pytest.raises(ServiceResolutionError) as exc_info:
            container.resolve("svc")
        message = str(exc_info.value)
        assert exc_info.value.code == "XADM-PKG-420"
        assert "PEP 563" in message and "from __future__ import annotations" in message
        assert "无法解析" in message and "cannot resolve parameter" in message
        assert "字符串 token" in message

    def test_future_annotations_param_name_and_string_token_work(self):
        namespace: dict = {}
        exec(
            "from __future__ import annotations\n"
            "def by_name(named_token):\n"
            "    return named_token\n"
            "def by_string(value: 'my.token'):\n"
            "    return value\n",
            namespace,
        )
        container = ServiceContainer()
        container.register_instance("named_token", "named-value")
        container.register_instance("my.token", "string-token-value")
        container.register("by-name", namespace["by_name"])
        container.register("by-string", namespace["by_string"])
        assert container.resolve("by-name") == "named-value"
        assert container.resolve("by-string") == "string-token-value"


class TestServiceErrorCodes:
    def test_service_error_family_codes_and_bilingual_messages(self):
        container = ServiceContainer()
        container.register("dup", lambda: 1)
        with pytest.raises(ServiceError) as dup_info:
            container.register("dup", lambda: 2)
        assert dup_info.value.code == "XADM-PKG-417"
        assert "已注册" in str(dup_info.value) and "already registered" in str(dup_info.value)

        with pytest.raises(ServiceNotRegisteredError) as missing_info:
            container.resolve("missing")
        assert missing_info.value.code == "XADM-PKG-418"
        assert "未注册" in str(missing_info.value) and "is not registered" in str(missing_info.value)

        with pytest.raises(ServiceError) as closed_info:
            scope = container.create_scope()
            scope.dispose()
            scope.resolve("dup")
        assert closed_info.value.code == "XADM-PKG-417"
        assert "已关闭" in str(closed_info.value) and "closed" in str(closed_info.value)

        container.register("boom", lambda: (_ for _ in ()).throw(RuntimeError("kaboom")))
        with pytest.raises(ServiceResolutionError) as resolution_info:
            container.resolve("boom")
        assert resolution_info.value.code == "XADM-PKG-420"
        assert "kaboom" in str(resolution_info.value)
