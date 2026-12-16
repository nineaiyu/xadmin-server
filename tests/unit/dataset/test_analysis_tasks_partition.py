# -*- coding: utf-8 -*-
"""analysis_tasks 按职责拆分后的导入面与任务名守护。

拆分把「到期判定 / 派发占位 / 派发辅助」移入 ``dataset.services.report_dispatch``、
把「大屏 / 仪表盘推送扫描」移入 ``dataset.services.screen_push``；celery 任务入口
（任务名即 beat 周期任务注册名）留在 ``dataset.analysis_tasks``。本用例锁定：

- 旧路径可导入：拆分前模块级名字仍能 ``from dataset.analysis_tasks import ...``；
- 公共名字集合不变：``__all__`` 逐项快照，新增 / 删除都必须同步改这里；
- 新模块存在且实现归位（``__module__`` 指向新模块）；
- celery 任务名与 beat 注册名不变（改了会让库里已注册的周期任务失效）；
- 全仓无陈旧 import：任何 ``from dataset.analysis_tasks import X`` 的 X 必须仍可取到。
"""

import ast
import os
from collections.abc import Iterator
from pathlib import Path

import dataset.analysis_tasks as analysis_tasks

MODULE = "dataset.analysis_tasks"
REPO_ROOT = Path(__file__).resolve().parents[3]

#: 拆分前 ``dataset.analysis_tasks`` 的模块级名字快照（下划线名亦在导入面内）
LEGACY_NAMES = (
    "REPORT_DISPATCH_CLAIM_TTL",
    "REPORT_SCAN_FIELDS",
    "_deliver_email",
    "_deliver_im",
    "_dispatch_report",
    "_group_has_viewers",
    "_last_cron_hit",
    "_parse_send_time",
    "_precreate_record",
    "_render_workbook",
    "_run_scheduled_report",
    "_three_tier_due_at",
    "claim_report_dispatch",
    "dispatch_cron_reports",
    "dispatch_scheduled_reports",
    "last_due_at",
    "logger",
    "push_dashboard_data",
    "push_screen_data",
    "release_report_dispatch",
    "report_dispatch_claim_key",
    "report_due",
    "report_notify_channels",
    "run_scheduled_report",
    "schedule_report_run",
)

#: ``__all__`` 未登记的仅模块内部使用名（logger 与执行体内层函数）
INTERNAL_NAMES = frozenset({"logger", "_run_scheduled_report"})

#: 判定 / 占位 / 派发辅助的新归属
DISPATCH_IMPLEMENTATIONS = (
    "report_due",
    "last_due_at",
    "_last_cron_hit",
    "_parse_send_time",
    "_three_tier_due_at",
    "_precreate_record",
    "report_dispatch_claim_key",
    "claim_report_dispatch",
    "release_report_dispatch",
    "_dispatch_report",
)

#: celery 任务名 == beat 周期任务注册名：必须保持 ``dataset.analysis_tasks.<name>``
TASK_NAMES = (
    "dispatch_scheduled_reports",
    "dispatch_cron_reports",
    "run_scheduled_report",
    "schedule_report_run",
    "push_screen_data",
    "push_dashboard_data",
)

#: beat 周期任务（另有 crontab / interval 由注册表守护，此处只锁定任务名）
PERIOD_TASKS = (
    "dispatch_scheduled_reports",
    "dispatch_cron_reports",
    "push_screen_data",
    "push_dashboard_data",
)

SKIP_DIRS = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
        "data",
        "dist",
        "media",
        "node_modules",
        "test-reports",
    }
)


def _iter_py_files(root: Path) -> Iterator[Path]:
    """源码遍历（剪掉 .venv / 产物目录，避免 rglob 把虚拟环境也走一遍）。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
        for filename in sorted(filenames):
            if filename.endswith(".py"):
                yield Path(dirpath) / filename


def test_legacy_names_still_importable():
    missing = [name for name in LEGACY_NAMES if not hasattr(analysis_tasks, name)]
    assert missing == []


def test_all_matches_legacy_surface():
    expected = {name for name in LEGACY_NAMES if name not in INTERNAL_NAMES}
    assert set(analysis_tasks.__all__) == expected
    assert len(analysis_tasks.__all__) == len(expected)  # 无重复项


def test_partition_modules_exist():
    for relative in (
        "packages/xadmin-dataset/dataset/services/report_dispatch.py",
        "packages/xadmin-dataset/dataset/services/screen_push.py",
    ):
        assert (REPO_ROOT / relative).is_file(), relative


def test_implementations_moved_to_partition_modules():
    for name in DISPATCH_IMPLEMENTATIONS:
        assert getattr(analysis_tasks, name).__module__ == "dataset.services.report_dispatch", name
    assert analysis_tasks._group_has_viewers.__module__ == "dataset.services.screen_push"
    # 执行体仍在原模块：scheduled 报表的渲染入口 `dataset.analysis_tasks._render_workbook`
    # 是既有测试与排障的 patch 目标，随执行体一起留在本模块
    assert analysis_tasks._run_scheduled_report.__module__ == MODULE
    assert analysis_tasks._render_workbook.__module__ == "dataset.report_render"


def test_celery_task_names_unchanged():
    for name in TASK_NAMES:
        assert getattr(analysis_tasks, name).name == f"{MODULE}.{name}", name


def test_beat_registration_names_unchanged():
    from common.celery.decorator import get_register_period_tasks

    registered = {key: detail["task"] for entry in get_register_period_tasks() for key, detail in entry.items()}
    ours = {key for key in registered if key.startswith(f"{MODULE}.")}
    assert ours == {f"{MODULE}.{name}" for name in PERIOD_TASKS}
    for key in ours:
        # beat 侧派发用的 task 字符串必须与注册键一致（否则 beat 派发到不存在的任务名）
        assert registered[key] == key


def test_no_stale_imports_across_repo():
    """全仓 ``from dataset.analysis_tasks import X`` 的 X 必须仍是可取的属性。"""
    stale: list[str] = []
    for path in _iter_py_files(REPO_ROOT):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if MODULE not in text:  # 先做文本粗筛：全仓只有少量文件引用本模块
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.module != MODULE:
                continue
            for alias in node.names:
                if alias.name != "*" and not hasattr(analysis_tasks, alias.name):
                    stale.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} {alias.name}")
    assert stale == []
