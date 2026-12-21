# -*- coding: utf-8 -*-
"""内置模块依赖声明的守护测试。

锁定四件事：模块 id 唯一、依赖目标存在且无环、各发行预设默认启用集合对依赖闭合、
依赖未满足时与启动期一致 fail-fast。
"""

import pytest
from django.core.exceptions import ImproperlyConfigured

from common.core.modules import PRESETS, all_module_specs, official_module_specs, preview_modules


def _depends_graph() -> dict[str, tuple[str, ...]]:
    return {spec.id: tuple(spec.depends) for spec in official_module_specs()}


class TestDependencyDeclaration:
    def test_ids_unique(self):
        ids = [spec.id for spec in official_module_specs()]
        assert len(ids) == len(set(ids))

    def test_depends_targets_exist(self):
        ids = {spec.id for spec in official_module_specs()}
        for spec in official_module_specs():
            assert set(spec.depends) <= ids, f"{spec.id} 依赖了未声明的模块：{sorted(set(spec.depends) - ids)}"

    def test_dependency_graph_is_acyclic(self):
        graph = _depends_graph()
        visiting: list[str] = []
        done: set[str] = set()

        def visit(node: str) -> None:
            if node in done:
                return
            assert node not in visiting, f"模块依赖成环：{' → '.join([*visiting, node])}"
            visiting.append(node)
            for dep in graph[node]:
                visit(dep)
            visiting.pop()
            done.add(node)

        for module_id in graph:
            visit(module_id)

    def test_all_builtin_specs_have_owner_and_tuple_depends(self):
        specs = official_module_specs()
        assert len(specs) == 26
        for spec in specs:
            if spec.id != "demo":  # 官方示例模块的 owner 留空（演示模块随 demo 包装配）
                assert spec.owner, f"{spec.id} 缺少 owner"
            assert isinstance(spec.depends, tuple), f"{spec.id} 的 depends 必须是 tuple"
            assert spec.id not in spec.depends, f"{spec.id} 不得依赖自身"


class TestPresetClosure:
    @pytest.mark.parametrize("preset", PRESETS)
    def test_preset_enabled_set_is_dependency_closed(self, preset):
        resolution = preview_modules(preset=preset, enable=(), disable=())
        specs = {spec.id: spec for spec in all_module_specs()}
        missing = [
            f"{module_id}→{dep}"
            for module_id in resolution.enabled
            for dep in specs[module_id].depends
            if dep not in resolution.enabled
        ]
        assert missing == [], f"预设 {preset} 存在未满足的模块依赖：{missing}"

    def test_oauth_server_is_optional_and_independent_of_open_platform(self):
        specs = {spec.id: spec for spec in official_module_specs()}
        oauth = specs["oauth_server"]
        assert oauth.level == "optional"
        assert set(oauth.depends) == {"core_auth", "core_log", "core_open_credential", "core_rbac"}
        assert "open_platform" not in oauth.depends
        assert "oauth_server" not in specs["open_platform"].depends

        only_oauth_off = preview_modules(preset="full", enable=(), disable=("oauth_server",))
        assert only_oauth_off.disabled == frozenset({"oauth_server"})
        assert "open_platform" in only_oauth_off.enabled

        standard = preview_modules(preset="standard", enable=(), disable=())
        assert "oauth_server" in standard.disabled

    def test_optional_chat_can_be_enabled_under_core(self):
        """核心预设显式开启 chat 必须成立（chat 只依赖内核模块）。"""
        resolution = preview_modules(preset="core", enable=("chat",), disable=())
        assert "chat" in resolution.enabled


class TestDependencyFailFast:
    def test_disabling_dependency_with_enabled_dependent_fails(self):
        with pytest.raises(ImproperlyConfigured, match="模块依赖未满足") as excinfo:
            preview_modules(preset="full", enable=(), disable=("task_center",))
        assert "ops→task_center" in str(excinfo.value)

    def test_enabling_dependent_without_dependencies_fails(self):
        with pytest.raises(ImproperlyConfigured, match="模块依赖未满足") as excinfo:
            preview_modules(preset="core", enable=("dform",), disable=())
        message = str(excinfo.value)
        assert "dform→approval" in message
        assert "dform→approval_flow" in message
