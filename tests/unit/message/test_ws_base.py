# -*- coding: utf-8 -*-
"""内核 WS 基类与 SDK 导出守护：``reject()`` 先 accept 再 close、身份判定与公开面恒等。"""

from __future__ import annotations

from types import SimpleNamespace

from asgiref.sync import async_to_sync


def test_kernel_ws_base_reject_accepts_then_closes_with_code():
    from common.core.ws.base import AsyncJsonWebsocket

    class Recorder(AsyncJsonWebsocket):
        def __init__(self):
            self.scope = {}
            self.calls = []

        async def accept(self):
            self.calls.append(("accept",))

        async def close(self, code=None, reason=None):
            self.calls.append(("close", code, reason))

    consumer = Recorder()
    async_to_sync(consumer.reject)(4401)
    assert consumer.calls == [("accept",), ("close", 4401, None)]

    consumer.calls.clear()
    async_to_sync(consumer.reject)(4403, "forbidden")
    assert consumer.calls == [("accept",), ("close", 4403, "forbidden")]


def test_kernel_ws_base_is_authenticated_checks_real_flag():
    from common.core.ws.base import AsyncJsonWebsocket

    consumer = AsyncJsonWebsocket()
    consumer.scope = {"user": SimpleNamespace(is_authenticated=False)}
    assert consumer.is_authenticated() is False
    consumer.scope = {"user": SimpleNamespace(is_authenticated=True)}
    assert consumer.is_authenticated() is True
    consumer.scope = {}
    assert consumer.is_authenticated() is False


def test_ws_base_exported_from_sdk_and_message_reexport():
    from xadmin.sdk import AsyncJsonWebsocket as xadmin_base

    from common.core.ws.base import AsyncJsonWebsocket as kernel_base
    from common.plugin_sdk import AsyncJsonWebsocket as sdk_base
    from message.ws.base import AsyncJsonWebsocket as message_base

    assert sdk_base is kernel_base
    assert xadmin_base is kernel_base
    assert issubclass(message_base, kernel_base)
    assert hasattr(message_base, "reject")
