# -*- coding: utf-8 -*-
"""`system/utils/platform` 与 `system/services` 的分区边界守护。

分区口径见 `system/utils/platform/README.md`：本目录只留「通用读取适配 + 纯工具」，
按业务规则演进的读服务（权限三级预览与数据权限试算、功能裁剪影响面复算）与升级体检域
（迁移账本认领 + 列漂移）下沉 `system/services/`。本用例守护四件事：

1. 迁移后的模块只在 `services` 存在实现，旧路径不再可导入（禁止双实现）；
2. 迁移不改变对外 API 形状（各模块的再导出名 / 自身定义的公开符号逐项比对）；
3. 全仓不再残留旧路径 import——陈旧引用只在运行到那条分支时才炸，常规用例看不见；
4. 工具目录的 README 归属清单与实际文件一一对应（漏登记 / 登记已迁出都会被拦下）。
"""

from __future__ import annotations

import importlib.util
import inspect
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
PLATFORM_DIR = REPO_ROOT / "system" / "utils" / "platform"
SERVICES_DIR = REPO_ROOT / "system" / "services"

#: 已下沉 services 的模块：旧模块名 -> 新位置（包目录 / 单文件）
MOVED = {
    "permission_preview": "permission_preview",
    "module_impact": "module_impact.py",
    "migration_ledger": "migration_ledger.py",
    "schema_drift": "schema_drift.py",
}

#: 扫描陈旧引用时跳过的目录（依赖 / 产物 / 运行时数据）
SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", "static", "media", "data", "htmlcov"}

#: `permission_preview` 对外再导出面（迁移前后必须完全一致）
PREVIEW_PUBLIC_API = {
    "DEPT_PREVIEW_NOTES",
    "POST_PREVIEW_NOTES",
    "PREVIEW_USER_SAMPLE_LIMIT",
    "PREVIEW_VALUE_NAME_LIMIT",
    "TRIAL_SAMPLE_LIMIT",
    "decode_data_permission",
    "decode_rule",
    "get_dept_preview",
    "get_post_preview",
    "get_role_preview",
    "get_trial_candidates",
    "get_user_api_permissions",
    "get_user_data_permissions",
    "get_user_field_matrix",
    "get_user_menu_queryset_for_preview",
    "get_user_preview",
    "run_data_trial",
    "run_field_trial",
}

#: 迁移账本服务的公开面（函数 / 类 + 常量分开比对）
MIGRATION_LEDGER_CALLABLES = {
    "LedgerError",
    "collect_ledger",
    "collect_migration_ledger",
    "collect_schema_ledger",
    "evaluate_ledger",
    "legacy_chain_records",
    "owned_apps",
    "reconcile",
}
MIGRATION_LEDGER_CONSTANTS = {"LEGACY_4X_CHAIN", "PRE_SPLIT_TABLES", "VERDICTS"}

#: 列漂移体检的公开面
SCHEMA_DRIFT_CALLABLES = {
    "bounded_varchar_fields",
    "collect_column_drift",
    "column_lengths_in_database",
    "columns_changed_by_pending",
}


def test_moved_modules_live_only_in_services():
    """迁移后的模块只在 services 有实现，工具目录不留同名副本。"""
    for name, target in MOVED.items():
        assert (SERVICES_DIR / target).exists(), f"{name} 应位于 system/services/{target}"
        assert not (PLATFORM_DIR / name).exists(), f"system/utils/platform/{name}/ 应已迁出"
        assert not (PLATFORM_DIR / f"{name}.py").exists(), f"system/utils/platform/{name}.py 应已迁出"
        assert importlib.util.find_spec(f"system.utils.platform.{name}") is None


def test_permission_preview_public_api_unchanged():
    """迁移动路径不改 API：再导出名与被迁移前完全一致。"""
    from system.services import permission_preview

    assert set(permission_preview.__all__) == PREVIEW_PUBLIC_API
    missing = [name for name in PREVIEW_PUBLIC_API if not hasattr(permission_preview, name)]
    assert missing == []


def test_module_impact_readable_from_services():
    """功能裁剪影响面预演经 services 提供服务入口（管理命令消费同一实现）。"""
    from system.services.module_impact import module_impact

    assert callable(module_impact)


def _defined_public_symbols(module):
    """模块自身定义的公开函数 / 类（排除 import 进来的符号）。"""
    return {
        name
        for name, value in inspect.getmembers(module)
        if not name.startswith("_")
        and getattr(value, "__module__", None) == module.__name__
        and (inspect.isfunction(value) or inspect.isclass(value))
    }


def test_upgrade_services_public_api_unchanged():
    """升级体检域两个服务迁移后对外符号集合不变（不多不少）。"""
    from system.services import migration_ledger, schema_drift

    assert _defined_public_symbols(migration_ledger) == MIGRATION_LEDGER_CALLABLES
    for constant in MIGRATION_LEDGER_CONSTANTS:
        assert hasattr(migration_ledger, constant), f"migration_ledger 缺少常量 {constant}"
    assert _defined_public_symbols(schema_drift) == SCHEMA_DRIFT_CALLABLES


def _stale_references(tokens: list[str]) -> list[str]:
    offenders = []
    for path in REPO_ROOT.rglob("*.py"):
        if SKIP_DIRS.intersection(path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:  # 极少数带本地编码的脚本不参与扫描
            continue
        offenders.extend(f"{path.relative_to(REPO_ROOT)}: {token}" for token in tokens if token in text)
    return offenders


def test_no_stale_import_of_moved_paths():
    """全仓不再引用旧路径（含测试里的惰性 import 与 monkeypatch 目标串）。"""
    tokens = [f"system.utils.platform.{name}" for name in MOVED]
    assert _stale_references(tokens) == []


def test_readme_registry_covers_every_platform_module():
    """工具目录 README 的归属清单与实际文件双向一致（漏登记 / 残留登记都算失败）。"""
    text = (PLATFORM_DIR / "README.md").read_text(encoding="utf-8")
    # 「留在本目录」两张表：登记集合必须与目录内文件一一对应
    in_place = text.split("### 只读查询型")[1].split("### 按域迁出")[0]
    listed = set(re.findall(r"^\| `([a-z_]+\.[a-z]+|[a-z_]+/)`", in_place, re.MULTILINE))
    actual = {
        path.name
        for path in PLATFORM_DIR.iterdir()
        if path.name not in {"__init__.py", "README.md", "__pycache__"} and (path.suffix == ".py" or path.is_dir())
    }
    assert actual - listed == set(), f"未在 README 登记的模块：{sorted(actual - listed)}"
    assert listed - actual == set(), f"README 登记但已不在本目录：{sorted(listed - actual)}"


def test_readme_migrated_targets_exist():
    """「服务型（已下沉）」表的迁移目标路径必须真实存在（禁止登记悬浮路径与双实现）。"""
    text = (PLATFORM_DIR / "README.md").read_text(encoding="utf-8")
    moved = text.split("### 服务型")[1].split("### 只读查询型")[0]
    targets = re.findall(r"\*\*已迁\*\* `([^`]+)`", moved)
    assert targets, "服务型表应至少登记一个已迁模块"
    missing = [target for target in targets if not (REPO_ROOT / target).exists()]
    assert missing == [], f"README 登记的迁移目标不存在：{missing}"
