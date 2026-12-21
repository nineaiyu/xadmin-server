"""契约缝的「提供方包被摘除 → 空实现」守护。

摘除（``PACKAGE_DISABLE``）只是不装配：被摘包的代码仍在盘上、模块仍可 import，
契约缝若照旧导入提供方模块就是「摘了还在跑」。本文件锁定三件事：

1. 解析序：注入覆盖 → 提供方包被摘除则空实现 → 白名单默认；解除摘除恢复真实
   提供方，缓存清理语义与默认值一致；
2. 空实现表逐名行为：不导入被摘包代码、消费方读面不炸、无法直通的显式抛
   ``PackageDisabledError``；
3. 完整性：提供方根包不是内核包的契约名必须显式登记空实现，漏登记即红。
"""

import importlib
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.test import override_settings

# 消费方模块在模块 import 期经 from-import 绑定契约值：必须在本模块顶层导入（早于
# 清缓存 fixture），否则用例内的首次导入会在摘除生效前把真实实现写进契约缓存
import common.contracts as contracts
import common.swagger.ai_meta as ai_meta
import mfa.backends.email as email_backend
from common.contracts import PackageDisabledError

#: 内核包的导入根（恒不可摘）：其契约名不需要空实现
KERNEL_PACKAGE_ROOTS = frozenset({"identity", "system", "audit", "notifications", "settings", "file", "task"})

INTEGRATIONS_EXCEPTIONS = ("AiSdkError", "ImSdkError")
INTEGRATIONS_CLIENTS = (
    "ChatCompletionsClient",
    "AsyncChatCompletionsClient",
    "EmbeddingClient",
    "SMS",
    "load_sms_provider",
    "DingTalkClient",
    "FeishuClient",
    "WeComClient",
)
#: 定义在内核 verify_code、integrations 只做再导出的验证码异常
KERNEL_VERIFY_CODE_EXCEPTIONS = ("CodeError", "CodeExpired", "CodeSendOverRate")


def _reset_contract_cache() -> None:
    """撤除注入覆盖并清空全部契约解析缓存。

    空实现与真实实现一样缓存进 ``common.contracts`` 的模块 globals；残留会让相邻用例
    （或别的测试模块）继续读到陈旧对象。
    """
    for name in list(contracts._CONTRACT_OVERRIDES):
        contracts.unregister_contract(name)
    for name in contracts._CONTRACT_PROVIDERS:
        contracts.__dict__.pop(name, None)


@pytest.fixture(autouse=True)
def _isolated_contracts():
    _reset_contract_cache()
    yield
    _reset_contract_cache()


class _ImportSpy:
    """记录测试期间对指定根包的 import 尝试（meta path finder，只观察、不放行）。"""

    def __init__(self, *roots: str) -> None:
        self.roots = frozenset(roots)
        self.attempts: list[str] = []

    def find_spec(self, fullname: str, path=None, target=None) -> None:
        if fullname.split(".", 1)[0] in self.roots:
            self.attempts.append(fullname)
        return None


@pytest.fixture
def import_spy() -> Callable[..., _ImportSpy]:
    """``import_spy("open_platform")``：此后对 ``open_platform.*`` 的任何导入都会被记录。"""
    spies: list[_ImportSpy] = []

    def _start(*roots: str) -> _ImportSpy:
        spy = _ImportSpy(*roots)
        sys.meta_path.insert(0, spy)
        spies.append(spy)
        return spy

    yield _start
    for spy in spies:
        sys.meta_path.remove(spy)


def _non_kernel_contracts() -> dict[str, str]:
    """提供方根包不是内核包的契约名 → 提供方根包。"""
    return {
        name: module.split(".", 1)[0]
        for name, (module, _reason) in contracts._CONTRACT_PROVIDERS.items()
        if module.split(".", 1)[0] not in KERNEL_PACKAGE_ROOTS
    }


# ---------------------------------------------------------------- 解析序


class TestResolutionOrder:
    def test_removed_provider_resolves_to_empty_implementation(self):
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            emit = contracts.emit_webhook_event
            assert emit("user.login_succeeded", {"username": "alice"}) is None

        assert emit.__module__ == contracts.__name__  # 内核 no-op，不是 open_platform 的实现
        assert contracts.__dict__["emit_webhook_event"] is emit  # 与默认值一样缓存进 globals

    def test_re_enabling_package_restores_real_provider(self):
        """解除摘除并失效缓存后：契约面恢复解析到真实提供方（空实现不残留）。"""
        from open_platform.services.webhook import emit_webhook_event as implementation

        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            assert contracts.emit_webhook_event is not implementation
            contracts.invalidate_contract("emit_webhook_event")
        assert contracts.emit_webhook_event is implementation

    def test_injected_override_wins_while_provider_removed(self):
        """二开显式注入先于摘除判定：摘除期间注入的提供方照常生效，撤销后回落空实现。"""
        sentinel = object()
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            contracts.register_contract("emit_webhook_event", sentinel)
            assert contracts.emit_webhook_event is sentinel
            assert contracts.disabled_provider_package("emit_webhook_event") is None
        contracts.unregister_contract("emit_webhook_event")
        assert contracts.emit_webhook_event is not sentinel

    def test_invalidate_drops_stale_real_implementation_once_removed(self):
        """已缓存真实实现 → 摘除 + 失效：重新解析为空实现，不留下陈旧的真实实现。"""
        from open_platform.services.webhook import emit_webhook_event as implementation

        assert contracts.emit_webhook_event is implementation  # 先缓存真实实现
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            contracts.invalidate_contract("emit_webhook_event")
            emit = contracts.emit_webhook_event
            assert emit is not implementation
            assert emit("user.login_failed", {}) is None

    def test_unregister_never_leaves_stale_empty_implementation(self):
        """摘除态缓存了空实现 → 注册覆盖 → 撤销（仍摘除）回落空实现；解除摘除并失效后恢复真实实现。"""
        from open_platform.services.webhook import emit_webhook_event as implementation

        sentinel = object()
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            contracts.emit_webhook_event("user.login_failed", {})  # 解析并缓存空实现
            contracts.register_contract("emit_webhook_event", sentinel)
            contracts.unregister_contract("emit_webhook_event")
            assert contracts.emit_webhook_event is not sentinel
            assert contracts.emit_webhook_event("user.login_failed", {}) is None
        contracts.invalidate_contract("emit_webhook_event")
        assert contracts.emit_webhook_event is implementation

    def test_default_contract_provider_walks_the_same_empty_implementations(self):
        """插件复用内核默认实现的入口与 ``__getattr__`` 走同一张空实现表。"""
        from open_platform.services.webhook import emit_webhook_event as implementation

        with override_settings(PACKAGE_DISABLE=["open_platform", "ai", "integrations"]):
            default_emit = contracts.default_contract_provider("emit_webhook_event")
            assert default_emit("user.login_succeeded", {}) is None
            assert default_emit is not implementation
            assert contracts.default_contract_provider("API_ACTION_SPECS") == {}
            assert contracts.default_contract_provider("SMS_BACKENDS").choices == []
            with pytest.raises(PackageDisabledError, match="SMS"):
                contracts.default_contract_provider("SMS")()
        assert contracts.default_contract_provider("emit_webhook_event") is implementation

    def test_kernel_provider_contracts_are_never_treated_as_removed(self):
        """内核包恒不可摘：其契约名与未声明名字都不判为被摘除。"""
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            assert contracts.disabled_provider_package("Menu") is None
            assert contracts.disabled_provider_package("NotDeclared") is None
            assert contracts.disabled_provider_package("emit_webhook_event") == "open_platform"

    def test_unconfigured_django_settings_means_nothing_removed(self, monkeypatch):
        """独立运行的门禁脚本 / 插件自测没有 Django settings：没有装配可言，按无摘除处理。"""
        from django.core.exceptions import ImproperlyConfigured

        from common.core.package import availability

        def _unconfigured(module: str) -> None:
            raise ImproperlyConfigured("settings are not configured")

        monkeypatch.setattr(availability, "disabled_package_of_module", _unconfigured)
        assert contracts.disabled_provider_package("emit_webhook_event") is None


@pytest.mark.parametrize(("name", "package"), sorted(_non_kernel_contracts().items()))
def test_empty_implementation_never_imports_removed_package(name: str, package: str, import_spy):
    """表内每个契约名在提供方包被摘除时都能解析，且全程不导入被摘包的任何模块。"""
    spy = import_spy(package)
    with override_settings(PACKAGE_DISABLE=[package]):
        assert getattr(contracts, name) is not None
    assert spy.attempts == [], f"{name} 的空实现导入了被摘包 {package} 的模块"


# ---------------------------------------------------------------- 逐名行为


class TestWebhookEvent:
    def test_events_are_dropped_without_touching_provider(self, monkeypatch, import_spy):
        from open_platform.services import webhook

        def _real_implementation_must_not_run(*args: object, **kwargs: object) -> None:
            raise AssertionError("被摘除的真实实现不应被调用")

        monkeypatch.setattr(webhook, "emit_webhook_event", _real_implementation_must_not_run)
        spy = import_spy("open_platform")
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            assert contracts.emit_webhook_event("security.sensitive_operation", {"path": "/x/"}) is None
        assert spy.attempts == []


class TestOpenPlatformIdentityDelegates:
    def test_grant_hooks_keep_identity_fallback_when_package_removed(self, import_spy):
        """摘包时字段/行级收敛仍走身份域实现，避免模型/动作级仍拦截而字段/行级放行的权限降级。"""
        import identity.services as identity_services

        spy = import_spy("open_platform")
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            assert contracts.apply_grant_fields is identity_services.apply_grant_fields
            assert contracts.apply_grant_row_scope is identity_services.apply_grant_row_scope
        assert spy.attempts == []

    def test_quota_warning_keeps_identity_fallback_when_package_removed(self, import_spy):
        """配额告警由内核认证链触发，摘包不丢站内信告警且不导入被摘包。"""
        import identity.services as identity_services

        spy = import_spy("open_platform")
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            assert contracts.publish_api_quota_warning is identity_services.publish_api_quota_warning
        assert spy.attempts == []


class TestApprovalPassthrough:
    def test_approval_required_view_runs_directly(self, monkeypatch, import_spy):
        """摘除 approval = 不再有审批拦截：命中清单的敏感操作直接执行，不建单、不校验令牌。"""
        import approval.contracts as approval_contracts
        from common.core.approval import ApprovalRequired

        calls: list[str] = []

        def _real_implementation_must_not_run(view: object, request: object) -> None:
            calls.append("real")
            raise AssertionError("被摘除的真实实现不应被调用")

        monkeypatch.setattr(approval_contracts, "process_approval", _real_implementation_must_not_run)
        spy = import_spy("approval")

        class _View:
            @ApprovalRequired()
            def destroy(self, request: object, *args: object, **kwargs: object) -> tuple[str, str]:
                return ("destroyed", request.path)

        request = SimpleNamespace(path="/api/identity/users/1/", method="DELETE", headers={}, query_params={})
        with override_settings(PACKAGE_DISABLE=["approval"]):
            assert contracts.process_approval(_View(), request) is None  # None = 放行
            assert _View().destroy(request) == ("destroyed", request.path)  # 被包装函数原样执行
            assert _View().destroy.__name__ == "destroy"  # functools.wraps 的元数据保持
        assert calls == []
        assert spy.attempts == []


class TestApiActionSpecs:
    def test_consumer_derives_no_ai_actions_from_empty_registry(self):
        """唯一消费方 ``common/swagger/ai_meta.py`` 以 ``.values()`` 迭代：空映射可导入、零派生。"""
        try:
            with override_settings(PACKAGE_DISABLE=["ai"]):
                specs = contracts.API_ACTION_SPECS
                assert isinstance(specs, Mapping) and specs == {}
                assert list(specs.values()) == [] and len(specs) == 0
                reloaded = importlib.reload(ai_meta)  # 重载后 from-import 才拿到摘除态的契约值
                assert reloaded.declared_actions() == {}
                assert reloaded.ai_operation_meta(SimpleNamespace(), "/api/system/users/", "GET") == {}
                assert reloaded.ai_operation_meta(SimpleNamespace(ai_meta={"visible": False}), "/x/", "GET") == {
                    "visible": False
                }
        finally:
            importlib.reload(ai_meta)  # 恢复白名单默认绑定，避免污染其他用例


class TestIntegrationsContracts:
    @pytest.mark.parametrize("name", INTEGRATIONS_EXCEPTIONS)
    def test_sdk_exception_is_never_raised_stand_in(self, name: str):
        """SDK 异常只在 integrations 内抛出：替身与 SDK 类无继承关系，消费方 except 恒不命中。"""
        import integrations.sdk.ai.chat as ai_chat
        import integrations.sdk.im.base as im_base

        sdk_class = {"AiSdkError": ai_chat.AiSdkError, "ImSdkError": im_base.ImSdkError}[name]
        with override_settings(PACKAGE_DISABLE=["integrations"]):
            stand_in = getattr(contracts, name)
        assert stand_in is contracts._ContractAbsentError
        assert issubclass(stand_in, Exception)
        assert not issubclass(stand_in, sdk_class) and not issubclass(sdk_class, stand_in)
        assert not issubclass(PackageDisabledError, stand_in)

    @pytest.mark.parametrize("name", KERNEL_VERIFY_CODE_EXCEPTIONS)
    def test_verify_code_exception_keeps_kernel_identity(self, name: str):
        """三个验证码异常定义在内核且内核照常抛出：契约面必须给出内核类，mfa 的 except 才接得住。"""
        from common.utils import verify_code

        kernel_class = getattr(verify_code, name)
        with override_settings(PACKAGE_DISABLE=["integrations"]):
            assert getattr(contracts, name) is kernel_class
        raised = kernel_class(60) if name == "CodeSendOverRate" else kernel_class()
        with pytest.raises(kernel_class):
            raise raised

    def test_email_mfa_backend_still_maps_kernel_verify_code_errors(self):
        """不依赖 integrations 的邮件验证码链路：摘除后内核异常仍被转成「验证码错误」业务回执。"""
        try:
            with override_settings(PACKAGE_DISABLE=["integrations"]):
                reloaded = importlib.reload(email_backend)  # 重载后 from-import 才拿到摘除态的契约值
                backend = reloaded.EmailBackend(SimpleNamespace(email="alice@example.com"))
                # 缓存里没有验证码 → 内核抛 CodeExpired → 后端转成 (False, 文案)，而不是漏成未处理异常
                assert backend.check_code("000000") == (False, str(reloaded.CodeExpired.default_detail))
        finally:
            importlib.reload(email_backend)  # 恢复白名单默认绑定，避免污染其他用例

    @pytest.mark.parametrize("name", INTEGRATIONS_CLIENTS)
    def test_client_or_factory_raises_package_disabled(self, name: str):
        """没有供应商实现可直通：实例化或调用即抛，消息带契约名与被摘包 id。"""
        with override_settings(PACKAGE_DISABLE=["integrations"]):
            stand_in = getattr(contracts, name)
            with pytest.raises(PackageDisabledError) as exc_info:
                stand_in({"api_key": "x"})
        assert stand_in.__name__ == name  # 类型名即契约名，日志 / 回显可直接定位
        assert name in str(exc_info.value) and "integrations" in str(exc_info.value)

    @pytest.mark.parametrize("name", (*INTEGRATIONS_EXCEPTIONS, *KERNEL_VERIFY_CODE_EXCEPTIONS))
    def test_package_disabled_error_is_not_swallowed_by_sdk_except_branches(self, name: str):
        """消费方既有的 ``except <SDK 异常>`` 分支吞不掉 PackageDisabledError（fail-loud）。"""
        with override_settings(PACKAGE_DISABLE=["integrations"]):
            sdk_error = getattr(contracts, name)
            with pytest.raises(PackageDisabledError):
                try:
                    contracts.SMS()
                except sdk_error as exc:  # pragma: no cover - 被吞掉才会走到这里
                    raise AssertionError(f"PackageDisabledError 被 except {name} 吞掉") from exc

    def test_sms_backends_is_shape_preserving_empty_enum(self):
        from rest_framework import serializers

        from common.base.crypto import get_choices_dict

        with override_settings(PACKAGE_DISABLE=["integrations"]):
            backends = contracts.SMS_BACKENDS
        # 消费方读面：设置页序列化器 choices / 缺省值，视图的白名单与后端列表
        assert backends.choices == []
        assert backends.ALIBABA is None  # 成员访问 = 该供应商不可用；抛 AttributeError 会在 URLConf 装配期拖垮启动
        field = serializers.ChoiceField(choices=backends.choices, default=backends.ALIBABA)
        assert field.required is False and field.default is None
        assert get_choices_dict(backends.choices) == []
        assert frozenset(value for value, _label in backends.choices) == frozenset()
        # 枚举读面：零成员
        assert "alibaba" not in backends and list(backends) == [] and len(backends) == 0
        assert backends.values == []
        with pytest.raises(AttributeError):  # 非成员名的拼写错误不被兜底成 None
            backends.chocies  # noqa: B018

    def test_integrations_inventory_matches_whitelist(self):
        """本文件列出的 14 个 integrations 契约名与白名单逐一对齐（新增契约缝不会被漏测）。"""
        provided = {
            name
            for name, (module, _reason) in contracts._CONTRACT_PROVIDERS.items()
            if module == "integrations.contracts"
        }
        assert provided == {
            *INTEGRATIONS_EXCEPTIONS,
            *INTEGRATIONS_CLIENTS,
            *KERNEL_VERIFY_CODE_EXCEPTIONS,
            "SMS_BACKENDS",
        }
        assert len(provided) == 14


class TestMonitorAndMaskFallbacks:
    def test_disabled_monitor_contracts_fail_loud_without_touching_package(self, import_spy):
        spy = import_spy("ops_monitor")
        with override_settings(PACKAGE_DISABLE=["ops_monitor"]):
            monitor = contracts.Monitor
            with pytest.raises(PackageDisabledError, match="Monitor.*ops_monitor"):
                _ = monitor.objects
            with pytest.raises(PackageDisabledError, match="MonitorSerializer.*ops_monitor"):
                contracts.MonitorSerializer(data={})
        assert spy.attempts == []

    def test_disabled_datamask_returns_empty_mask_rules(self, import_spy):
        spy = import_spy("datamask")
        with override_settings(PACKAGE_DISABLE=["datamask"]):
            assert contracts.get_mask_rules("identity.userinfo") == []
        assert spy.attempts == []


# ---------------------------------------------------------------- 兜底与完整性守护


class TestUnregisteredFallback:
    def test_contract_without_registered_form_fails_loud_on_use(self, monkeypatch):
        """表外名字若其提供方根包被摘除：返回「访问即抛」占位，不静默成 None。"""
        ghost = "GhostCapability"
        monkeypatch.setattr(
            contracts,
            "_CONTRACT_PROVIDERS",
            {**contracts._CONTRACT_PROVIDERS, ghost: ("ghost_pkg.contracts", "守护用例的虚拟缝")},
        )
        try:
            with override_settings(PACKAGE_DISABLE=["ghost_pkg"]):
                placeholder = getattr(contracts, ghost)
            assert isinstance(placeholder, contracts._UnregisteredEmptyImplementation)
            for use in (
                lambda: placeholder.anything,
                lambda: placeholder(),
                lambda: bool(placeholder),
            ):
                with pytest.raises(PackageDisabledError, match="GhostCapability.*ghost_pkg.*未在.*登记"):
                    use()
        finally:
            contracts.__dict__.pop(ghost, None)


class TestEmptyImplementationTableGuard:
    def test_every_non_kernel_contract_has_registered_empty_implementation(self):
        """新增提供方根包不是内核包的契约缝而没定义空实现：在此转红。"""
        missing = sorted(set(_non_kernel_contracts()) - set(contracts._PACKAGE_DISABLED_PROVIDERS))
        assert missing == [], (
            f"契约 {missing} 的提供方不是内核包，必须在 common/contracts.py 的 _PACKAGE_DISABLED_PROVIDERS "
            "逐名登记空实现并注明该形态为何安全"
        )

    def test_table_has_no_stale_or_kernel_entries(self):
        non_kernel = _non_kernel_contracts()
        stale = sorted(set(contracts._PACKAGE_DISABLED_PROVIDERS) - set(non_kernel))
        assert stale == [], (
            f"空实现表条目 {stale} 要么已不在白名单、要么提供方是内核包（恒不可摘）：请删除，避免表与白名单漂移"
        )

    def test_registered_forms_match_current_inventory(self):
        assert set(contracts._PACKAGE_DISABLED_PROVIDERS) == {
            "emit_webhook_event",
            "publish_api_quota_warning",
            "apply_grant_fields",
            "apply_grant_row_scope",
            "process_approval",
            "API_ACTION_SPECS",
            *INTEGRATIONS_EXCEPTIONS,
            *INTEGRATIONS_CLIENTS,
            *KERNEL_VERIFY_CODE_EXCEPTIONS,
            "SMS_BACKENDS",
            "Monitor",
            "MonitorAlert",
            "MonitorSerializer",
            "get_mask_rules",
        }

    def test_every_entry_documents_why_its_form_is_safe(self):
        """每条登记旁必须有一句话说明空实现形态为何安全（表内键行都带行尾注释）。"""
        source = Path(contracts.__file__).read_text(encoding="utf-8")
        block = source.split("_PACKAGE_DISABLED_PROVIDERS: ", 1)[1].split("\n}", 1)[0]
        entries = [line for line in block.splitlines() if line.lstrip().startswith('"')]
        assert len(entries) == len(contracts._PACKAGE_DISABLED_PROVIDERS)
        undocumented = [line.strip().split(":", 1)[0] for line in entries if "  # " not in line]
        assert undocumented == [], f"空实现表条目 {undocumented} 缺少形态安全依据注释"
