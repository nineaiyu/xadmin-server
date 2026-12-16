# -*- coding: utf-8 -*-
"""消息序列化器按职责拆分后的导入面 / 实现归属守护。

拆分把人数统计移入 ``notifications.serializers.message_counts``（``NoticeCountMixin``），
站内信与公告移入 ``message_notice``，发布 / 已读 / 用户通知移入 ``message_user``；
``notifications.serializers.message`` 只做门面再导出。本用例锁定：

- 旧路径可导入：拆分前模块级公共名字仍能 ``from notifications.serializers.message import ...``；
- 门面不再持有实现（无类 / 函数定义），各名字在拆分模块里只有一个定义处；
- 实现归属正确（``__module__`` 指向拆分模块，避免双实现漂移）；
- 依赖单向：``message_counts`` 不反向依赖另外两个模块，``message_notice`` 不依赖 ``message_user``；
- 字段面与统计口径的入口不变（``Meta.fields`` / ``table_fields`` / 统计方法仍可从组合类取到）；
- 全仓无陈旧 import。
"""

import ast
import os
from collections.abc import Iterator
from pathlib import Path

import notifications.serializers.message as message_facade
import notifications.serializers.message_counts as message_counts
import notifications.serializers.message_notice as message_notice
import notifications.serializers.message_user as message_user
from common.core.serializers import BaseModelSerializer

MODULE = "notifications.serializers.message"
FACADE_PATH = Path(message_facade.__file__)
REPO_ROOT = Path(__file__).resolve().parents[3]

#: 拆分前 ``notifications.serializers.message`` 的公共导入面（视图与既有测试使用的名字）
LEGACY_NAMES = (
    "MAX_MARKDOWN_LENGTH",
    "AnnouncementSerializer",
    "NoticeMessageSerializer",
    "NoticePublishSerializer",
    "NoticeUserReadMessageSerializer",
    "NoticeUserReadStateSerializer",
    "UserNoticeSerializer",
    "build_user_read_map",
    "logger",
)

#: 拆分后门面新增的导出（统计 mixin 本身：它不承载字段面，但组合关系显式可见）
NEW_NAMES = ("NoticeCountMixin",)
#: 拆分模块 -> 其中唯一允许定义的名字前缀（模块自身职责，防止实现回流门面或串门）
PARTITION_MODULES = {
    "notifications.serializers.message_counts": message_counts,
    "notifications.serializers.message_notice": message_notice,
    "notifications.serializers.message_user": message_user,
}

#: 统计方法必须由 mixin 提供（方法名不变，宿主序列化器通过组合继承）
COUNT_METHODS = (
    "get_read_user_count",
    "get_user_count",
    "_page_notice_user_counts",
    "_page_recipient_counts",
    "_page_target_user_counts",
    "_page_read_counts",
)

#: 允许的拆分模块内部依赖（单向：notice/user -> counts，user -> notice）
ALLOWED_INTERNAL_IMPORTS = {
    "notifications.serializers.message_counts": set(),
    "notifications.serializers.message_notice": {"notifications.serializers.message_counts"},
    "notifications.serializers.message_user": {
        "notifications.serializers.message_counts",
        "notifications.serializers.message_notice",
    },
}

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


def _module_defined_names(path: Path) -> list[str]:
    """模块级定义的类 / 函数名（不含方法）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [node.name for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]


def _internal_serializer_imports(path: Path) -> set[str]:
    """模块里 ``notifications.serializers.*`` 的 import 目标。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("notifications.serializers."):
            targets.add(node.module)
    return targets


def test_legacy_import_surface_unchanged() -> None:
    missing = [name for name in LEGACY_NAMES if not hasattr(message_facade, name)]
    assert missing == []
    assert set(message_facade.__all__) == set(LEGACY_NAMES) | set(NEW_NAMES)


def test_partition_modules_exist() -> None:
    for relative in (
        "notifications/serializers/message_counts.py",
        "notifications/serializers/message_notice.py",
        "notifications/serializers/message_user.py",
    ):
        assert (REPO_ROOT / relative).is_file(), relative


def test_facade_defines_no_implementation() -> None:
    """门面只再导出：任何类 / 函数定义都意味着实现回流（双实现漂移的起点）。"""
    assert _module_defined_names(FACADE_PATH) == []
    facade_text = FACADE_PATH.read_text(encoding="utf-8")
    assert "__all__" in facade_text


def test_names_defined_once_across_partition_modules() -> None:
    defined: dict[str, str] = {}
    for module_name, module in PARTITION_MODULES.items():
        for name in _module_defined_names(Path(module.__file__)):
            assert name not in defined, f"{name} 同时定义于 {defined[name]} 与 {module_name}"
            defined[name] = module_name
    # 拆分前的一级公共对象都在拆分模块里有且仅有一处定义
    for name in LEGACY_NAMES:
        if name in ("logger", "MAX_MARKDOWN_LENGTH"):
            continue
        assert name in defined, name


def test_implementations_defined_once_in_partition_modules() -> None:
    assert message_facade.NoticeMessageSerializer is message_notice.NoticeMessageSerializer
    assert message_facade.AnnouncementSerializer is message_notice.AnnouncementSerializer
    assert message_facade.MAX_MARKDOWN_LENGTH == message_notice.MAX_MARKDOWN_LENGTH
    assert message_facade.build_user_read_map is message_user.build_user_read_map
    for name in (
        "NoticePublishSerializer",
        "NoticeUserReadMessageSerializer",
        "NoticeUserReadStateSerializer",
        "UserNoticeSerializer",
    ):
        assert getattr(message_facade, name) is getattr(message_user, name), name

    assert message_facade.NoticeMessageSerializer.__module__ == "notifications.serializers.message_notice"
    assert message_facade.AnnouncementSerializer.__module__ == "notifications.serializers.message_notice"
    assert message_facade.UserNoticeSerializer.__module__ == "notifications.serializers.message_user"
    assert message_facade.build_user_read_map.__module__ == "notifications.serializers.message_user"
    assert message_counts.NoticeCountMixin.__module__ == "notifications.serializers.message_counts"


def test_count_methods_live_in_mixin_and_stay_on_serializer() -> None:
    assert issubclass(message_facade.NoticeMessageSerializer, message_counts.NoticeCountMixin)
    assert issubclass(message_facade.NoticeMessageSerializer, BaseModelSerializer)
    for name in COUNT_METHODS:
        assert getattr(message_facade.NoticeMessageSerializer, name) is getattr(message_counts.NoticeCountMixin, name)
        assert getattr(message_facade.NoticeMessageSerializer, name).__module__ == (
            "notifications.serializers.message_counts"
        )
    # 统计方法不进用户侧序列化器（只读用户通知页不承担人数聚合）
    assert not issubclass(message_facade.UserNoticeSerializer, message_counts.NoticeCountMixin)


def test_meta_field_surface_unchanged() -> None:
    meta = message_facade.NoticeMessageSerializer.Meta
    assert meta.fields == [
        "pk",
        "title",
        "level",
        "publish",
        "notice_type",
        "notice_user",
        "notice_dept",
        "notice_role",
        "notice_post",
        "message_format",
        "message",
        "created_time",
        "user_count",
        "read_user_count",
        "extra_json",
        "files",
        "deleted_at",
    ]
    assert meta.table_fields == ["pk", "title", "notice_type", "read_user_count", "publish", "created_time"]
    user_meta = message_facade.UserNoticeSerializer.Meta
    assert user_meta.fields == [
        "pk",
        "level",
        "title",
        "message_format",
        "message",
        "created_time",
        "unread",
        "notice_type",
    ]
    assert user_meta.table_fields == ["pk", "title", "unread", "notice_type", "created_time"]
    read_meta = message_facade.NoticeUserReadMessageSerializer.Meta
    assert read_meta.fields == ["pk", "notice_info", "notice_type", "owner", "unread", "updated_time"]


def test_validation_entrypoints_stay_on_serializer() -> None:
    serializer_cls = message_facade.NoticeMessageSerializer
    for name in (
        "validate",
        "validate_message",
        "validate_notice_type",
        "validate_files",
        "update",
        "_requested_format",
    ):
        assert getattr(serializer_cls, name).__module__ == "notifications.serializers.message_notice", name
    # 公告复用消息校验，只收窄消息类型
    assert issubclass(message_facade.AnnouncementSerializer, serializer_cls)


def test_partition_imports_are_one_way() -> None:
    for module_name, module in PARTITION_MODULES.items():
        actual = _internal_serializer_imports(Path(module.__file__))
        assert actual <= ALLOWED_INTERNAL_IMPORTS[module_name], f"{module_name} 越界依赖 {actual}"
        assert MODULE not in actual, f"{module_name} 反向依赖门面"


def test_no_stale_imports_across_repo() -> None:
    """全仓 ``from notifications.serializers.message import X`` 的 X 必须仍是可取的属性。"""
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
                if alias.name != "*" and not hasattr(message_facade, alias.name):
                    stale.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} {alias.name}")
    assert stale == []
