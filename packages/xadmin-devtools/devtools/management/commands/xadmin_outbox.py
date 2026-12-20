#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""领域事件出箱运维命令：``xadmin_outbox <list|dispatch|dead-letters|replay|purge>``.

用法::

    python manage.py xadmin_outbox list --status pending --limit 50 --json
    python manage.py xadmin_outbox dispatch --limit 100 --json
    python manage.py xadmin_outbox dispatch --loop --interval 5 --limit 100
    python manage.py xadmin_outbox dispatch --loop --interval 5 --json
    python manage.py xadmin_outbox dead-letters --limit 100 --json
    python manage.py xadmin_outbox replay <event_id> --json
    python manage.py xadmin_outbox purge [--older-than-days N] [--json]

``--json`` 时 stdout 只输出一个 JSON 文档，诊断错误走 stderr（退出码 1）；
``dispatch --loop --json`` 每轮输出一行 JSON，收到 SIGINT / Ctrl-C 后干净退出。
``purge`` 只清理超过保留期的 ``delivered`` 行（``--older-than-days`` 缺省读
``XADMIN_EVENT_OUTBOX_RETENTION_DAYS``，默认 7 天）；``dead`` 行按设计保留、``pending`` 行不由它清理。
"""

from __future__ import annotations

import json
import signal
import threading
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from devtools.services import event_outbox as outbox

_STATUS_CHOICES = ("pending", "processing", "delivered", "dead")
_ACTIONS = ("list", "dispatch", "dead-letters", "replay", "purge")
_TOTAL_KEYS = ("claimed", "delivered", "failed", "dead")


def _wait_for_stop(stop_event: threading.Event, seconds: float) -> bool:
    """等待至下一轮；SIGTERM 置位后立即唤醒（返回 True 表示已请求停止）。"""

    if seconds <= 0:
        return stop_event.is_set()
    return bool(stop_event.wait(seconds))


class Command(BaseCommand):
    help = "领域事件出箱运维：list / dispatch / dead-letters / replay / purge"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("action", choices=_ACTIONS, help="子动作")
        parser.add_argument("event_id", nargs="?", default="", help="replay 目标事件 ID")
        parser.add_argument("--status", choices=_STATUS_CHOICES, default=None, help="list 状态过滤")
        parser.add_argument("--limit", type=int, default=100, help="返回 / 投递条数上限")
        parser.add_argument("--json", action="store_true", dest="json", help="stdout 输出单个 JSON")
        parser.add_argument("--loop", action="store_true", help="dispatch 循环模式（按 --interval 持续投递）")
        parser.add_argument("--interval", type=float, default=5.0, help="dispatch 循环间隔秒数（默认 5）")
        parser.add_argument(
            "--older-than-days",
            type=int,
            default=None,
            dest="older_than_days",
            help="purge：已投递行保留天数（默认读 XADMIN_EVENT_OUTBOX_RETENTION_DAYS，未设置则 7 天）",
        )

    def _write(self, payload: dict[str, Any], lines: list[str], *, as_json: bool) -> None:
        if as_json:
            self.stdout.write(json.dumps(payload, ensure_ascii=False, default=str))
            return
        for line in lines:
            self.stdout.write(line)

    def _render_rows(self, payload: dict[str, Any]) -> list[str]:
        items = payload.get("items", [])
        if not items:
            return ["(empty)"]
        lines: list[str] = []
        for item in items:
            suffix = f"  error={str(item['last_error'])[:120]}" if item.get("last_error") else ""
            lines.append(
                f"{item['event_id']}  {item['status']}  {item['name']}  "
                f"attempts={item['attempts']}/{item['max_attempts']}{suffix}"
            )
        return lines

    def _handle_replay(self, event_id: str, *, as_json: bool) -> None:
        if not event_id:
            message = "缺少 event_id"
            self._write({"ok": False, "error": message}, [message], as_json=as_json)
            raise CommandError(message)
        replayed = outbox.replay_dead_letter(event_id)
        if not replayed:
            message = "死信不存在或状态不是 dead"
            payload: dict[str, Any] = {"ok": False, "event_id": event_id, "replayed": False, "error": message}
            self._write(payload, [message], as_json=as_json)
            raise CommandError(message)
        payload = {"ok": True, "event_id": event_id, "replayed": True}
        self._write(payload, [f"replayed: {event_id}"], as_json=as_json)

    def _handle_purge(self, older_than_days: int | None, *, as_json: bool) -> None:
        """清理超过保留期的 ``delivered`` 行；``--older-than-days`` 缺省读保留期配置."""

        from devtools.services.event_outbox_config import event_outbox_retention_days

        days = event_outbox_retention_days() if older_than_days is None else max(int(older_than_days), 0)
        purged = outbox.purge_delivered_outbox(days)
        payload = {"ok": True, "action": "purge", "purged": purged, "older_than_days": days}
        self._write(payload, [f"purged={purged} older_than_days={days}"], as_json=as_json)

    def _handle_dispatch(self, limit: int, *, as_json: bool) -> None:
        stats = outbox.dispatch_outbox(limit=limit)
        lines = [
            f"claimed={stats['claimed']} delivered={stats['delivered']} failed={stats['failed']} dead={stats['dead']}"
        ]
        if stats.get("disabled"):
            lines.append("事件出箱已关闭（XADMIN_EVENT_OUTBOX_ENABLED=0）")
        self._write(stats, lines, as_json=as_json)
        if not stats.get("ok"):
            raise CommandError("领域事件出箱分派失败")

    def _flush(self) -> None:
        flush = getattr(self.stdout, "flush", None)
        if callable(flush):
            flush()

    def _install_sigterm_handler(self, stop_event: threading.Event) -> tuple[Any, bool]:
        if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "SIGTERM"):
            return None, False

        def _request_stop(_signum: int, _frame: Any) -> None:
            stop_event.set()

        try:
            return signal.signal(signal.SIGTERM, _request_stop), True
        except (ValueError, OSError):
            return None, False

    def _release_interrupted_leases(self, owner: str) -> int:
        try:
            return int(outbox.release_processing_leases(owner) or 0)
        except Exception as exc:  # noqa: BLE001 退出清理失败不覆盖原始退出语义
            self.stderr.write(f"清理 processing 行失败：{type(exc).__name__}: {exc}")
            return 0

    def _handle_dispatch_loop(self, limit: int, interval: float, *, as_json: bool) -> None:
        """循环投递（独立调度，不依赖 web watcher）；SIGTERM / SIGINT 结束本轮后退出。"""

        iterations = 0
        stopped = False
        released = 0
        totals = dict.fromkeys(_TOTAL_KEYS, 0)
        sleep_seconds = max(float(interval), 0.0)
        stop_event = threading.Event()
        previous_sigterm, sigterm_installed = self._install_sigterm_handler(stop_event)
        owner = outbox.new_lease_owner()
        try:
            while True:
                if stop_event.is_set():
                    stopped = True
                    break
                stats = outbox.dispatch_outbox(limit=limit, owner=owner)
                iterations += 1
                for key in _TOTAL_KEYS:
                    totals[key] += int(stats.get(key, 0) or 0)
                if as_json:
                    self.stdout.write(json.dumps(stats, ensure_ascii=False, default=str))
                else:
                    line = (
                        f"[{iterations}] claimed={stats.get('claimed', 0)} delivered={stats.get('delivered', 0)} "
                        f"failed={stats.get('failed', 0)} dead={stats.get('dead', 0)}"
                    )
                    if stats.get("disabled"):
                        line += "（事件出箱已关闭）"
                    self.stdout.write(line)
                self._flush()
                if stats.get("disabled"):
                    break
                if _wait_for_stop(stop_event, sleep_seconds):
                    stopped = True
                    break
        except KeyboardInterrupt:
            stopped = True
        finally:
            if sigterm_installed:
                signal.signal(signal.SIGTERM, previous_sigterm)
            released = self._release_interrupted_leases(owner)
        summary = {
            "ok": True,
            "loop": True,
            "iterations": iterations,
            "stopped": stopped,
            "interval": sleep_seconds,
            "totals": totals,
            "processing_released": released,
        }
        if as_json:
            self.stdout.write(json.dumps(summary, ensure_ascii=False, default=str))
        else:
            self.stdout.write(
                f"loop stopped: iterations={iterations} claimed={totals['claimed']} "
                f"delivered={totals['delivered']} failed={totals['failed']} dead={totals['dead']}"
            )
        self._flush()

    def handle(self, *args: Any, **options: Any) -> None:
        action = options["action"]
        as_json = bool(options.get("json"))
        limit = max(int(options.get("limit") or 100), 0)
        event_id = str(options.get("event_id") or "").strip()
        try:
            if action == "list":
                items = outbox.list_outbox(status=options.get("status"), limit=limit)
                payload = {"ok": True, "items": items, "count": len(items)}
                self._write(payload, self._render_rows(payload), as_json=as_json)
                return
            if action == "dead-letters":
                items = outbox.list_dead_letters(limit=limit)
                payload = {"ok": True, "items": items, "count": len(items)}
                self._write(payload, self._render_rows(payload), as_json=as_json)
                return
            if action == "dispatch":
                if options.get("loop"):
                    self._handle_dispatch_loop(limit, float(options.get("interval") or 5.0), as_json=as_json)
                else:
                    self._handle_dispatch(limit, as_json=as_json)
                return
            if action == "replay":
                self._handle_replay(event_id, as_json=as_json)
                return
            if action == "purge":
                self._handle_purge(options.get("older_than_days"), as_json=as_json)
                return
        except CommandError:
            raise
        except Exception as exc:  # noqa: BLE001 命令边界：结构化错误并转为命令失败退出码
            message = f"{type(exc).__name__}: {exc}"
            self._write({"ok": False, "error": message}, [message], as_json=as_json)
            raise CommandError(message) from exc
