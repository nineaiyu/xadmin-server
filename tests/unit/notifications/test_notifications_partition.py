# -*- coding: utf-8 -*-
"""消息模块按职责拆分后的导入面 / 注册表 / 任务名守护。

拆分把消息类型注册表与后端渲染注册移入 ``notifications.message_registry``，把
``SystemMessage`` / ``UserMessage`` 移入 ``notifications.message_types``；
``Message`` 基类与 ``publish_task`` 留在 ``notifications.notifications``（celery 任务名
= 模块路径 + 函数名，且 ``retry_or_log`` / ``get_users_by_pks`` 的 patch 点就在原模块）。
本用例锁定：

- 旧路径可导入：拆分前模块级公共名字仍能 ``from notifications.notifications import ...``；
- 注册表是**同一对象**而非副本（拆分不得产生第二份注册状态）；
- 注册顺序与条目结构不变：``register_message`` 按调用顺序追加，字段集合固定；
- celery 任务名不变（名字漂移会让异步发布与失败处理忽略名单同时失效）；
- 实现只在新模块定义一处（``__module__`` 指向新模块，避免双实现漂移）；
- 全仓无陈旧 import。
"""

import ast
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

import notifications.message_registry as message_registry
import notifications.message_types as message_types
import notifications.notifications as notifications_module

MODULE = "notifications.notifications"
REPO_ROOT = Path(__file__).resolve().parents[3]

#: 拆分前 ``notifications.notifications`` 的公共导入面（消费方与既有测试使用的名字）
LEGACY_NAMES = (
    "BACKEND_MSG_RENDERERS",
    "Message",
    "SYSTEM_MESSAGE_REGISTRY",
    "SystemMessage",
    "TRANSIENT_PUBLISH_ERRORS",
    "USER_MESSAGE_REGISTRY",
    "UserMessage",
    "get_message_cls",
    "html_message_backends",
    "logger",
    "publish_task",
    "register_backend_msg",
    "register_message",
    "system_msgs",
    "user_msgs",
)

#: 注册表条目字段集合（订阅视图 / 模板管理页按这些键取值）
REGISTRY_KEYS = frozenset(
    {"message_type", "message_type_label", "category", "category_label", "user_subscribable", "cls"}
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


@pytest.fixture
def pristine_registries() -> Iterator[None]:
    """用例期间注册表变动不外泄（与既有注册用例同口径）。"""
    sys_len = len(notifications_module.SYSTEM_MESSAGE_REGISTRY)
    user_len = len(notifications_module.USER_MESSAGE_REGISTRY)
    renderer_snapshot = dict(notifications_module.BACKEND_MSG_RENDERERS)
    yield
    del notifications_module.SYSTEM_MESSAGE_REGISTRY[sys_len:]
    del notifications_module.USER_MESSAGE_REGISTRY[user_len:]
    notifications_module.BACKEND_MSG_RENDERERS.clear()
    notifications_module.BACKEND_MSG_RENDERERS.update(renderer_snapshot)


def test_legacy_import_surface_unchanged() -> None:
    missing = [name for name in LEGACY_NAMES if not hasattr(notifications_module, name)]
    assert missing == []


def test_partition_modules_exist() -> None:
    for relative in ("notifications/message_registry.py", "notifications/message_types.py"):
        assert (REPO_ROOT / relative).is_file(), relative


def test_patch_targets_still_live_in_facade() -> None:
    """既有测试与排障的 patch 点（模块级名字）必须留在原模块。"""
    for name in ("retry_or_log", "get_users_by_pks", "sanitize_rich_text"):
        assert hasattr(notifications_module, name), name


def test_implementations_defined_once_in_partition_modules() -> None:
    assert notifications_module.Message.__module__ == MODULE
    assert notifications_module.SystemMessage is message_types.SystemMessage
    assert notifications_module.UserMessage is message_types.UserMessage
    assert notifications_module.SystemMessage.__module__ == "notifications.message_types"
    assert notifications_module.UserMessage.__module__ == "notifications.message_types"
    assert notifications_module.register_backend_msg.__module__ == "notifications.message_registry"
    assert notifications_module.html_message_backends.__module__ == "notifications.message_registry"


def test_registry_objects_are_shared_not_copied() -> None:
    assert notifications_module.SYSTEM_MESSAGE_REGISTRY is message_registry.SYSTEM_MESSAGE_REGISTRY
    assert notifications_module.USER_MESSAGE_REGISTRY is message_registry.USER_MESSAGE_REGISTRY
    assert notifications_module.BACKEND_MSG_RENDERERS is message_registry.BACKEND_MSG_RENDERERS
    # 兼容别名指向同一列表（拆分前后都是同一对象）
    assert notifications_module.system_msgs is message_registry.SYSTEM_MESSAGE_REGISTRY
    assert notifications_module.user_msgs is message_registry.USER_MESSAGE_REGISTRY


def test_celery_task_name_unchanged() -> None:
    assert notifications_module.publish_task.name == f"{MODULE}.publish_task"
    from common.celery.failure_handler import IGNORE_TASKS

    # 失败处理按任务名忽略通知任务：名字漂移会让通知失败混入任务失败告警
    assert f"{MODULE}.publish_task" in IGNORE_TASKS


def test_register_message_keeps_append_order_and_entry_shape(pristine_registries: None) -> None:
    @notifications_module.register_message
    class PartitionOrderFirst(message_types.SystemMessage):
        category = "Partition"
        category_label = "Partition"
        message_type_label = "Partition first"

    @notifications_module.register_message
    class PartitionOrderSecond(message_types.UserMessage):
        category = "Partition"
        category_label = "Partition"
        message_type_label = "Partition second"

    system_entry = notifications_module.SYSTEM_MESSAGE_REGISTRY[-1]
    user_entry = notifications_module.USER_MESSAGE_REGISTRY[-1]
    assert system_entry["message_type"] == "PartitionOrderFirst"
    assert user_entry["message_type"] == "PartitionOrderSecond"
    assert set(system_entry) == REGISTRY_KEYS
    assert set(user_entry) == REGISTRY_KEYS
    assert system_entry["cls"] is PartitionOrderFirst
    assert user_entry["cls"] is PartitionOrderSecond


def test_registry_entries_stay_grouped_by_message_class() -> None:
    for info in notifications_module.SYSTEM_MESSAGE_REGISTRY:
        assert issubclass(info["cls"], message_types.SystemMessage), info["message_type"]
    for info in notifications_module.USER_MESSAGE_REGISTRY:
        assert issubclass(info["cls"], message_types.UserMessage), info["message_type"]


def test_no_stale_imports_across_repo() -> None:
    """全仓 ``from notifications.notifications import X`` 的 X 必须仍是可取的属性。"""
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
                if alias.name != "*" and not hasattr(notifications_module, alias.name):
                    stale.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} {alias.name}")
    assert stale == []
