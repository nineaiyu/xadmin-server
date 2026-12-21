# -*- coding: utf-8 -*-
"""packages/xadmin-common/common/contracts.py 契约面守护。

contracts 是框架层消费业务 app 的唯一显式出口：白名单即接口声明。这里的
守护保证声明不漂移——白名单里的每个名字都能从提供方解析出**同一对象**
（防笔误 / 提供方改名后静默失效），未声明名字不可达，Protocol 消费面
（SystemConfig / Menu 属性访问式两处）在提供方上真实存在。
"""

import pytest

import common.contracts as contracts


@pytest.mark.django_db
class TestContractWhitelist:
    def test_all_names_resolve_and_round_trip_identity(self):
        """白名单 ↔ 提供方往返恒等：契约名经 contracts 解析与直接从提供方
        模块解析必须是同一对象（同仓提供方改名/删名在此立即红）。"""
        from importlib import import_module

        for name, (provider, _reason) in contracts._CONTRACT_PROVIDERS.items():
            value = getattr(contracts, name)
            assert value is getattr(import_module(provider), name), name
            # 解析结果缓存进模块 globals：二次访问不重复触发 import 链
            assert contracts.__dict__[name] is value

    def test_all_matches_providers(self):
        assert set(contracts.__all__) == set(contracts._CONTRACT_PROVIDERS)

    def test_undeclared_name_unreachable(self):
        with pytest.raises(AttributeError):
            contracts.NotAContract  # noqa: B018 故意触发的属性访问

    def test_integrations_contract_names_match_sdk_objects(self):
        """外部服务适配器契约与 SDK 实现对象同一（同源再导出，不复制实现）。"""
        import integrations.contracts as integration_contracts
        import integrations.sdk.ai.async_chat as async_chat
        import integrations.sdk.ai.chat as ai_chat
        import integrations.sdk.ai.embeddings as ai_embeddings
        import integrations.sdk.im.base as im_base
        import integrations.sdk.im.dingtalk as dingtalk
        import integrations.sdk.im.feishu as feishu
        import integrations.sdk.im.wecom as wecom
        import integrations.sdk.sms.endpoint as sms_endpoint
        import integrations.sdk.sms.exceptions as sms_exceptions

        expected = {
            "AiSdkError": ai_chat.AiSdkError,
            "ChatCompletionsClient": ai_chat.ChatCompletionsClient,
            "AsyncChatCompletionsClient": async_chat.AsyncChatCompletionsClient,
            "EmbeddingClient": ai_embeddings.EmbeddingClient,
            "CodeError": sms_exceptions.CodeError,
            "CodeExpired": sms_exceptions.CodeExpired,
            "CodeSendOverRate": sms_exceptions.CodeSendOverRate,
            "SMS": sms_endpoint.SMS,
            "SMS_BACKENDS": sms_endpoint.BACKENDS,
            "load_sms_provider": sms_endpoint.load_sms_provider,
            "ImSdkError": im_base.ImSdkError,
            "DingTalkClient": dingtalk.DingTalkClient,
            "FeishuClient": feishu.FeishuClient,
            "WeComClient": wecom.WeComClient,
        }
        for name, sdk_object in expected.items():
            assert contracts._CONTRACT_PROVIDERS[name][0] == "integrations.contracts", name
            assert getattr(integration_contracts, name) is sdk_object, name
            assert getattr(contracts, name) is sdk_object, name

    def test_emit_webhook_event_provider_switched_to_open_platform(self):
        """Webhook 事件投递提供方归属开放平台包，且 common/open_platform/task 三面同源。"""
        import open_platform.contracts as open_platform_contracts
        from open_platform.services.webhook import emit_webhook_event as implementation

        import task.contracts as task_contracts

        assert contracts._CONTRACT_PROVIDERS["emit_webhook_event"][0] == "open_platform.contracts"
        assert contracts.emit_webhook_event is implementation
        assert open_platform_contracts.emit_webhook_event is implementation
        assert task_contracts.emit_webhook_event is implementation

    def test_api_grant_and_quota_warning_providers_switched_to_open_platform(self):
        """应用授权钩子与配额告警提供方归属开放平台契约面，common/open_platform/identity 同源。"""
        import open_platform.contracts as open_platform_contracts

        import identity.contracts as identity_contracts
        import identity.services as identity_services

        for name in ("apply_grant_fields", "apply_grant_row_scope", "publish_api_quota_warning"):
            implementation = getattr(identity_services, name)
            assert contracts._CONTRACT_PROVIDERS[name][0] == "open_platform.contracts", name
            assert getattr(contracts, name) is implementation, name
            assert getattr(open_platform_contracts, name) is implementation, name
            assert getattr(identity_contracts, name) is implementation, name

    def test_provider_modules_registered_as_contract_seams(self):
        """白名单声明的提供方模块必须全部在门禁 CONTRACT_SEAMS 登记（双向漂移）。"""
        import importlib.util
        from pathlib import Path

        script = Path(__file__).resolve().parents[3] / "scripts" / "check_cross_app_imports.py"
        spec = importlib.util.spec_from_file_location("xcai_contract_seams_guard", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        seams = module.CONTRACT_SEAMS[module.CONTRACTS_MODULE]
        declared = {provider for provider, _reason in contracts._CONTRACT_PROVIDERS.values()}
        assert declared <= set(seams)
        assert "integrations.contracts" in seams

    def test_no_business_import_at_module_level(self):
        """contracts 模块级零业务 import（import 轻量是契约面前提）。"""
        import re
        from pathlib import Path

        text = Path(contracts.__file__).read_text(encoding="utf-8")
        # 顶格行才算模块级（缩进的是 __getattr__ 内的惰性解析，属白名单机制本身）
        top_level = [ln for ln in text.splitlines() if ln[:1] not in ("", " ", "\t", "#")]
        business = [
            ln for ln in top_level if re.match(r"(?:from|import) (system|approval|ai|settings|notifications)\b", ln)
        ]
        assert business == []


@pytest.mark.django_db
class TestServicesCompatibilityShim:
    """``<app>.services`` 过渡兼容层：存量 import 与 contracts 解析同一对象。"""

    def test_shim_forwards_contract_members(self):
        from ai import contracts as ai_contracts
        from ai import services as ai_services
        from approval import contracts as approval_contracts
        from approval import services as approval_services

        assert ai_services.api_action_specs is ai_contracts.api_action_specs
        assert approval_services.process_approval is approval_contracts.process_approval

    def test_shim_forwards_lazy_models(self):
        from dataset import contracts as dataset_contracts
        from dataset import services as dataset_services

        assert dataset_services.Dataset is dataset_contracts.Dataset
        assert dataset_services.DynamicForm is dataset_contracts.DynamicForm


@pytest.mark.django_db
class TestProtocolSurface:
    """属性访问式消费面的 Protocol 消费面在提供方上真实存在（结构漂移守护）。"""

    def test_system_config_surface(self):
        SystemConfig = contracts.SystemConfig
        assert hasattr(SystemConfig, "objects")

    def test_menu_surface(self):
        Menu = contracts.Menu
        assert hasattr(Menu, "objects")
        assert hasattr(Menu.MenuChoices, "PERMISSION")


@pytest.mark.django_db
class TestProviderInjection:
    """注入制生命周期：覆盖即时生效、越界拒绝、fail-fast、回落。"""

    @pytest.fixture(autouse=True)
    def _clean_injections(self):
        """用例注册的覆盖与缓存残留全部撤除，恢复白名单默认初态。"""
        yield
        for name in list(contracts._CONTRACT_OVERRIDES):
            contracts.unregister_contract(name)
        for name in contracts._CONTRACT_PROVIDERS:
            contracts.__dict__.pop(name, None)

    def test_registered_provider_overrides_default(self):
        sentinel = object()
        contracts.register_contract("Setting", sentinel)
        assert contracts.Setting is sentinel
        # from-import 绑定：注册后再 import 的消费方拿到覆盖
        from common.contracts import Setting as imported

        assert imported is sentinel

    def test_injected_contracts_returns_snapshot_copy(self):
        sentinel = object()
        contracts.register_contract("Setting", sentinel)
        snapshot = contracts.injected_contracts()
        assert snapshot == {"Setting": sentinel}
        snapshot.clear()  # 副本修改不影响真实注册表
        assert contracts.Setting is sentinel

    def test_unregister_falls_back_to_default(self):
        from importlib import import_module

        sentinel = object()
        contracts.register_contract("Setting", sentinel)
        contracts.unregister_contract("Setting")
        default = import_module("settings.services").Setting
        assert contracts.Setting is default
        assert contracts.__dict__["Setting"] is default  # 回落后恢复默认缓存语义

    def test_outside_whitelist_rejected_and_still_unreachable(self):
        with pytest.raises(ValueError, match="契约面外不可注入"):
            contracts.register_contract("NotAContract", object())
        with pytest.raises(AttributeError):
            contracts.NotAContract  # noqa: B018 缝面不因注入扩大

    def test_duplicate_registration_fails_fast(self):
        sentinel = object()
        contracts.register_contract("Setting", sentinel)
        with pytest.raises(ValueError, match="重复注册"):
            contracts.register_contract("Setting", object())
        assert contracts.Setting is sentinel  # 原覆盖未被静默替换
        contracts.unregister_contract("Setting")
        replacement = object()
        contracts.register_contract("Setting", replacement)
        assert contracts.Setting is replacement  # 显式 unregister 后可替换

    def test_integrations_contract_can_be_injected(self):
        sentinel = object()
        contracts.register_contract("AiSdkError", sentinel)
        assert contracts.AiSdkError is sentinel
        contracts.unregister_contract("AiSdkError")
        from integrations.sdk.ai.chat import AiSdkError

        assert contracts.AiSdkError is AiSdkError

    def test_unregister_validates_and_idempotent(self):
        contracts.unregister_contract("Setting")  # 未注册过：幂等
        assert contracts.Setting is not None
        with pytest.raises(ValueError, match="契约面外"):
            contracts.unregister_contract("Evil")

    def test_entry_point_load_registers_providers(self, monkeypatch):
        import importlib.metadata

        sentinel = object()
        seen_groups = []

        class _FakeEP:
            def __init__(self, name, obj=None, load_error=None):
                self.name = name
                self._obj = obj
                self._load_error = load_error

            def load(self):
                if self._load_error is not None:
                    raise self._load_error
                return self._obj

        def _fake_entry_points(**kwargs):
            seen_groups.append(kwargs.get("group"))
            return [_FakeEP("Setting", sentinel), _FakeEP("emit_webhook_event", lambda *a, **k: None)]

        monkeypatch.setattr(importlib.metadata, "entry_points", _fake_entry_points)
        loaded = contracts.load_contract_entry_points()
        assert loaded == ["Setting", "emit_webhook_event"]
        assert seen_groups == [contracts.ENTRY_POINT_GROUP]
        assert contracts.Setting is sentinel
        # 函数契约同样可注入（渠道注册表键 / 委托函数面）
        assert callable(contracts.emit_webhook_event)

    def test_entry_point_failures_fail_fast(self, monkeypatch):
        import importlib.metadata

        class _FakeEP:
            def __init__(self, name, obj=None, load_error=None):
                self.name = name
                self._obj = obj
                self._load_error = load_error

            def load(self):
                if self._load_error is not None:
                    raise self._load_error
                return self._obj

        # 白名单外名字：拒绝注入（缝面不扩大），异常向上传播
        monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kw: [_FakeEP("Evil", object())])
        with pytest.raises(ValueError, match="契约面外不可注入"):
            contracts.load_contract_entry_points()
        # 提供方模块损坏（load 抛错）：启动期 fail-fast，不静默降级
        monkeypatch.setattr(
            importlib.metadata,
            "entry_points",
            lambda **kw: [_FakeEP("Setting", load_error=ImportError("broken distribution"))],
        )
        with pytest.raises(ImportError, match="broken distribution"):
            contracts.load_contract_entry_points()
        # 两个分发声明同名契约：重复注册 fail-fast
        monkeypatch.setattr(
            importlib.metadata,
            "entry_points",
            lambda **kw: [_FakeEP("Setting", object()), _FakeEP("Setting", object())],
        )
        with pytest.raises(ValueError, match="重复注册"):
            contracts.load_contract_entry_points()


def test_every_contract_has_protocol_type_face():
    """白名单每个契约名都有对应 Protocol / 类型别名（不造假：Protocol 带文档注释）。"""

    from typing import Any

    from common.contracts_protocols import CONTRACT_PROTOCOLS

    assert set(CONTRACT_PROTOCOLS) == set(contracts.__all__)
    for name, type_face in CONTRACT_PROTOCOLS.items():
        assert type_face is not Any, name
        if isinstance(type_face, type):
            assert (type_face.__doc__ or "").strip(), name
