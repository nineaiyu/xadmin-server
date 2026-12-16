# -*- coding: utf-8 -*-
"""安全设置序列化器按设置域拆分的导入面 / 实现归属守护。

``settings/serializers/security.py``（原 443 行）按「登录 / 账号 / MFA / 验证码」
拆成同级模块，门面只做再导出。拆分是纯搬运（字段与 validate 逐字节等价），
因此本用例锁定对外可观察面不漂移：

- 旧路径 ``from settings.serializers.security import ...`` 的全部名字仍可取到；
- 每个名字都是其归属模块里的同一对象（门面不得另存一份）；
- 登录 / 账号两区段的类集合与拆分前一致（硬编码清单，增删即失败）；
- 同一个类名不得在 security* 家族里定义两次（重复定义会掩盖真实实现）；
- 门面不再定义任何类 / 函数（实现回流门面即失败）；
- IP 组条目校验器与帮助文案仍在登录域，且登录限制字段仍引用它。

验证码 / MFA 区段的文件切分密度不在此锁定，只校验「定义唯一 + 导出同一对象」。
"""

import ast
import importlib
from pathlib import Path

import settings.serializers.security as security_module
from settings.serializers import security_account, security_login

MODULE = "settings.serializers.security"
PACKAGE_DIR = Path(__file__).resolve().parents[3] / "settings" / "serializers"

#: 拆分前 ``settings.serializers.security`` 的对外名字清单（不得增删 / 改序）
EXPECTED_ALL = [
    "CaptchaImagePreviewResponseSerializer",
    "CaptchaInteractivePreviewInSerializer",
    "CaptchaInteractivePreviewResponseSerializer",
    "SecurityBindEmailAuthSerializer",
    "SecurityBindPhoneAuthSerializer",
    "SecurityBlockIPSerializer",
    "SecurityCaptchaCodeSerializer",
    "SecurityCaptchaGeneralSerializer",
    "SecurityCaptchaInteractiveSerializer",
    "SecurityCaptchaRiskSerializer",
    "SecurityLoginAuthSerializer",
    "SecurityLoginLimitSerializer",
    "SecurityMFASerializer",
    "SecurityMonitorSerializer",
    "SecurityPasswordRuleSerializer",
    "SecurityRegisterAuthSerializer",
    "SecurityResetPasswordAuthSerializer",
    "SecurityVerifyCodeSerializer",
    "ip_group_child_validator",
    "ip_group_help_text",
    "login_ip_limit_time_help_text",
]

#: 本次拆分的两个区段：模块 -> 该模块必须承载的序列化器类（硬编码，漂移即失败）
LOGIN_CLASSES = {
    "SecurityPasswordRuleSerializer",
    "SecurityLoginLimitSerializer",
    "SecurityLoginAuthSerializer",
}
ACCOUNT_CLASSES = {
    "SecurityRegisterAuthSerializer",
    "SecurityResetPasswordAuthSerializer",
    "SecurityBindEmailAuthSerializer",
    "SecurityBindPhoneAuthSerializer",
    "SecurityBlockIPSerializer",
    "SecurityVerifyCodeSerializer",
}
PARTITIONS = {
    "settings.serializers.security_login": (security_login, LOGIN_CLASSES),
    "settings.serializers.security_account": (security_account, ACCOUNT_CLASSES),
}

#: 模块级（非类）名字的归属：搬迁后仍须能在旧路径取到
MODULE_LEVEL_NAMES = {
    "ip_group_child_validator": "settings.serializers.security_login",
    "ip_group_help_text": "settings.serializers.security_login",
    "login_ip_limit_time_help_text": "settings.serializers.security_login",
}


def _path_of(module_name: str) -> Path:
    return PACKAGE_DIR.joinpath(module_name.rsplit(".", 1)[-1]).with_suffix(".py")


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _top_level_names(tree: ast.Module, node_types: tuple[type, ...]) -> set[str]:
    return {node.name for node in tree.body if isinstance(node, node_types)}


def _bound_names(tree: ast.Module) -> set[str]:
    """模块级绑定的名字：类 / 函数 / 赋值（用于模块级辅助名字的归属判定）。"""
    names = set(_top_level_names(tree, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _family_modules() -> dict[str, Path]:
    """settings/serializers 下 security* 家族模块（门面 + 各区段）。"""
    return {f"settings.serializers.{path.stem}": path for path in sorted(PACKAGE_DIR.glob("security*.py"))}


def _class_definition_index() -> dict[str, list[str]]:
    """类名 -> 定义它的家族模块列表（>1 即重复定义）。"""
    index: dict[str, list[str]] = {}
    for module_name, path in _family_modules().items():
        for name in _top_level_names(_parse(path), (ast.ClassDef,)):
            index.setdefault(name, []).append(module_name)
    return index


def _binding_index() -> dict[str, list[str]]:
    """模块级绑定名字（类 / 函数 / 赋值）-> 所属家族模块列表。"""
    index: dict[str, list[str]] = {}
    for module_name, path in _family_modules().items():
        for name in _bound_names(_parse(path)):
            index.setdefault(name, []).append(module_name)
    return index


def _imported_modules(path: Path) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(_parse(path)):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


def test_legacy_import_surface_unchanged():
    assert security_module.__all__ == EXPECTED_ALL
    missing = [name for name in EXPECTED_ALL if not hasattr(security_module, name)]
    assert missing == []


def test_partitions_declare_the_expected_serializer_classes():
    for module_name, (_module, class_names) in PARTITIONS.items():
        defined = _top_level_names(_parse(_path_of(module_name)), (ast.ClassDef,))
        assert defined == class_names, f"{module_name} 类集合漂移：{defined ^ class_names}"


def test_exported_classes_have_exactly_one_definition():
    index = _class_definition_index()
    for name in EXPECTED_ALL:
        exported = getattr(security_module, name)
        if not isinstance(exported, type):
            continue
        owners = index.get(name, [])
        assert len(owners) == 1, f"{name} 在家族内定义次数为 {len(owners)}：{owners}"
        owner = owners[0]
        assert exported.__module__ == owner, f"{name} 的 __module__ 与定义处 {owner} 不一致"
        assert getattr(importlib.import_module(owner), name) is exported, f"{name} 导出对象非定义处同一对象"


def test_no_class_is_defined_twice_across_the_family():
    duplicated = {name: owners for name, owners in _class_definition_index().items() if len(owners) > 1}
    assert duplicated == {}


def test_facade_defines_no_implementation():
    tree = _parse(_path_of(MODULE))
    assert _top_level_names(tree, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) == set()
    # 模块级赋值面只剩 __all__（其余名字一律来自再导出）
    assigned = {target.id for node in tree.body if isinstance(node, ast.Assign) for target in node.targets}
    assert assigned == {"__all__"}


def test_module_level_helpers_live_in_login_partition():
    index = _binding_index()
    facade_functions = _top_level_names(_parse(_path_of(MODULE)), (ast.FunctionDef, ast.AsyncFunctionDef))
    for name, module_name in MODULE_LEVEL_NAMES.items():
        assert name not in facade_functions, f"{name} 不得回流门面"
        assert index.get(name) == [module_name], f"{name} 的定义归属漂移：{index.get(name)}"
        assert getattr(security_module, name) is getattr(importlib.import_module(module_name), name)


def test_login_limit_fields_still_use_the_ip_group_validator():
    fields = security_login.SecurityLoginLimitSerializer().fields
    for name in ("SECURITY_LOGIN_IP_WHITE_LIST", "SECURITY_LOGIN_IP_BLACK_LIST"):
        assert security_login.ip_group_child_validator in fields[name].child.validators
        assert fields[name].help_text == security_login.ip_group_help_text


def test_login_and_account_partitions_do_not_import_each_other():
    names = set(PARTITIONS)
    for module_name in names:
        imported = _imported_modules(_path_of(module_name))
        others = names - {module_name}
        assert not (imported & others), f"{module_name} 反向依赖：{sorted(imported & others)}"
