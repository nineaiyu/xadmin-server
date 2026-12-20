# -*- coding: utf-8 -*-
"""message / dataset 可摘除装配守护：内核侧解耦、摘除态降级与默认装配零回归。

覆盖四类耦合点：
1. 在线态 / 会话登出 / WS 通用帧能力下沉 common（message 与内核再导出同一对象），
   摘 message 时内核在线能力与监控 / 任务日志 WS 通道不触达 message 包；
2. 摘 dataset 时周期报表任务不注册、审计影响面与任务中心重跑降级、AI NL 查数入口可读拒绝；
3. 摘 approval 时动态表单 ready 钩子不注册审批回写（按既有无处理器路径降级）；
4. 默认 ``PACKAGE_DISABLE=[]`` 行为与对象同源不回归。
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.utils.translation import gettext as _

REPO_ROOT = Path(__file__).resolve().parents[3]
DATASET_UNAVAILABLE = "Dataset capability is unavailable"


class _FakeChannelLayer:
    """最小 channel layer 替身：在线查询 / 推送 / 退组调用均记录在内存。"""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []
        self.discarded: list[tuple[str, str]] = []

    async def get_online_user_pks(self):
        return [11, 12]

    async def get_layers_for_groups(self, groups):
        return {group: ["chan-a"] if group.endswith("_11") else ["chan-b"] for group in groups}

    async def get_layers(self, group):
        return ["chan-a"]

    async def get_groups(self):
        return ["websocket_group_11"]

    async def send(self, channel_name, message):
        self.sent.append((channel_name, message))

    async def group_send(self, group, message):
        self.sent.append((group, message))

    async def group_discard(self, group, channel):
        self.discarded.append((group, channel))


def _clear_online_snapshots() -> None:
    from common.core.ws import presence

    cache.delete(presence.ONLINE_INFO_CACHE_KEY)
    cache.delete(presence.ONLINE_LAYERS_CACHE_KEY)


class TestKernelReexports:
    def test_online_capabilities_are_same_objects_across_kernel_and_message(self):
        """在线态能力实现归属内核：message 契约 / 服务 / 工具均为同源再导出。"""
        import audit.serializers.log as audit_log
        import identity.serializers.user as identity_user
        import identity.views.admin.online as identity_online
        import notifications.message as notifications_message
        from common.core.ws import presence
        from message import contracts as message_contracts
        from message import services as message_services
        from message.ws import utils as message_utils

        for name in (
            "batch_send_logout_msg",
            "get_online_info",
            "get_online_users",
            "get_online_users_layers",
            "push_messages",
            "send_logout_msg",
        ):
            target = getattr(presence, name)
            assert getattr(message_utils, name) is target, name
            assert getattr(message_services, name) is target, name
        for name in ("batch_send_logout_msg", "get_online_info", "get_online_users_layers", "send_logout_msg"):
            assert getattr(message_contracts, name) is getattr(presence, name), name

        assert audit_log.get_online_users_layers is presence.get_online_users_layers
        assert identity_user.get_online_users_layers is presence.get_online_users_layers
        assert identity_online.get_online_info is presence.get_online_info
        assert identity_online.send_logout_msg is presence.send_logout_msg
        assert notifications_message.get_online_users is presence.get_online_users

    def test_kernel_ws_base_and_actions_are_shared_by_system_and_task(self):
        """监控 / 任务日志消费者直接继承内核 WS 基类与内核动作枚举。"""
        import dataset.ws_dashboard as ws_dashboard
        import dataset.ws_screen as ws_screen
        import system.ws_monitor as ws_monitor
        import task.ws as task_ws
        from common.core.ws import base as kernel_base
        from common.core.ws import protocol as kernel_protocol

        for module in (ws_monitor, task_ws, ws_screen, ws_dashboard):
            assert module.AsyncJsonWebsocket is kernel_base.AsyncJsonWebsocket
        assert ws_monitor.CoreAction is kernel_protocol.CoreAction
        assert task_ws.CoreAction is kernel_protocol.CoreAction
        assert issubclass(ws_monitor.MonitorNotify, kernel_base.AsyncJsonWebsocket)
        assert issubclass(task_ws.TaskLogNotify, kernel_base.AsyncJsonWebsocket)

    def test_dataset_ws_does_not_depend_on_message_protocol(self):
        """dataset WS 使用自身动作枚举，摘 message 时大屏 / 仪表盘模块仍可导入。"""
        import dataset.ws_dashboard as ws_dashboard
        import dataset.ws_screen as ws_screen
        from dataset.ws_protocol import DatasetAction

        assert ws_screen.DatasetAction is DatasetAction
        assert ws_dashboard.DatasetAction is DatasetAction
        assert DatasetAction.SCREEN_COMMAND.value == "screen_command"
        assert DatasetAction.DASHBOARD_DATA.value == "dashboard_data"


class TestMessageDisabled:
    def test_online_and_logout_functions_work_without_message_package(self, monkeypatch):
        from common.core.ws import presence

        layer = _FakeChannelLayer()
        monkeypatch.setattr(presence, "channel_layer", layer)
        _clear_online_snapshots()
        try:
            with override_settings(PACKAGE_DISABLE=["message"]):
                pks, sockets = presence.get_online_info()
                assert pks == [11, 12]
                assert sockets == ["chan-a", "chan-b"]
                assert presence.get_online_users() == [11, 12]
                assert presence.get_online_users_layers([11]) == {11: ["chan-a"]}
                assert presence.send_logout_msg(11, ["chan-a"]) is True
                assert presence.batch_send_logout_msg({11: ["chan-a"]}) is None
        finally:
            _clear_online_snapshots()
        assert layer.discarded == [("websocket_group_11", "chan-a"), ("websocket_group_11", "chan-a")]
        assert any(message["data"] == {"message_type": "logout"} for _target, message in layer.sent)

    def test_monitor_and_task_ws_connect_rejection_still_works(self):
        """WS 监控通道鉴权拒绝路径只依赖内核基类（message 摘除不影响）。"""
        import asyncio

        from common.core.ws.base import AsyncJsonWebsocket
        from system.ws_monitor import MonitorNotify

        class FakeConsumer:
            def __init__(self):
                self.scope = {"user": None}
                self.closed = None
                self.accepted = False

            async def accept(self):
                self.accepted = True

            async def close(self, code=None, reason=None):
                self.closed = code

            is_authenticated = AsyncJsonWebsocket.is_authenticated
            reject = AsyncJsonWebsocket.reject
            connect = MonitorNotify.connect

        consumer = FakeConsumer()
        asyncio.run(MonitorNotify.connect(consumer))
        assert consumer.accepted is True
        assert consumer.closed == 4401

    def test_ws_message_channel_owned_by_identity_not_message_package(self):
        """ws/message 是内核全局通知/会话通道：实现与路由归属 identity，摘 message 后仍在。"""
        import identity.routing
        import message.routing
        from identity.ws.notify import MessageNotify as IdentityNotify
        from message.ws.notify import MessageNotify as CompatNotify

        def _patterns(module):
            out = []
            for item in module.urlpatterns:
                regex = getattr(item.pattern, "regex", None) or item.pattern
                out.append(getattr(regex, "pattern", str(regex)))
            return out

        identity_patterns = _patterns(identity.routing)
        message_patterns = _patterns(message.routing)
        assert any("ws/message/" in pattern for pattern in identity_patterns)
        assert not any("ws/message/" in pattern for pattern in message_patterns)
        assert not any("ws/chat/" in pattern for pattern in identity_patterns)
        assert any("ws/chat/" in pattern for pattern in message_patterns)
        assert CompatNotify is IdentityNotify

    def test_ws_message_route_survives_when_message_package_disabled(self):
        """独立进程验证：摘 message 包时 ws/message 路由仍由 identity 收集，ws/chat 消失。"""
        script = (
            "import os;"
            "os.environ.setdefault('DJANGO_SETTINGS_MODULE','tests.settings_real');"
            "os.environ['XADMIN_PROCESS_ROLE']='cli';"
            "import django;django.setup();"
            "from django.apps import apps;"
            "assert not any(cfg.label=='message' for cfg in apps.get_app_configs());"
            "from common.core.url_inventory import collect_app_ws_urls;"
            "patterns=[str(getattr(getattr(item.pattern,'regex',item.pattern),'pattern',item.pattern)) "
            "for item in collect_app_ws_urls()];"
            "assert any('ws/message/' in p for p in patterns), patterns;"
            "assert not any('ws/chat/' in p for p in patterns), patterns;"
            "print('ok')"
        )
        env = {
            **os.environ,
            "PACKAGE_DISABLE": "message",
            "XADMIN_TEST_XADMIN_APPS": "",
            "XADMIN_PROCESS_ROLE": "cli",
            "DJANGO_SETTINGS_MODULE": "tests.settings_real",
        }
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr[-2000:]
        assert proc.stdout.strip().splitlines()[-1] == "ok"


class TestDatasetDisabled:
    def test_report_periodic_task_not_registered_when_dataset_removed(self):
        """独立进程验证：摘 dataset 时 system.tasks 不导入报表任务模块（不注册周期任务）。"""
        script = (
            "import os;"
            "os.environ.setdefault('DJANGO_SETTINGS_MODULE','tests.settings_real');"
            "os.environ['XADMIN_PROCESS_ROLE']='cli';"
            "import django;django.setup();"
            "import system.tasks as tasks_mod;"
            "assert not hasattr(tasks_mod, '_dispatch_scheduled_reports');"
            "from server.celery import app;"
            "assert 'dataset.analysis_tasks.dispatch_scheduled_reports' not in app.tasks;"
            "print('ok')"
        )
        env = {
            **os.environ,
            "PACKAGE_DISABLE": "dataset",
            "XADMIN_TEST_XADMIN_APPS": "",
            "XADMIN_PROCESS_ROLE": "cli",
            "DJANGO_SETTINGS_MODULE": "tests.settings_real",
        }
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr[-2000:]
        assert proc.stdout.strip().splitlines()[-1] == "ok"

    def test_audit_impact_degrades_without_touching_dataset_models(self):
        from audit.utils import impact

        class _Children:
            def count(self) -> int:
                return 2

        obj = SimpleNamespace(code="gender", parent_id=None, children=_Children())
        with override_settings(PACKAGE_DISABLE=["dataset"]):
            checks = impact._impact_datadict(obj)
            assert [(item.key, item.count) for item in checks] == [
                ("dict_children", 2),
                ("dict_form_refs", 0),
            ]
            assert impact._impact_dataset(SimpleNamespace(pk="x")) == []
            assert impact._impact_dashboard(SimpleNamespace(pk="x")) == []

    def test_task_center_report_rerun_returns_readable_degradation(self):
        from task.utils import task_center_unified

        record = SimpleNamespace(params={"report_id": "report-1"}, name="r")
        with override_settings(PACKAGE_DISABLE=["dataset"]):
            result = task_center_unified._rerun_report(record, user=None)
        assert result["ok"] is False
        assert result["detail"] == str(_(DATASET_UNAVAILABLE))

    def test_ai_nl_query_gates_and_validation_degrade_without_dataset(self):
        from ai.services.nl_query import nl_query as nlq
        from ai.services.nl_query import orchestrator

        with override_settings(PACKAGE_DISABLE=["dataset"]):
            detail, datasets = orchestrator.interpret_gate(None, "列出所有用户")
            assert (detail, datasets) == (str(_(DATASET_UNAVAILABLE)), [])
            assert orchestrator.run_gate() == str(_(DATASET_UNAVAILABLE))
            assert nlq.visible_datasets(None) == []
            with pytest.raises(ValidationError) as exc_info:
                nlq.validate_dsl({"dataset": "x"}, None)
            assert exc_info.value.messages == [str(_(DATASET_UNAVAILABLE))]


class TestApprovalDisabled:
    def test_dataset_ready_skips_approval_handlers_when_approval_disabled(self, monkeypatch):
        """approval 摘除时动态表单不注册审批回写（按既有无处理器路径降级）。"""
        from django.apps import apps

        import dataset.utils.dform_flow as dform_flow

        calls: list[bool] = []
        monkeypatch.setattr(dform_flow, "register_approval_handlers", lambda: calls.append(True))
        config = apps.get_app_config("dataset")

        with override_settings(PACKAGE_DISABLE=["approval"]):
            config.ready()
        assert calls == []

        with override_settings(PACKAGE_DISABLE=[]):
            config.ready()
        assert calls == [True]


class TestDefaultAssembly:
    def test_default_config_keeps_dataset_gates_and_packages_enabled(self):
        from ai.services.nl_query import nl_query as nlq
        from common.core.package.availability import is_package_enabled

        with override_settings(PACKAGE_DISABLE=[]):
            assert is_package_enabled("message") is True
            assert is_package_enabled("dataset") is True
            # 数据集合规校验走原有错误文案（未进入摘除降级分支）
            with pytest.raises(ValidationError) as exc_info:
                nlq.validate_dsl({}, None)
            assert exc_info.value.messages == [str(_("Invalid NL query DSL"))]
