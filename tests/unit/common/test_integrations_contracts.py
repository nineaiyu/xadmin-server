# -*- coding: utf-8 -*-
"""integrations SPI 契约收口守护：消费者依赖归零、基线收敛与加载入口。"""

import ast
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

CONSUMER_FILES = (
    "packages/xadmin-ai/ai/services/actions/interpret.py",
    "packages/xadmin-ai/ai/services/assistant/ai_probe.py",
    "packages/xadmin-ai/ai/services/nl_query/orchestrator.py",
    "packages/xadmin-ai/ai/views/assistant_settings.py",
    "packages/xadmin-auth-extras/mfa/backends/email.py",
    "packages/xadmin-auth-extras/mfa/backends/sms.py",
    "notifications/backends/dingtalk.py",
    "notifications/backends/feishu.py",
    "notifications/backends/sms.py",
    "notifications/backends/wecom.py",
    "settings/serializers/sms.py",
    "settings/views/notify_im.py",
    "settings/views/sms.py",
)


def _top_level_imports(source: str) -> list[str]:
    """提取模块级顶层 import 的目标模块（跳过函数 / 类体内惰性 import）。"""
    tree = ast.parse(source)
    names: list[str] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
            return
        if isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return names


@pytest.mark.parametrize("relative_path", CONSUMER_FILES)
def test_consumer_has_no_integrations_sdk_import(relative_path: str):
    """跨 app 消费者一律经 common.contracts 消费，不得再引用 integrations.sdk 实现路径。"""
    source = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
    assert [name for name in _top_level_imports(source) if name.startswith("integrations.sdk")] == []
    assert "from integrations.sdk" not in source
    assert "import integrations.sdk" not in source


def test_baseline_has_no_integrations_sdk_entries():
    """依赖边界基线已清空：全部跨 app 顶层依赖均改经 contracts 契约面。"""
    payload = json.loads((REPO_ROOT / "scripts" / "package_dependency_baseline.json").read_text(encoding="utf-8"))
    assert payload == {"version": 1, "entries": []}
    entries = payload["entries"]
    assert [entry for entry in entries if entry["module"] == "integrations.sdk"] == []
    assert len(entries) == 0


def test_integration_contract_exports_are_registered_in_common():
    import common.contracts as core_contracts
    import integrations.contracts as integration_contracts

    for name in integration_contracts.__all__:
        assert core_contracts._CONTRACT_PROVIDERS[name][0] == "integrations.contracts", name
        assert getattr(core_contracts, name) is getattr(integration_contracts, name), name


def test_load_sms_provider_returns_registered_module():
    from common.contracts import load_sms_provider

    module = load_sms_provider("alibaba")
    assert module.__name__ == "integrations.sdk.sms.alibaba"
    assert callable(getattr(module, "client", None))


def test_load_sms_provider_rejects_unknown_category():
    from rest_framework.exceptions import APIException

    from common.contracts import load_sms_provider

    with pytest.raises(APIException) as exc_info:
        load_sms_provider("not-registered")
    assert exc_info.value.detail
