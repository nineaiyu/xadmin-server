# -*- coding: utf-8 -*-
"""SCIM 资源模块按职责拆分的导入面 / 实现归属守护。

``identity/scim/resources.py``（原 440 行）按「资源表示与协议 / 用户写入与审计」拆成
``scim_protocol`` 与 ``scim_user_ops``，门面只做再导出（Groups 读写此前已在
``resources_group``）。拆分是纯搬运（函数体逐字节等价），因此本用例锁定对外可观察面
不漂移：

- 旧路径 ``from identity.scim.resources import ...`` 的全部 ``__all__`` 名字仍可取到，
  且 ``views.py`` 的既有导入清单一项不缺；
- 每个名字都是其归属模块里的同一对象（门面不得另存一份）；
- 实现的 ``__module__`` 指向归属模块；三个区段模块的函数集合与清单一致；
- 同一个名字不得在 ``identity/scim`` 包内定义两次（防双实现漂移）；
- 门面不定义任何函数 / 类（实现回流门面即失败）；
- 依赖单向：``scim_user_ops`` → ``scim_protocol``，两者都不得反向依赖门面；
- 协议常量（Schema URN 与分页上下限）取值不变——它们是 IdP 侧可见的协议事实；
- 门面行数保持在本轮拆分目标以内（≤ 250 行）。
"""

import ast
import importlib
from pathlib import Path

import identity.scim.resources as resources_module
from identity.scim import resources_group, scim_protocol, scim_user_ops

MODULE = "identity.scim.resources"
REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGE_DIR = REPO_ROOT / "identity" / "scim"

#: 拆分后门面对外暴露的全部名字（不得增删 / 改序）
EXPECTED_ALL = [
    "LIST_COUNT_DEFAULT",
    "LIST_COUNT_MAX",
    "SCHEMA_ERROR",
    "SCHEMA_GROUP",
    "SCHEMA_LIST",
    "SCHEMA_PATCH",
    "SCHEMA_RESOURCE_TYPE",
    "SCHEMA_SCHEMA",
    "SCHEMA_SERVICE_PROVIDER",
    "SCHEMA_USER",
    "ScimApiError",
    "_apply_patch_path",
    "_apply_payload",
    "_display_name",
    "_ensure_contact_unique",
    "_first_value",
    "_group_code",
    "_iso",
    "_meta",
    "_parse_scim_bool",
    "_remove_group_members",
    "_resolve_member",
    "_resolve_username",
    "_sync_group_members",
    "create_group",
    "create_user",
    "deactivate_user",
    "delete_group",
    "error_response",
    "group_resource",
    "list_response",
    "parse_filter",
    "parse_paging",
    "patch_group",
    "patch_user",
    "update_group",
    "update_user",
    "user_resource",
    "write_audit",
]

#: 资源表示与协议面（拆分前的 ``_iso`` … ``parse_paging`` 一段）
PROTOCOL_FUNCTIONS = {
    "_ensure_contact_unique",
    "_first_value",
    "_iso",
    "_meta",
    "_parse_scim_bool",
    "error_response",
    "group_resource",
    "list_response",
    "parse_filter",
    "parse_paging",
    "user_resource",
}

#: 用户写入与审计面（拆分前的 Users 段 + 审计段）
USER_OPS_FUNCTIONS = {
    "_apply_patch_path",
    "_apply_payload",
    "_display_name",
    "_resolve_username",
    "create_user",
    "deactivate_user",
    "patch_user",
    "update_user",
    "write_audit",
}

#: Groups 读写面（此前已拆分，纳入同一归属表以守住「同名只定义一次」）
GROUP_FUNCTIONS = {
    "_group_code",
    "_remove_group_members",
    "_resolve_member",
    "_sync_group_members",
    "create_group",
    "delete_group",
    "patch_group",
    "update_group",
}

#: 区段模块 -> （模块对象, 该模块自己定义的函数清单）
PARTITIONS = {
    "identity.scim.scim_protocol": (scim_protocol, PROTOCOL_FUNCTIONS),
    "identity.scim.scim_user_ops": (scim_user_ops, USER_OPS_FUNCTIONS),
    "identity.scim.resources_group": (resources_group, GROUP_FUNCTIONS),
}

#: 全部函数名 -> 归属模块（门面不得再定义其中任何一个）
FUNCTION_OWNERS = {
    **dict.fromkeys(PROTOCOL_FUNCTIONS, "identity.scim.scim_protocol"),
    **dict.fromkeys(USER_OPS_FUNCTIONS, "identity.scim.scim_user_ops"),
    **dict.fromkeys(GROUP_FUNCTIONS, "identity.scim.resources_group"),
}

#: 协议常量：Schema URN 与分页上下限（IdP 侧可见的协议事实，取值不得漂移）
PROTOCOL_CONSTANTS = {
    "SCHEMA_USER": "urn:ietf:params:scim:schemas:core:2.0:User",
    "SCHEMA_GROUP": "urn:ietf:params:scim:schemas:core:2.0:Group",
    "SCHEMA_LIST": "urn:ietf:params:scim:api:messages:2.0:ListResponse",
    "SCHEMA_ERROR": "urn:ietf:params:scim:api:messages:2.0:Error",
    "SCHEMA_PATCH": "urn:ietf:params:scim:api:messages:2.0:PatchOp",
    "SCHEMA_SERVICE_PROVIDER": "urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig",
    "SCHEMA_SCHEMA": "urn:ietf:params:scim:schemas:core:2.0:Schema",
    "SCHEMA_RESOURCE_TYPE": "urn:ietf:params:scim:schemas:core:2.0:ResourceType",
    "LIST_COUNT_DEFAULT": 100,
    "LIST_COUNT_MAX": 500,
}

#: 拆分目标：门面行数上限
FACADE_MAX_LINES = 250


def _path_of(module_name: str) -> Path:
    return REPO_ROOT.joinpath(*module_name.split(".")).with_suffix(".py")


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _function_names(path: Path) -> set[str]:
    """模块级函数名集合（不含类方法 / 测试辅助）。"""
    return {node.name for node in _parse(path).body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _imported_modules(path: Path) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(_parse(path)):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


def _imported_names(path: Path, module: str) -> set[str]:
    """``from <module> import (...)`` 里被导入的名字集合。"""
    names: set[str] = set()
    for node in _parse(path).body:
        if isinstance(node, ast.ImportFrom) and node.module == module:
            names.update(alias.name for alias in node.names)
    return names


def test_legacy_import_surface_unchanged():
    assert resources_module.__all__ == EXPECTED_ALL
    missing = [name for name in EXPECTED_ALL if not hasattr(resources_module, name)]
    assert missing == []


def test_views_import_list_is_still_covered():
    """``identity/scim/views.py`` 从旧路径导入的每个名字仍可取到。"""
    required = _imported_names(PACKAGE_DIR / "views.py", MODULE)
    assert required, "views.py 未从 resources 导入任何名字，用例已失效"
    assert sorted(name for name in required if not hasattr(resources_module, name)) == []
    assert sorted(required - set(EXPECTED_ALL)) == []


def test_reexported_names_are_the_same_objects():
    for module_name, (module, function_names) in PARTITIONS.items():
        for name in function_names:
            assert getattr(resources_module, name) is getattr(module, name), f"{name} 不是 {module_name} 的同一对象"


def test_implementations_report_their_partition_module():
    for module_name, (_module, function_names) in PARTITIONS.items():
        for name in function_names:
            assert getattr(resources_module, name).__module__ == module_name, f"{name} 的实现不在 {module_name}"


def test_each_partition_declares_the_expected_functions():
    for module_name, (_module, function_names) in PARTITIONS.items():
        defined = _function_names(_path_of(module_name))
        assert defined == function_names, f"{module_name} 函数集合漂移：{sorted(defined ^ function_names)}"


def test_no_function_is_defined_twice_in_the_package():
    owners: dict[str, list[str]] = {}
    for path in sorted(PACKAGE_DIR.glob("*.py")):
        for name in _function_names(path):
            if name in FUNCTION_OWNERS:
                owners.setdefault(name, []).append(path.name)
    duplicated = {name: files for name, files in owners.items() if len(files) > 1}
    assert duplicated == {}
    assert sorted(owners) == sorted(FUNCTION_OWNERS)


def test_facade_defines_no_implementation():
    tree = _parse(_path_of(MODULE))
    assert [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))] == []
    assert [node.name for node in tree.body if isinstance(node, ast.ClassDef)] == []


def test_dependency_direction_is_one_way():
    facade_imports = _imported_modules(_path_of(MODULE))
    children = set(PARTITIONS)
    assert children <= facade_imports, f"门面缺少下游依赖：{sorted(children - facade_imports)}"

    user_ops_imports = _imported_modules(_path_of("identity.scim.scim_user_ops"))
    assert "identity.scim.scim_protocol" in user_ops_imports, "用户写入模块应单向依赖协议模块"

    for module_name in children:
        imported = _imported_modules(_path_of(module_name))
        assert MODULE not in imported, f"{module_name} 反向依赖门面（循环导入）"
        siblings = children - {module_name}
        if module_name == "identity.scim.scim_user_ops":
            # 唯一允许的同级依赖：用户写入 -> 协议
            siblings -= {"identity.scim.scim_protocol"}
        assert not (imported & siblings), f"{module_name} 出现同级依赖：{sorted(imported & siblings)}"
    # 协议模块是叶子：不得依赖用户写入 / Groups / 门面
    protocol_imports = _imported_modules(_path_of("identity.scim.scim_protocol"))
    assert not (protocol_imports & {MODULE, "identity.scim.scim_user_ops", "identity.scim.resources_group"}), (
        f"协议模块反向依赖：{sorted(protocol_imports)}"
    )


def test_protocol_constants_unchanged():
    protocol = importlib.import_module("identity.scim.scim_protocol")
    for name, expected in PROTOCOL_CONSTANTS.items():
        assert getattr(protocol, name) == expected, name
        # 门面经再导出取到同一取值（既有导入路径）
        assert getattr(resources_module, name) == expected, name


def test_facade_stays_within_line_budget():
    lines = len(_path_of(MODULE).read_text(encoding="utf-8").splitlines())
    assert lines <= FACADE_MAX_LINES, f"门面 {lines} 行，超过拆分目标 {FACADE_MAX_LINES} 行"
