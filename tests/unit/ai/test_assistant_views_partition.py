# -*- coding: utf-8 -*-
"""AI 助手视图拆分的边界守护：旧导入面、新模块归属、无陈旧 import、路由指向不变。

拆分口径（单文件行数门禁驱动，行为不变）：

- ``ai.views.assistant_settings``：配置类视图 ``AiAssistantSettingViewSet``；
- ``ai.views.assistant_docs``：文档问答 action（``AiAssistantDocsMixin``）；
- ``ai.views.assistant``：助手主视图 + status/history/tools，并再导出配置视图。

守护四件事：①新模块就位且实现只定义一处（``__module__`` 指向新模块，避免双实现漂移）；
②旧路径 ``from ai.views.assistant import ...`` 仍取到同一对象；③全仓无指向旧路径的陈旧
import（被移走的符号必须按新模块导入）；④URL 注册仍解析到同一视图类（url_path 未变）。
"""

import ast
from pathlib import Path

import pytest
from django.urls import resolve

from ai.views import assistant
from ai.views.assistant import AiAssistantSettingViewSet, AiAssistantViewSet
from ai.views.assistant_docs import AiAssistantDocsMixin
from ai.views.assistant_settings import AiAssistantSettingViewSet as SettingsViewSetFromNewModule

REPO_ROOT = Path(__file__).resolve().parents[3]

#: 扫描陈旧 import 时跳过的目录（虚拟环境 / 缓存 / 回收站 / 文档与前端）
SKIP_PARTS = {".venv", "venv", "node_modules", "__pycache__", ".git", "static", "docs", "migrations"}

#: 拆分后仍然只允许从旧路径导入的公开名字（再导出面）
LEGACY_REEXPORTS = {"AiAssistantSettingViewSet", "AiAssistantViewSet"}


def _iter_python_files() -> list[Path]:
    return [path for path in REPO_ROOT.rglob("*.py") if not SKIP_PARTS.intersection(path.relative_to(REPO_ROOT).parts)]


def _legacy_imports() -> list[tuple[Path, set[str]]]:
    """全仓 ``from ai.views.assistant import ...`` 的（文件, 名字集合）清单。"""
    found = []
    for path in _iter_python_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "ai.views.assistant" and node.level == 0:
                names.update(alias.name for alias in node.names)
        if names:
            found.append((path, names))
    return found


def test_new_modules_hold_the_moved_implementations():
    """实现只在新模块定义一处：类 ``__module__`` 指向新模块。"""
    assert SettingsViewSetFromNewModule is AiAssistantSettingViewSet
    assert AiAssistantSettingViewSet.__module__ == "ai.views.assistant_settings"
    assert AiAssistantDocsMixin.__module__ == "ai.views.assistant_docs"


def test_legacy_module_reexports_same_objects():
    """旧路径可导入两个视图类，且与实现同源（不是复制出来的第二份）。"""
    assert assistant.AiAssistantViewSet.__module__ == "ai.views.assistant"
    assert assistant.AiAssistantSettingViewSet is SettingsViewSetFromNewModule
    assert set(LEGACY_REEXPORTS) <= set(dir(assistant))


def test_viewset_composes_docs_mixin():
    """文档问答 action 仍挂在主视图上（mixins 组合，URL 与权限点不变）。"""
    assert issubclass(AiAssistantViewSet, AiAssistantDocsMixin)
    for name in ("ask", "ask_stream"):
        assert callable(getattr(AiAssistantViewSet, name, None)), name


def test_no_stale_imports_of_legacy_module():
    """陈旧 import 守护：只有再导出名字允许从旧路径导入，其余必须走新模块。"""
    stale = []
    for path, names in _legacy_imports():
        unexpected = sorted(name for name in names if name not in LEGACY_REEXPORTS)
        if unexpected:
            stale.append(f"{path.relative_to(REPO_ROOT).as_posix()}: {', '.join(unexpected)}")
    assert stale == [], "以下位置仍从 ai.views.assistant 导入已移走的符号：\n" + "\n".join(stale)


@pytest.mark.parametrize(
    ("path", "view_cls"),
    [
        ("/api/ai/assistant/status", AiAssistantViewSet),
        ("/api/ai/assistant/config", AiAssistantSettingViewSet),
    ],
)
def test_url_registration_points_to_same_view_classes(path, view_cls):
    """路由注册仍指向同一视图类（注册串与 basename 不变；NoDetailRouter 无尾斜杠）。"""
    match = resolve(path)
    assert match.func.cls is view_cls


@pytest.mark.parametrize(
    "path",
    [
        "/api/ai/assistant/status",
        "/api/ai/assistant/history",
        "/api/ai/assistant/tools",
        "/api/ai/assistant/ask",
        "/api/ai/assistant/ask/stream",
        "/api/ai/assistant/conversations",
        "/api/ai/assistant/messages",
        "/api/ai/assistant/feedback",
        "/api/ai/assistant/source",
    ],
)
def test_action_url_paths_unchanged(path):
    """拆分后 action 的 url_path 一字不变（权限点与前端调用面按 path 匹配）。"""
    assert resolve(path).func.cls is AiAssistantViewSet
