# -*- coding: utf-8 -*-
"""AI 助手对话模块三段拆分的导入面 / 实现归属守护。

``ai.services.assistant.ai_chat``（原 443 行、23 个模块级函数）按职责拆成：

- ``chat_payload``：入参归一 + 消息 / 会话的前端契约序列化（纯函数）；
- ``chat_persist``：落库、会话活跃刷新、存量消息归组；
- ``chat_conversation``：历史 / 会话 / 消息级操作；
- ``ai_chat``：门面，只做再导出。

拆分是纯搬运（函数体逐字节等价，AST 一致），因此本用例锁定对外可观察面不漂移：

- 旧路径 ``from ai.services.assistant.ai_chat import ...`` 的 ``__all__`` 原样可导入；
- 非 ``__all__`` 的既有导入面（``coerce_int_pk`` / ``coerce_uuid_pk`` /
  ``backfill_legacy_conversations`` 等，测试与视图按旧路径取）仍取到同一对象；
- 每个函数只在归属模块定义一处（``__module__`` 指向新模块，防双实现漂移）；
- 门面不定义任何函数 / 类（实现回流门面即失败）；
- 依赖单向：``chat_persist`` → ``chat_payload``，``chat_conversation`` →
  ``chat_payload`` / ``chat_persist``，三者都不得反向依赖门面（禁止循环）；
- 门面行数保持门禁内的拆分目标（< 200 行）。
"""

import ast
import importlib
from pathlib import Path

import ai.services.assistant.ai_chat as ai_chat_module

MODULE = "ai.services.assistant.ai_chat"
REPO_ROOT = Path(__file__).resolve().parents[3]

#: 拆分前 ``ai_chat.__all__`` 原样清单（对外导入面不得增删 / 改序）
EXPECTED_ALL = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "clear_history",
    "clip_content",
    "clip_reasoning",
    "conversation_payload",
    "create_or_rename_conversation",
    "delete_conversation",
    "delete_message",
    "ensure_conversation",
    "list_conversations",
    "load_history",
    "message_payload",
    "normalize_feature",
    "persist_message",
    "resolve_conversation",
    "set_feedback",
    "system_error_message",
    "truncate_messages",
]

#: 拆分前同在 ``__all__`` 之外、但被既有调用方从旧路径导入的名字（导入面同样不得漂移）
LEGACY_ONLY_IMPORTS = [
    "MAX_CONTENT_STORED",
    "MAX_REASONING_STORED",
    "_normalize_sources",
    "_touch_conversation",
    "backfill_legacy_conversations",
    "clip_reasoning",
    "coerce_int_pk",
    "coerce_uuid_pk",
]

#: 载荷与序列化层：函数名 -> 归属模块
PAYLOAD_FUNCTIONS = {
    "normalize_feature": "ai.services.assistant.chat_payload",
    "coerce_int_pk": "ai.services.assistant.chat_payload",
    "coerce_uuid_pk": "ai.services.assistant.chat_payload",
    "clip_content": "ai.services.assistant.chat_payload",
    "clip_reasoning": "ai.services.assistant.chat_payload",
    "_json_safe": "ai.services.assistant.chat_payload",
    "_normalize_sources": "ai.services.assistant.chat_payload",
    "message_payload": "ai.services.assistant.chat_payload",
    "conversation_payload": "ai.services.assistant.chat_payload",
}

#: 持久化层
PERSIST_FUNCTIONS = {
    "persist_message": "ai.services.assistant.chat_persist",
    "_touch_conversation": "ai.services.assistant.chat_persist",
    "backfill_legacy_conversations": "ai.services.assistant.chat_persist",
}

#: 会话与历史层
CONVERSATION_FUNCTIONS = {
    "load_history": "ai.services.assistant.chat_conversation",
    "clear_history": "ai.services.assistant.chat_conversation",
    "resolve_conversation": "ai.services.assistant.chat_conversation",
    "ensure_conversation": "ai.services.assistant.chat_conversation",
    "list_conversations": "ai.services.assistant.chat_conversation",
    "create_or_rename_conversation": "ai.services.assistant.chat_conversation",
    "delete_conversation": "ai.services.assistant.chat_conversation",
    "delete_message": "ai.services.assistant.chat_conversation",
    "truncate_messages": "ai.services.assistant.chat_conversation",
    "set_feedback": "ai.services.assistant.chat_conversation",
    "system_error_message": "ai.services.assistant.chat_conversation",
}

FUNCTION_OWNERS = {**PAYLOAD_FUNCTIONS, **PERSIST_FUNCTIONS, **CONVERSATION_FUNCTIONS}

#: 模块级常量归属（``__all__`` 里的分页常量随历史读取，截断上限随载荷层）
CONSTANT_OWNERS = {
    "MAX_CONTENT_STORED": "ai.services.assistant.chat_payload",
    "MAX_REASONING_STORED": "ai.services.assistant.chat_payload",
    "DEFAULT_PAGE_SIZE": "ai.services.assistant.chat_conversation",
    "MAX_PAGE_SIZE": "ai.services.assistant.chat_conversation",
}

#: 依赖单向：模块 -> 允许它导入的兄弟模块（不得反向依赖门面，禁止循环）
ALLOWED_SIBLING_IMPORTS = {
    "ai.services.assistant.chat_payload": set(),
    "ai.services.assistant.chat_persist": {"ai.services.assistant.chat_payload"},
    "ai.services.assistant.chat_conversation": {
        "ai.services.assistant.chat_payload",
        "ai.services.assistant.chat_persist",
    },
}

#: 拆分的行数目标（门禁上限 500，本次拆分要求门面 < 200 行）
FACADE_MAX_LINES = 200


def _path_of(module_name: str) -> Path:
    module = importlib.import_module(module_name)
    assert module.__file__ is not None, module_name
    return Path(module.__file__)


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _defined_functions(path: Path) -> set[str]:
    """模块级函数定义名集合（不含类内方法与嵌套函数）。"""
    return {node.name for node in _parse(path).body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _imported_modules(path: Path) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(_parse(path)):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


def test_legacy_import_surface_unchanged():
    assert ai_chat_module.__all__ == EXPECTED_ALL
    missing = [name for name in EXPECTED_ALL if not hasattr(ai_chat_module, name)]
    assert missing == []
    legacy_missing = [name for name in LEGACY_ONLY_IMPORTS if not hasattr(ai_chat_module, name)]
    assert legacy_missing == []


def test_reexported_names_are_the_same_objects():
    """门面只再导出（同一对象），不得另行定义第二份。"""
    for name, module_name in {**FUNCTION_OWNERS, **CONSTANT_OWNERS}.items():
        owner = importlib.import_module(module_name)
        assert getattr(ai_chat_module, name) is getattr(owner, name), f"{name} 未指向 {module_name}"


def test_functions_report_their_partition_as_module():
    for name, module_name in FUNCTION_OWNERS.items():
        assert getattr(ai_chat_module, name).__module__ == module_name, name
        assert getattr(ai_chat_module, name).__qualname__ == name, name


def test_each_function_is_defined_exactly_once():
    defined: dict[str, set[str]] = {}
    for module_name in ALLOWED_SIBLING_IMPORTS:
        defined[module_name] = _defined_functions(_path_of(module_name))
    owners: dict[str, str] = {}
    for module_name, names in defined.items():
        for name in names:
            assert name not in owners, f"{name} 在 {owners[name]} 与 {module_name} 重复定义"
            owners[name] = module_name
    assert set(owners) == set(FUNCTION_OWNERS)
    for name, module_name in FUNCTION_OWNERS.items():
        assert owners[name] == module_name, name


def test_facade_defines_no_implementation():
    tree = _parse(_path_of(MODULE))
    implementations = [
        node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    assert implementations == []
    # 常量也不得在门面重新赋值（只允许 __all__ 与 logger）
    assigned = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert not (assigned & set(CONSTANT_OWNERS))


def test_facade_stays_below_line_budget():
    assert len(_path_of(MODULE).read_text(encoding="utf-8").splitlines()) < FACADE_MAX_LINES


def test_dependencies_are_one_way():
    for module_name, allowed in ALLOWED_SIBLING_IMPORTS.items():
        imported = _imported_modules(_path_of(module_name))
        siblings = {name for name in imported if name.startswith("ai.services.assistant.")}
        assert siblings <= allowed, f"{module_name} 越界依赖：{sorted(siblings - allowed)}"
        assert MODULE not in imported, f"{module_name} 反向依赖门面，会形成循环导入"
