# -*- coding: utf-8 -*-
"""验证码服务三段拆分的导入面 / 实现归属守护。

``captcha.services``（原 485 行）按「挑战 / 校验 / 票据」拆成
``services_challenge`` / ``services_verify`` / ``services_ticket`` 三个 mixin 模块，
门面只做多继承组合与再导出。拆分是纯搬运（方法体逐字节等价），因此本用例锁定
对外可观察面不漂移：

- 旧路径 ``from captcha.services import ...`` 的全部 ``__all__`` 名字仍可取到；
- ``InteractiveCaptcha`` 的 ``__module__`` 仍是 ``captcha.services``（排障 / 日志 /
  monkeypatch 目标按模块名定位）；
- 三个 mixin 在 MRO 中，且每组方法 ``__module__`` 指向新模块（实现只有一处，防双实现漂移）；
- 方法集合与拆分前完全一致（硬编码清单，新增 / 漏搬都会失败）；
- 门面不再定义任何函数 / 方法（实现回流门面即失败）；
- ``_attempts`` 只在校验模块、``_build_payload`` 只在挑战模块，三个 mixin 互不依赖；
- 既有用例对 ``captcha.services.InteractiveCaptcha.consume_ticket`` 的 patch 仍命中。
"""

import ast
import importlib
from pathlib import Path

import captcha.services as services_module
from captcha.services import InteractiveCaptcha
from captcha.services_challenge import ChallengeMixin
from captcha.services_ticket import TicketMixin
from captcha.services_verify import VerifyMixin

MODULE = "captcha.services"
REPO_ROOT = Path(__file__).resolve().parents[3]

#: 拆分前 ``captcha.services.__all__`` 原样清单（对外导入面不得增删 / 改序）
EXPECTED_ALL = [
    "CaptchaInvalidError",
    "CaptchaServiceError",
    "InteractiveCaptcha",
    "build_captcha_meta",
    "enabled_captcha_types",
    "preview_image_captcha",
    "preview_interactive_challenge",
]

#: 拆分前 ``InteractiveCaptcha`` 的方法集合（硬编码：方法增删即失败）
CHALLENGE_METHODS = {"challenge", "_challenge_result"}
VERIFY_METHODS = {
    "verify",
    "_verify_unlocked",
    "_validate_action",
    "_verify_failure_reason",
    "_verify_failed",
    "_verify_passed",
}
TICKET_METHODS = {"consume_ticket", "audio"}
ALL_METHODS = CHALLENGE_METHODS | VERIFY_METHODS | TICKET_METHODS

#: 分包模块 -> （mixin 类名, 该类应有的方法集合）
PARTITIONS = {
    "captcha.services_challenge": ("ChallengeMixin", CHALLENGE_METHODS),
    "captcha.services_verify": ("VerifyMixin", VERIFY_METHODS),
    "captcha.services_ticket": ("TicketMixin", TICKET_METHODS),
}

#: 模块级私有函数的归属（拆分前同在 services，现各归其域）
MODULE_FUNCTIONS = {"_attempts": "captcha.services_verify", "_build_payload": "captcha.services_challenge"}


def _path_of(module_name: str) -> Path:
    module = importlib.import_module(module_name)
    assert module.__file__ is not None, module_name
    return Path(module.__file__)


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _class_methods(path: Path, class_name: str) -> set[str]:
    """类体内定义的方法名集合（不含继承来的）。"""
    for node in _parse(path).body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {child.name for child in node.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))}
    raise AssertionError(f"{path.name} 缺少类 {class_name}")


def _imported_modules(path: Path) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(_parse(path)):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


def test_legacy_import_surface_unchanged():
    assert services_module.__all__ == EXPECTED_ALL
    missing = [name for name in EXPECTED_ALL if not hasattr(services_module, name)]
    assert missing == []


def test_reexported_names_come_from_their_own_modules():
    # 门面只再导出（同一对象），不得另行定义第二份
    from captcha.errors import CaptchaInvalidError, CaptchaServiceError
    from captcha.meta import (
        build_captcha_meta,
        enabled_captcha_types,
        preview_image_captcha,
        preview_interactive_challenge,
    )

    assert services_module.CaptchaInvalidError is CaptchaInvalidError
    assert services_module.CaptchaServiceError is CaptchaServiceError
    assert services_module.build_captcha_meta is build_captcha_meta
    assert services_module.enabled_captcha_types is enabled_captcha_types
    assert services_module.preview_image_captcha is preview_image_captcha
    assert services_module.preview_interactive_challenge is preview_interactive_challenge


def test_facade_class_keeps_module_and_composes_mixins():
    assert InteractiveCaptcha.__module__ == MODULE
    mro = InteractiveCaptcha.__mro__
    for mixin in (ChallengeMixin, VerifyMixin, TicketMixin):
        assert mixin in mro, mixin.__name__
    # 组合顺序即 MRO：挑战 -> 校验 -> 票据（同名方法若出现，前者优先）
    assert mro.index(ChallengeMixin) < mro.index(VerifyMixin) < mro.index(TicketMixin)
    assert InteractiveCaptcha.__doc__ is not None
    assert (
        InteractiveCaptcha.__doc__.splitlines()[0]
        == "交互式验证码编排：生成挑战 -> 服务端校验 -> 签发一次性签名 ticket。"
    )


def test_each_method_is_defined_in_its_partition_module():
    for module_name, (_class_name, methods) in PARTITIONS.items():
        for name in methods:
            assert getattr(InteractiveCaptcha, name).__module__ == module_name, name


def test_method_sets_match_pre_split_definition():
    collected: dict[str, set[str]] = {}
    for module_name, (class_name, expected) in PARTITIONS.items():
        path = _path_of(module_name)
        assert path.is_file(), path
        defined = _class_methods(path, class_name)
        assert defined == expected, f"{module_name}.{class_name} 方法集合漂移：{defined ^ expected}"
        collected[module_name] = defined
    # 同一方法不得在两处定义（否则 MRO 掩盖真实实现）
    all_defined = set().union(*collected.values())
    assert all_defined == ALL_METHODS
    assert sum(len(names) for names in collected.values()) == len(ALL_METHODS)


def test_facade_defines_no_implementation():
    path = _path_of(MODULE)
    tree = _parse(path)
    assert [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))] == []
    assert _class_methods(path, "InteractiveCaptcha") == set()
    # 类名只在门面出现一次（门面即唯一组合点）
    assert len([node for node in tree.body if isinstance(node, ast.ClassDef)]) == 1


def test_module_level_helpers_live_in_their_own_partition():
    for name, module_name in MODULE_FUNCTIONS.items():
        assert not hasattr(services_module, name), f"{name} 不得回流门面"
        module = importlib.import_module(module_name)
        assert callable(getattr(module, name)), f"{module_name}.{name} 缺失"
        assert getattr(module, name).__module__ == module_name


def test_mixins_do_not_depend_on_each_other():
    for module_name in PARTITIONS:
        imported = _imported_modules(_path_of(module_name))
        others = {name for name in PARTITIONS if name != module_name}
        assert not (imported & others), f"{module_name} 反向依赖：{sorted(imported & others)}"


def test_facade_patch_target_still_intercepts(monkeypatch):
    """既有用例 patch ``captcha.services.InteractiveCaptcha.consume_ticket`` 仍须命中。"""

    def _always_true(self, *args, **kwargs):
        return True

    monkeypatch.setattr("captcha.services.InteractiveCaptcha.consume_ticket", _always_true)
    service = InteractiveCaptcha()
    assert service.consume_ticket("any-ticket", "login") is True
    assert InteractiveCaptcha.consume_ticket is _always_true
    monkeypatch.undo()
    assert InteractiveCaptcha.consume_ticket is TicketMixin.consume_ticket
