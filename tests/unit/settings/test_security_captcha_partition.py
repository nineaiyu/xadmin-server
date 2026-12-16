# -*- coding: utf-8 -*-
"""验证码设置序列化器按题型 / 职责拆分的导入面 / 实现归属守护。

``settings/serializers/security_captcha.py``（原 453 行）按「总配置与图片 / 交互式
（含预览契约）/ 风险策略」拆成三个同级模块，门面只保留总配置与图片验证码并再导出
全部名字。拆分是纯搬运（类体逐字节等价），因此本用例锁定对外可观察面不漂移：

- 旧路径 ``from settings.serializers.security_captcha import ...`` 的全部 ``__all__``
  名字仍可取到，且 ``settings.serializers.security`` 的再导出链路照旧；
- 每个名字都是其归属模块里的同一对象（门面不得另存一份）；
- 三个模块的类集合与拆分前一致（硬编码清单，增删即失败）；
- 同一个类名不得在 ``settings/serializers`` 包内定义两次（防双实现漂移）；
- 门面只定义自己承载的类，不回流已搬走的实现；
- 依赖单向：下游模块不得反向依赖门面，两个下游模块互不依赖；
- 门面行数保持在本轮拆分目标以内（≤ 250 行）。
"""

import ast
import importlib
from pathlib import Path

import settings.serializers.security as security_module
import settings.serializers.security_captcha as captcha_module
from settings.serializers import security_captcha_interactive, security_captcha_risk

MODULE = "settings.serializers.security_captcha"
REPO_ROOT = Path(__file__).resolve().parents[3]

#: 拆分前 ``security_captcha`` 的对外名字清单（不得增删 / 改序）
EXPECTED_ALL = [
    "CaptchaImagePreviewDataSerializer",
    "CaptchaImagePreviewResponseSerializer",
    "CaptchaInteractivePreviewDataSerializer",
    "CaptchaInteractivePreviewInSerializer",
    "CaptchaInteractivePreviewResponseSerializer",
    "SecurityCaptchaCodeSerializer",
    "SecurityCaptchaGeneralSerializer",
    "SecurityCaptchaInteractiveSerializer",
    "SecurityCaptchaRiskSerializer",
]

#: ``settings.serializers.security`` 门面经验证码模块再导出、且必须仍可取到的名字
SECURITY_FACADE_NAMES = (
    "CaptchaImagePreviewResponseSerializer",
    "CaptchaInteractivePreviewInSerializer",
    "CaptchaInteractivePreviewResponseSerializer",
    "SecurityCaptchaCodeSerializer",
    "SecurityCaptchaGeneralSerializer",
    "SecurityCaptchaInteractiveSerializer",
    "SecurityCaptchaRiskSerializer",
)

#: 区段模块 -> （模块对象, 该类自己承载的类清单）
PARTITIONS = {
    "settings.serializers.security_captcha": (
        captcha_module,
        (
            "SecurityCaptchaGeneralSerializer",
            "SecurityCaptchaCodeSerializer",
            "CaptchaImagePreviewDataSerializer",
            "CaptchaImagePreviewResponseSerializer",
        ),
    ),
    "settings.serializers.security_captcha_interactive": (
        security_captcha_interactive,
        (
            "SecurityCaptchaInteractiveSerializer",
            "CaptchaInteractivePreviewInSerializer",
            "CaptchaInteractivePreviewDataSerializer",
            "CaptchaInteractivePreviewResponseSerializer",
        ),
    ),
    "settings.serializers.security_captcha_risk": (
        security_captcha_risk,
        ("SecurityCaptchaRiskSerializer",),
    ),
}

#: 下游区段（门面单向依赖它们）
CHILD_MODULES = {
    "settings.serializers.security_captcha_interactive",
    "settings.serializers.security_captcha_risk",
}

#: 拆分目标：门面行数上限
FACADE_MAX_LINES = 250

SERIALIZERS_DIR = REPO_ROOT / "settings" / "serializers"


def _path_of(module_name: str) -> Path:
    return REPO_ROOT.joinpath(*module_name.split(".")).with_suffix(".py")


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _class_names(path: Path) -> set[str]:
    return {node.name for node in _parse(path).body if isinstance(node, ast.ClassDef)}


def _imported_modules(path: Path) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(_parse(path)):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


def test_legacy_import_surface_unchanged():
    assert captcha_module.__all__ == EXPECTED_ALL
    missing = [name for name in EXPECTED_ALL if not hasattr(captcha_module, name)]
    assert missing == []
    # settings.serializers.security 的再导出链路照旧
    assert [name for name in SECURITY_FACADE_NAMES if not hasattr(security_module, name)] == []


def test_reexported_names_are_the_same_objects():
    for module_name, (module, class_names) in PARTITIONS.items():
        for name in class_names:
            assert getattr(captcha_module, name) is getattr(module, name), f"{name} 不是 {module_name} 的同一对象"


def test_serializer_classes_report_their_partition_module():
    for module_name, (_module, class_names) in PARTITIONS.items():
        for name in class_names:
            assert getattr(captcha_module, name).__module__ == module_name, f"{name} 的实现不在 {module_name}"


def test_each_partition_declares_the_expected_classes():
    for module_name, (_module, class_names) in PARTITIONS.items():
        defined = _class_names(_path_of(module_name))
        assert defined == set(class_names), f"{module_name} 类集合漂移：{sorted(defined ^ set(class_names))}"


def test_no_class_is_defined_twice_in_the_package():
    owners: dict[str, list[str]] = {}
    for path in sorted(SERIALIZERS_DIR.glob("*.py")):
        for name in _class_names(path):
            if name in EXPECTED_ALL:
                owners.setdefault(name, []).append(path.name)
    duplicated = {name: files for name, files in owners.items() if len(files) > 1}
    assert duplicated == {}
    assert sorted(owners) == EXPECTED_ALL


def test_facade_keeps_only_its_own_implementation():
    facade_classes = _class_names(_path_of(MODULE))
    for module_name, (_module, class_names) in PARTITIONS.items():
        if module_name == MODULE:
            continue
        # 已搬走的实现不得回流门面
        assert not (facade_classes & set(class_names)), f"实现回流门面：{sorted(facade_classes & set(class_names))}"
    # 门面自身也不得新增未登记的类
    assert facade_classes == set(PARTITIONS[MODULE][1])


def test_dependency_direction_is_one_way():
    facade_imports = _imported_modules(_path_of(MODULE))
    assert CHILD_MODULES <= facade_imports, f"门面缺少下游依赖：{sorted(CHILD_MODULES - facade_imports)}"
    for module_name in CHILD_MODULES:
        imported = _imported_modules(_path_of(module_name))
        assert MODULE not in imported, f"{module_name} 反向依赖门面（循环导入）"
        assert not (imported & (CHILD_MODULES - {module_name})), (
            f"{module_name} 依赖同级下游：{sorted(imported & (CHILD_MODULES - {module_name}))}"
        )


def test_facade_stays_within_line_budget():
    lines = len(_path_of(MODULE).read_text(encoding="utf-8").splitlines())
    assert lines <= FACADE_MAX_LINES, f"门面 {lines} 行，超过拆分目标 {FACADE_MAX_LINES} 行"


def test_risk_validate_still_guarded_from_old_path():
    """跨字段校验经由旧路径导入的类照旧生效（搬运未改校验行为）。"""
    from settings.serializers.security_captcha import SecurityCaptchaRiskSerializer

    assert (
        SecurityCaptchaRiskSerializer
        is importlib.import_module("settings.serializers.security_captcha_risk").SecurityCaptchaRiskSerializer
    )
    serializer = SecurityCaptchaRiskSerializer(data={"CAPTCHA_FAIL_STEP": "3,8"}, partial=True)
    assert not serializer.is_valid()
    assert "CAPTCHA_FAIL_STEP" in serializer.errors
