# -*- coding: utf-8 -*-
"""xadmin_outbox dispatch --loop 的 SIGTERM / 退出清理测试。

两个层面都走真实 PostgreSQL 与真实信号：
- 进程内：命令安装 SIGTERM 处理函数，当前轮 handler 内给自己发信号；本轮完成后
  立即退出、不等 --interval，恢复原信号处理函数，并仅重置本进程租约的
  processing 行（其他 worker 的行不受影响）。
- 子进程：真实子进程执行同一管理命令，handler 阻塞模拟在途投递；父进程发 SIGTERM
  后当前轮继续完成，随后不进入下一轮也不等待 60 秒间隔。另测空转 sleep 期间
  SIGTERM 立即唤醒退出。
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import connection
from django.utils import timezone

from common.core.events import (
    list_event_outboxes,
    register_event_handler,
    register_event_outbox,
    unregister_event_handler,
)
from devtools.models import DomainEventOutbox
from devtools.services import event_outbox

PROJECT_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _outbox_on(monkeypatch):
    monkeypatch.setenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, "1")
    if event_outbox.enqueue_domain_event not in list_event_outboxes():
        register_event_outbox(event_outbox.enqueue_domain_event)
    yield


def _new_event(name: str, *, status: str = DomainEventOutbox.Status.PENDING, **fields) -> DomainEventOutbox:
    return DomainEventOutbox.objects.create(
        event_id=f"evt-sigterm-{uuid4().hex}",
        name=name,
        version="1",
        source="unit",
        payload={"n": 1},
        status=status,
        **fields,
    )


def _command_output(*args: str):
    from io import StringIO

    from django.core.management import call_command

    out, err = StringIO(), StringIO()
    call_command("xadmin_outbox", *args, stdout=out, stderr=err)
    return out.getvalue(), err.getvalue()


def _readline(stream, timeout: float = 15.0) -> str:
    box: list[str] = []

    def _read() -> None:
        line = stream.readline()
        if line:
            box.append(line)

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    reader.join(timeout)
    if reader.is_alive():
        raise AssertionError(f"等待子进程输出超时（{timeout}s）")
    return box[0] if box else ""


def _wait_file(path: Path, timeout: float, proc: subprocess.Popen) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=5)
            raise AssertionError(f"子进程提前退出 rc={proc.returncode}\nstdout={out}\nstderr={err}")
        if time.monotonic() >= deadline:
            raise AssertionError(f"等待标记文件超时：{path}")
        time.sleep(0.02)


def _subprocess_env() -> dict[str, str]:
    db = connection.settings_dict
    env = os.environ.copy()
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "tests.settings_pg",
            "DB_HOST": str(db["HOST"]),
            "DB_PORT": str(db["PORT"]),
            "DB_USER": str(db["USER"]),
            "DB_PASSWORD": str(db["PASSWORD"]),
            "DB_DATABASE": str(db["NAME"]),
            "XADMIN_EVENT_OUTBOX_ENABLED": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(PROJECT_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""),
        }
    )
    return env


def _child_bootstrap(owner: str, name: str) -> str:
    return (
        "import django\n"
        "django.setup()\n"
        "from common.core.events import register_event_handler\n"
        "from devtools.services import event_outbox\n"
        f"event_outbox.new_lease_owner = lambda: {owner!r}\n"
        f"register_event_handler({name!r}, lambda event: None)\n"
        "from django.core.management import call_command\n"
        "call_command('xadmin_outbox', 'dispatch', '--loop', '--interval', '60', '--limit', '5', '--json')\n"
    )


def _parse_json_lines(stdout: str) -> list[dict]:
    rows = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise AssertionError(f"非 JSON 输出：{line!r}") from exc
    return rows


@pytest.mark.django_db(transaction=True)
def test_inprocess_sigterm_finishes_round_restores_handler_and_releases_own_leases(monkeypatch):
    name = "test.outbox.sigterm.inprocess"
    owner = "sigterm-owner-inproc"
    active = _new_event(name)
    own_left = _new_event(
        "test.outbox.sigterm.ownleft",
        status=DomainEventOutbox.Status.PROCESSING,
        attempts=1,
        epoch=1,
        lease_owner=owner,
    )
    other_left = _new_event(
        "test.outbox.sigterm.otherleft",
        status=DomainEventOutbox.Status.PROCESSING,
        attempts=2,
        epoch=5,
        lease_owner="other-worker",
    )
    now = timezone.now()
    DomainEventOutbox.objects.filter(pk__in=[own_left.pk, other_left.pk]).update(updated_at=now)

    calls: list[str] = []

    def handler(event) -> None:
        calls.append(event.event_id)
        os.kill(os.getpid(), signal.SIGTERM)

    register_event_handler(name, handler)
    monkeypatch.setattr(event_outbox, "new_lease_owner", lambda: owner)
    previous = signal.getsignal(signal.SIGTERM)
    started = time.monotonic()
    try:
        out, err = _command_output("dispatch", "--loop", "--interval", "60", "--limit", "5", "--json")
    finally:
        unregister_event_handler(name, handler)
    elapsed = time.monotonic() - started

    assert elapsed < 10, f"SIGTERM 未打断 interval=60 的等待（耗时 {elapsed:.1f}s）"
    assert signal.getsignal(signal.SIGTERM) is previous
    rows = _parse_json_lines(out)
    assert rows[0]["claimed"] == 1 and rows[0]["delivered"] == 1
    summary = rows[-1]
    assert summary["loop"] is True and summary["stopped"] is True
    assert summary["iterations"] == 1
    assert summary["totals"]["delivered"] == 1
    assert summary["processing_released"] == 1
    assert calls == [active.event_id]

    active.refresh_from_db()
    assert active.status == DomainEventOutbox.Status.DELIVERED
    assert (active.attempts, active.epoch, active.lease_owner) == (1, 1, "")
    own_left.refresh_from_db()
    assert own_left.status == DomainEventOutbox.Status.PENDING
    assert (own_left.attempts, own_left.epoch, own_left.lease_owner) == (1, 2, "")
    assert own_left.next_retry_at is not None
    other_left.refresh_from_db()
    assert other_left.status == DomainEventOutbox.Status.PROCESSING
    assert (other_left.attempts, other_left.epoch, other_left.lease_owner) == (2, 5, "other-worker")
    assert other_left.next_retry_at is None


@pytest.mark.django_db(transaction=True)
def test_subprocess_sigterm_during_handler_delivers_round_then_exits(tmp_path):
    name = "test.outbox.sigterm.child"
    owner = "sigterm-owner-subprocess"
    active = _new_event(name)
    own_left = _new_event(
        "test.outbox.sigterm.subown", status=DomainEventOutbox.Status.PROCESSING, attempts=1, epoch=1, lease_owner=owner
    )
    other_left = _new_event(
        "test.outbox.sigterm.subother",
        status=DomainEventOutbox.Status.PROCESSING,
        attempts=3,
        epoch=7,
        lease_owner="other-worker",
    )
    DomainEventOutbox.objects.filter(pk__in=[own_left.pk, other_left.pk]).update(updated_at=timezone.now())

    started_file = tmp_path / "handler_started"
    release_file = tmp_path / "handler_release"
    completed_file = tmp_path / "handler_completed"
    script = _child_bootstrap(owner, name).replace(
        f"register_event_handler({name!r}, lambda event: None)\n",
        f"from pathlib import Path\n"
        f"import time\n"
        f"def _handler(event):\n"
        f"    Path({str(started_file)!r}).write_text('started', encoding='utf-8')\n"
        f"    deadline = time.monotonic() + 15\n"
        f"    while not Path({str(release_file)!r}).exists():\n"
        f"        if time.monotonic() > deadline:\n"
        f"            raise RuntimeError('handler release timeout')\n"
        f"        time.sleep(0.02)\n"
        f"    Path({str(completed_file)!r}).write_text('completed', encoding='utf-8')\n"
        f"register_event_handler({name!r}, _handler)\n",
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=str(PROJECT_ROOT),
        env=_subprocess_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_file(started_file, 20, proc)
        active.refresh_from_db()
        assert active.status == DomainEventOutbox.Status.PROCESSING
        assert (active.attempts, active.epoch) == (1, 1)
        assert active.lease_owner == owner

        proc.send_signal(signal.SIGTERM)
        time.sleep(0.5)
        assert proc.poll() is None, "SIGTERM 不应中断正在执行的当前轮 handler"
        assert not completed_file.exists()
        active.refresh_from_db()
        assert active.status == DomainEventOutbox.Status.PROCESSING and active.lease_owner == owner

        released_at = time.monotonic()
        release_file.write_text("go", encoding="utf-8")
        out, err = proc.communicate(timeout=15)
        exit_elapsed = time.monotonic() - released_at
        assert proc.returncode == 0, f"rc={proc.returncode}\nstdout={out}\nstderr={err}"
        assert exit_elapsed < 10, f"当前轮结束后未及时退出（{exit_elapsed:.1f}s）"
        assert completed_file.exists()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)

    rows = _parse_json_lines(out)
    assert len(rows) == 2, out
    assert rows[0]["claimed"] == 1 and rows[0]["delivered"] == 1
    summary = rows[1]
    assert summary["ok"] is True and summary["loop"] is True and summary["stopped"] is True
    assert summary["iterations"] == 1
    assert summary["totals"]["delivered"] == 1
    assert summary["processing_released"] == 1

    active.refresh_from_db()
    assert active.status == DomainEventOutbox.Status.DELIVERED
    assert (active.attempts, active.epoch, active.lease_owner) == (1, 1, "")
    own_left.refresh_from_db()
    assert own_left.status == DomainEventOutbox.Status.PENDING
    assert (own_left.attempts, own_left.epoch, own_left.lease_owner) == (1, 2, "")
    assert own_left.next_retry_at is not None
    other_left.refresh_from_db()
    assert other_left.status == DomainEventOutbox.Status.PROCESSING
    assert (other_left.attempts, other_left.epoch, other_left.lease_owner) == (3, 7, "other-worker")


@pytest.mark.django_db(transaction=True)
def test_subprocess_sigterm_interrupts_idle_interval_sleep():
    name = "test.outbox.sigterm.idle"
    owner = "sigterm-owner-idle"
    script = _child_bootstrap(owner, name)
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=str(PROJECT_ROOT),
        env=_subprocess_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        first_line = _readline(proc.stdout, timeout=20)
        if not first_line:
            proc.wait(timeout=10)
            out, err = proc.communicate(timeout=5)
            raise AssertionError(f"子进程未输出首轮 stats：rc={proc.returncode}\nstdout={out}\nstderr={err}")
        first = json.loads(first_line)
        assert first["claimed"] == 0 and first["disabled"] is False
        sent_at = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=10)
        elapsed = time.monotonic() - sent_at
        assert proc.returncode == 0, f"rc={proc.returncode}\nstdout={out}\nstderr={err}"
        assert elapsed < 8, f"SIGTERM 未打断 --interval 60 的等待（{elapsed:.1f}s）"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()

    rows = _parse_json_lines(out)
    summary = rows[-1]
    assert summary["loop"] is True and summary["stopped"] is True
    assert summary["iterations"] == 1
    assert summary["totals"] == {"claimed": 0, "delivered": 0, "failed": 0, "dead": 0}
    assert summary["processing_released"] == 0
