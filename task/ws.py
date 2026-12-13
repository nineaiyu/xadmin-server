#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""任务执行日志 WebSocket 增量推送。

前端连接 ws/tasks/log/<execution pk> 后，服务端从 0 增量推送该执行的 celery
日志文件内容；CeleryThreadTaskFileHandler 在任务收尾时把 CELERY_LOG_MAGIC_MARK
追加为文件最后 5 字节（logger.handle_task_end），读到即代表输出完成：
- 鉴权复用 asgi 的 Cookie 认证中间件（scope['user']），未登录 4401 拒绝；
- 日志含导出参数等敏感信息，仅记录创建者或超管可读（4403），与 HTTP log/download
  的归属过滤同口径（ExportRecord/TaskExecution 共用 task_id 命名空间，按 creator 判定）；
- 文件未落盘时与 HTTP log action 同语义：执行已结束即 finished，否则持续等待；
- 读文件循环采用 message/notify.py 既有 tail 模式（aiofiles + asyncio.sleep），
  但必须以独立 task 运行（connect 内阻塞会导致 disconnect 事件永远排队）；
- 空转退避：长任务无新输出时轮询间隔指数放大（封顶 PUSH_INTERVAL_MAX），
  避免每秒空帧 + 每秒读文件/查执行表；一旦有新输出立即回到基础间隔。
"""

import asyncio
import os
from contextlib import suppress
from typing import Any

import aiofiles
from channels.db import database_sync_to_async

from common.celery.utils import CELERY_LOG_MAGIC_MARK, get_celery_task_log_path
from common.utils import get_logger
from message.ws.base import AsyncJsonWebsocket
from message.ws.protocol import MessageAction
from task.models.task import TaskExecution

logger = get_logger(__name__)

LOG_READ_CHUNK = 64 * 1024
PUSH_INTERVAL = 1
# 空转退避上限（秒）：到达后按固定间隔轮询，直到出现新输出或终态
PUSH_INTERVAL_MAX = 15


def next_push_interval(current: float, has_new_content: bool) -> float:
    """下一次轮询间隔：本轮有新输出立即回基础间隔，空转则指数退避封顶。"""
    if has_new_content:
        return PUSH_INTERVAL
    return min(current * 2, PUSH_INTERVAL_MAX)


def can_read_task_log(user: Any, pk: Any) -> bool:
    """日志读取权限（同步，供 connect 线程化调用与单测）：超管或记录创建者。

    菜单权限点只决定「能进入下载中心」，不能放大到读取他人记录；导出 / 导入 /
    执行记录三处按 creator 收敛（导入记录在 eager/无请求上下文下可能没有对应的
    TaskExecution creator，必须直接回退 ImportRecord）。
    """
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    from task.models.export import ExportRecord
    from task.models.import_ import ImportRecord

    creator_id = ExportRecord.objects.filter(pk=pk).values_list("creator_id", flat=True).first()
    if creator_id is None:
        creator_id = ImportRecord.objects.filter(pk=pk).values_list("creator_id", flat=True).first()
    if creator_id is None:
        creator_id = TaskExecution.objects.filter(pk=pk).values_list("creator_id", flat=True).first()
    return creator_id is not None and creator_id == user.pk


@database_sync_to_async  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def _execution_finished(pk: Any) -> Any:
    """执行是否已有终态时间（文件缺失或无结束标记时判断是否还需等待）。"""
    finished = TaskExecution.objects.filter(pk=pk).values_list("date_finished", flat=True).first()
    return finished is not None


async def _tail_has_mark(path: Any) -> Any:
    """日志文件最后 5 字节是否为结束标记。"""
    size = os.path.getsize(path)
    if size < len(CELERY_LOG_MAGIC_MARK):
        return False
    async with aiofiles.open(path, "rb") as fp:
        await fp.seek(size - len(CELERY_LOG_MAGIC_MARK))
        return await fp.read(len(CELERY_LOG_MAGIC_MARK)) == CELERY_LOG_MAGIC_MARK


class TaskLogNotify(AsyncJsonWebsocket):
    """一条连接只服务一条执行记录：从 0 增量推送到输出完成。"""

    pk = ""
    offset = 0  # 已推送到的文件字节偏移
    disconnected = False

    async def connect(self) -> None:
        self.user = self.scope["user"]
        if not self.is_authenticated():
            await self.reject(4401)
            return
        self.pk = self.scope["url_route"]["kwargs"]["pk"]
        if not await database_sync_to_async(can_read_task_log)(self.user, self.pk):
            await self.reject(4403)
            return
        self.offset = 0
        self.disconnected = False
        await self.accept()
        # 保存引用：事件循环只弱引用任务，GC 可能中断推送且无日志
        self._push_task = asyncio.create_task(self.push_log_loop())

    async def disconnect(self, close_code: Any) -> None:
        self.disconnected = True
        task = getattr(self, "_push_task", None)
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def ping(self, event: Any) -> None:
        """任务日志连接不属于消息层分组（无 group_name），心跳无需登记，
        静默忽略即可；沿用基类实现会因缺少 group_name 抛 AttributeError 断连。"""

    async def push_tick(self, path: Any, interval: Any) -> Any:
        """执行一次推送并计算下一次轮询间隔，返回 (finished, next_interval)。"""
        offset_before = self.offset
        finished = await self.push_once(path)
        return finished, next_push_interval(interval, self.offset > offset_before)

    async def push_log_loop(self) -> None:
        path = get_celery_task_log_path(str(self.pk))
        interval = PUSH_INTERVAL
        try:
            while not self.disconnected:
                finished, interval = await self.push_tick(path, interval)
                if finished:
                    break
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 推送循环异常只记录，连接照常关闭
            logger.exception("TaskLog push failed: %s", self.pk)
        finally:
            if not self.disconnected:
                await self.close()

    async def push_once(self, path: Any) -> Any:
        """推送一次增量，返回 True 表示输出已完成、循环可结束。"""
        size = os.path.getsize(path) if os.path.exists(path) else 0
        if self.offset < size:
            async with aiofiles.open(path, "rb") as fp:
                await fp.seek(self.offset)
                chunk = await fp.read(LOG_READ_CHUNK)
            self.offset += len(chunk)
            content = chunk.replace(CELERY_LOG_MAGIC_MARK, b"").decode("utf-8", errors="replace")
            finished = self.offset >= size and await _tail_has_mark(path)
            await self.send_base_json(
                MessageAction.TASK_LOG.value,
                {
                    "offset": self.offset,
                    "content": content,
                    "finished": finished,
                },
            )
            return finished
        # 已读到文件尾（或文件尚未创建）
        finished = await _tail_has_mark(path) if size else False
        if not finished:
            finished = await _execution_finished(self.pk)
        await self.send_base_json(
            MessageAction.TASK_LOG.value,
            {
                "offset": self.offset,
                "content": "",
                "finished": finished,
            },
        )
        return finished
