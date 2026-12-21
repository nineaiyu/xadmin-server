# -*- coding: utf-8 -*-
"""CI 静态门禁脚本自身的行为测试。

门禁脚本是 CI 的「裁判」：判定逻辑出错时全体假绿/假红且无人察觉，因此其
关键分支（违例识别、allowlist 豁免、方向规则、台账双向漂移、基线只减不增）
必须有自己的守护用例。脚本不是包，经 importlib 按路径加载，用 tmp_path
构造迷你仓库树并 monkeypatch 模块级 REPO_ROOT/APPS 等常量，保持用例封闭。
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"


def load_gate(module_name: str, script_name: str):
    """按路径加载 scripts/ 下的门禁脚本为独立模块（脚本无包结构）。"""
    spec = importlib.util.spec_from_file_location(module_name, SCRIPTS / f"{script_name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# check_legacy_mechanisms.py
# ---------------------------------------------------------------------------


@pytest.fixture
def legacy(tmp_path):
    """加载旧机制残留门禁并返回 (模块, 临时仓库根)。"""

    module = load_gate("legacy_gate_under_test", "check_legacy_mechanisms")
    return module, tmp_path


class TestLegacyMechanisms:
    def test_clean_tree_passes(self, legacy):
        module, root = legacy
        write(root, "apps/acme/xadmin.json", '{"schemaVersion": 2, "id": "acme"}\n')
        write(root, "apps/acme/__init__.py", "")
        write(root, "docs/guide/plugin.md", "使用 `python manage.py xadmin package install <dir>`。\n")
        write(root, "scripts/run.sh", "python manage.py xadmin module list\n")

        assert module.scan(root) == []

    def test_deleted_legacy_file_is_flagged(self, legacy):
        module, root = legacy
        write(root, "packages/xadmin-common/common/core/plugin_manifest.py", "")

        violations = module.scan(root)

        assert any("plugin_manifest.py" in item and "仍存在" in item for item in violations)

    def test_import_of_deleted_module_is_flagged(self, legacy):
        module, root = legacy
        write(
            root,
            "apps/acme/views.py",
            "from common.core.plugin_manifest import load_manifest\n",
        )
        write(
            root,
            "tests/test_x.py",
            "import common.core.package.legacy\n",
        )

        violations = module.scan(root)

        assert any("apps/acme/views.py:1" in item for item in violations)
        assert any("tests/test_x.py:1" in item for item in violations)

    def test_deleted_adapter_symbol_is_flagged(self, legacy):
        module, root = legacy
        write(root, "apps/acme/views.py", "value = v2_to_plugin_manifest(package)\n")

        violations = module.scan(root)

        assert any("v2_to_plugin_manifest" in item for item in violations)

    def test_v1_manifest_file_is_flagged(self, legacy):
        module, root = legacy
        write(root, "apps/acme/plugin.json", "{}\n")

        violations = module.scan(root)

        assert any("v1 清单文件" in item for item in violations)

    def test_old_command_references_are_flagged_in_code_and_docs(self, legacy):
        module, root = legacy
        write(root, "scripts/run.sh", "python manage.py plugin_install ./demo\n")
        write(root, "docs/guide/plugin.md", "先跑 python manage.py plugin_create demo\n")
        write(root, "docs/guide/old.md", "清单是 plugin.json，入口点是 xadmin.plugins\n")

        violations = module.scan(root)

        assert any("scripts/run.sh:1" in item for item in violations)
        assert any("docs/guide/plugin.md:1" in item for item in violations)
        assert any("docs/guide/old.md" in item and "plugin.json" in item for item in violations)
        assert any("docs/guide/old.md" in item and "xadmin.plugins" in item for item in violations)

    def test_docs_site_old_command_references_are_flagged(self, legacy):
        module, tmp = legacy
        root = tmp / "xadmin-server"
        docs_root = root.parent / "xadmin-docs"
        write(docs_root, "advanced/module-trim.md", "python manage.py modules --impact\n")
        write(docs_root, "advanced/plugin.md", "清单是 plugin.json\n")

        violations = module.scan(root)

        assert any("../xadmin-docs/advanced/module-trim.md:1" in item for item in violations)
        assert any("../xadmin-docs/advanced/plugin.md:1" in item for item in violations)

    def test_missing_docs_site_is_skipped(self, legacy):
        module, tmp = legacy
        root = tmp / "xadmin-server"
        assert not (root.parent / "xadmin-docs").exists()
        write(root, "docs/guide/plugin.md", "使用 `python manage.py xadmin module list`。\n")

        assert module.scan(root) == []

    def test_history_docs_and_self_are_excluded(self, legacy):
        module, root = legacy
        write(root, "docs/plans/old.md", "历史记录：python manage.py plugin_install demo / plugin.json\n")
        write(root, "docs/adr/ADR-104.md", "历史决策：plugin_create\n")
        write(root, "CHANGELOG.md", "旧版本：plugin_list\n")
        write(root, "scripts/check_legacy_mechanisms.py", "plugin_install plugin.json\n")
        write(root, "tests/unit/scripts/test_gate_scripts.py", "plugin_create\n")

        assert module.scan(root) == []

    def test_call_command_modules_reference_is_flagged(self, legacy):
        module, root = legacy
        write(root, "apps/acme/tests.py", 'call_command("modules")\n')

        violations = module.scan(root)

        assert any("apps/acme/tests.py:1" in item for item in violations)

    def test_removed_modules_legacy_layer_is_flagged(self, legacy):
        module, root = legacy
        write(root, "packages/xadmin-common/common/core/modules/legacy.py", "")
        write(root, "packages/xadmin-common/common/core/modules/scaffold.py", "render_modules_source()\n")
        write(root, "docs/guide/module.md", "旧 `{app}/modules.py` 兼容读取。\n")

        violations = module.scan(root)

        assert any("modules/legacy.py" in item and "仍存在" in item for item in violations)
        assert any("modules/scaffold.py:1" in item for item in violations)
        assert any("docs/guide/module.md:1" in item for item in violations)

    def test_removed_capability_module_and_symbols_are_flagged(self, legacy):
        module, root = legacy
        write(root, "packages/xadmin-common/common/core/capability.py", "")
        write(root, "apps/acme/views.py", "from common.core.capability import register_capability\n")
        write(root, "apps/acme/legacy.py", "hub.provide_capability('a.b', fn)\n")
        write(root, "docs/guide/plugin.md", "旧 API：`register_capability` / `@capability` / `capability.register`\n")

        violations = module.scan(root)

        assert any("common/core/capability.py" in item and "仍存在" in item for item in violations)
        assert any("apps/acme/views.py:1" in item for item in violations)
        assert any("apps/acme/legacy.py:1" in item for item in violations)
        doc_hits = [item for item in violations if "docs/guide/plugin.md:1" in item]
        assert len(doc_hits) == 1

    def test_runtime_capabilities_declaration_is_not_flagged(self, legacy):
        module, root = legacy
        write(
            root,
            "apps/acme/xadmin.json",
            '{"schemaVersion": 2, "id": "acme", "runtime": {"capabilities": ["routes", "menus"]}}\n',
        )
        write(root, "apps/acme/apps.py", 'RUNTIME_CAPABILITIES = ("routes", "menus")\n')
        write(root, "docs/guide/plugin.md", "清单的 `runtime.capabilities` 是运行时通道能力声明。\n")

        assert module.scan(root) == []


# ---------------------------------------------------------------------------
# check_ledger_ids.py
# ---------------------------------------------------------------------------


@pytest.fixture
def cli():
    return load_gate("cli_gate_under_test", "check_ledger_ids")


class TestLedgerIds:
    @pytest.mark.parametrize(
        "token",
        ["ADR-090", "T03-01", "O10-2", "TG-3", "FE-DATA-P1-04", "LOG-P1-01", "ROB-APPR-P2-01", "C-03"],
    )
    def test_ledger_forms_are_detected(self, cli, token):
        assert any(pattern.search(token) for pattern in cli.LEDGER_PATTERNS), token

    @pytest.mark.parametrize("text", ["P1-01", "HTTP-200", "C-3PO", "ADR"])
    def test_normal_text_not_matched(self, cli, text):
        assert not any(pattern.search(text) for pattern in cli.LEDGER_PATTERNS), text


# ---------------------------------------------------------------------------
# check_cross_app_imports.py
# ---------------------------------------------------------------------------


@pytest.fixture
def xcai(tmp_path, monkeypatch):
    """加载跨 app 门禁脚本并把扫描根指向 tmp 仓库树（默认 alpha/beta 两 app）。"""
    module = load_gate("xcai_gate_under_test", "check_cross_app_imports")
    for dirname in ("alpha", "beta"):
        (tmp_path / dirname).mkdir()
        (tmp_path / dirname / "apps.py").write_text("")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    # system 纳入 APPS：框架层方向规则的用例需要它作为「业务 app」参与判定
    monkeypatch.setattr(module, "APPS", {"alpha", "beta", "system"})
    monkeypatch.setattr(module, "SCAN_DIRS", ["alpha", "beta"])
    monkeypatch.setattr(module, "ALLOWLIST", {})
    monkeypatch.setattr(module, "CONTRACT_SEAMS", {})
    # 单缝出口：路径名判定，与 tmp 树中是否真有该文件无关
    monkeypatch.setattr(module, "CONTRACTS_MODULE", "packages/xadmin-common/common/contracts.py")
    return module


def write(tmp_path: Path, rel: str, text: str) -> None:
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


class TestCrossAppImports:
    def test_discover_apps_by_apps_py_convention(self, xcai, tmp_path):
        (tmp_path / "gamma").mkdir()
        (tmp_path / "gamma" / "apps.py").write_text("")
        (tmp_path / "plain").mkdir()
        assert xcai.discover_apps() == {"alpha", "beta", "gamma"}

    def test_discover_apps_includes_workspace_members(self, xcai, tmp_path):
        write(tmp_path, "packages/xadmin-gamma/gamma/apps.py", "")
        assert xcai.discover_apps() == {"alpha", "beta", "gamma"}

    def test_workspace_app_cross_import_flagged(self, xcai, tmp_path):
        write(tmp_path, "packages/xadmin-gamma/gamma/apps.py", "")
        write(tmp_path, "packages/xadmin-gamma/gamma/views.py", "from beta.models import Book\n")
        xcai.APPS.add("gamma")
        xcai.SCAN_DIRS.append("packages/xadmin-gamma/gamma")
        violations = xcai.scan()
        assert [(rel, line) for rel, line, _stmt in violations] == [("packages/xadmin-gamma/gamma/views.py", 1)]

    def test_cross_app_module_import_flagged(self, xcai, tmp_path):
        write(tmp_path, "alpha/views/x.py", "from beta.models import Book\n")
        violations = xcai.scan()
        assert len(violations) == 1
        rel, line, stmt = violations[0]
        assert rel == "alpha/views/x.py"
        assert line == 1
        assert "from beta.models" in stmt  # group(0) 截至模块关键字，不含导入名

    def test_same_app_and_function_level_import_allowed(self, xcai, tmp_path):
        write(
            tmp_path,
            "alpha/views/y.py",
            "from alpha.models import Book\n\n\ndef f():\n    from beta.models import Other\n    return Other\n",
        )
        assert xcai.scan() == []

    def test_allowlist_entry_skipped(self, xcai, tmp_path):
        write(tmp_path, "alpha/views/x.py", "from beta.models import Book\n")
        monkey_target = xcai
        monkey_target.ALLOWLIST.update({"alpha/views/x.py": "演示原因"})
        assert xcai.scan() == []

    def test_non_app_source_dirs_not_scanned(self, xcai, tmp_path):
        # ops/server 在 SCAN_DIRS 里但不是业务 app：其中的模块级跨 import 不判违例
        write(tmp_path, "ops/helper.py", "from beta.models import Book\n")
        assert xcai.scan() == []

    def test_migrations_and_tests_excluded(self, xcai, tmp_path):
        write(tmp_path, "alpha/migrations/0001_initial.py", "from beta.models import Book\n")
        write(tmp_path, "alpha/tests/test_x.py", "from beta.models import Book\n")
        assert xcai.scan() == []

    def test_import_module_form_flagged(self, xcai, tmp_path):
        write(tmp_path, "alpha/views/z.py", "import beta.serializers as bs\n")
        assert len(xcai.scan()) == 1


class TestFrameworkDirection:
    """common（框架层）→ 业务 app 单缝收敛：唯一出口 packages/xadmin-common/common/contracts.py。"""

    FRAMEWORK_FILE = "packages/xadmin-common/common/foo.py"

    def test_direct_model_import_violation(self, xcai, tmp_path):
        write(tmp_path, self.FRAMEWORK_FILE, "from system.models import UserInfo\n")
        violations, _ = xcai.scan_framework_direction()
        assert any("须统一经 packages/xadmin-common/common/contracts.py" in msg for _, _, msg in violations)

    def test_services_import_outside_contracts_flagged_even_if_registered(self, xcai, tmp_path):
        # 单缝规则的 precedence：缝登记只对 contracts.py 生效，其余文件登记了也违例
        write(tmp_path, self.FRAMEWORK_FILE, "from system.services import getSomething\n")
        xcai.CONTRACT_SEAMS.update({self.FRAMEWORK_FILE: {"system.services": "历史登记"}})
        violations, _ = xcai.scan_framework_direction()
        assert any("须统一经 packages/xadmin-common/common/contracts.py" in msg for _, _, msg in violations)

    def test_contracts_registered_seam_passes(self, xcai, tmp_path):
        write(
            tmp_path,
            "packages/xadmin-common/common/contracts.py",
            '_CONTRACT_PROVIDERS = {\n    "X": ("system.services", "原因"),\n}\n',
        )
        xcai.CONTRACT_SEAMS.update({"packages/xadmin-common/common/contracts.py": {"system.services": "测试缝"}})
        violations, _ = xcai.scan_framework_direction()
        assert violations == []

    def test_contracts_unregistered_seam_violation(self, xcai, tmp_path):
        write(
            tmp_path,
            "packages/xadmin-common/common/contracts.py",
            '_CONTRACT_PROVIDERS = {\n    "X": ("system.services", "原因"),\n}\n',
        )
        violations, _ = xcai.scan_framework_direction()
        assert any("未登记的契约缝 system.services" in msg for _, _, msg in violations)

    def test_contracts_registered_seam_drift_detected(self, xcai, tmp_path):
        # 台账登记了缝但白名单里已无该提供方：双向漂移必须报
        write(
            tmp_path,
            "packages/xadmin-common/common/contracts.py",
            '_CONTRACT_PROVIDERS = {"X": ("system.services", "r")}\n',
        )
        xcai.CONTRACT_SEAMS.update({"packages/xadmin-common/common/contracts.py": {"approval.services": "已迁移的缝"}})
        violations, _ = xcai.scan_framework_direction()
        assert any("登记的契约缝 approval.services 已不存在" in msg for _, _, msg in violations)

    def test_contracts_module_level_import_still_shape_checked(self, xcai, tmp_path):
        # contracts.py 自身的模块级 import 仍受「仅 *.services」+ 登记约束
        write(tmp_path, "packages/xadmin-common/common/contracts.py", "from system.models import UserInfo\n")
        violations, _ = xcai.scan_framework_direction()
        assert any("框架层须经" in msg for _, _, msg in violations)

    def test_lazy_import_is_observation_not_violation(self, xcai, tmp_path):
        write(
            tmp_path,
            self.FRAMEWORK_FILE,
            "import os\n\n\ndef f():\n    from system.services import getSomething\n    return getSomething\n",
        )
        violations, observations = xcai.scan_framework_direction()
        assert violations == []
        assert observations == {self.FRAMEWORK_FILE: {"system.services"}}

    def test_non_business_app_import_ignored(self, xcai, tmp_path):
        write(tmp_path, self.FRAMEWORK_FILE, "from os.path import join\nimport collections\n")
        violations, observations = xcai.scan_framework_direction()
        assert violations == []
        assert observations == {}

    def test_seam_module_from_match(self, xcai):
        monkeypatch_target = xcai
        monkeypatch_target.APPS = {"alpha", "beta", "system", "approval", "common"}
        parse = lambda text: xcai._seam_module_from_match(  # noqa: E731
            xcai.SEAM_IMPORT_PATTERN.search(text)
        )
        assert parse("from system.services import x") == ("system", "system.services")
        assert parse("from system.tasks.helpers import x") == ("system", "system.tasks.helpers")
        assert parse("import approval.tasks") == ("approval", "approval.tasks")
        # common 是框架层自身：不构成缝
        assert parse("from common.models import x") is None
        # 非业务 app（三方/stdlib）：不构成缝
        assert parse("from os.path import join") is None

    def test_contract_provider_regex(self, xcai):
        text = (
            "_CONTRACT_PROVIDERS: dict[str, tuple[str, str]] = {\n"
            '    "SystemConfig": ("system.services", "原因"),\n'
            '    "process_approval": ("approval.services", "原因"),\n'
            "}\n"
        )
        assert set(xcai.CONTRACT_PROVIDER_RE.findall(text)) == {"system.services", "approval.services"}

    def test_main_exit_codes(self, xcai, tmp_path, capsys):
        write(tmp_path, "alpha/views/x.py", "from beta.models import Book\n")
        assert xcai.main() == 1
        (tmp_path / "alpha/views/x.py").write_text("from alpha.models import Book\n", encoding="utf-8")
        assert xcai.main() == 0
        assert "跨 app import 门禁通过" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# check_file_length.py
# ---------------------------------------------------------------------------


@pytest.fixture
def cfl(tmp_path, monkeypatch):
    module = load_gate("cfl_gate_under_test", "check_file_length")
    (tmp_path / "common").mkdir()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "SCAN_DIRS", ["common"])
    monkeypatch.setattr(module, "BASELINE", {})
    monkeypatch.setattr(module, "THRESHOLD", 500)
    return module


class TestFileLength:
    def test_iter_sources_excludes_non_source_dirs(self, cfl, tmp_path):
        write(tmp_path, "common/a.py", "x = 1\n")
        write(tmp_path, "common/migrations/0001.py", "x = 1\n")
        write(tmp_path, "common/tests/test_a.py", "x = 1\n")
        write(tmp_path, "common/__pycache__/a.cpython.pyc", "")
        assert [p.name for p in cfl.iter_sources()] == ["a.py"]

    def test_count_lines(self, cfl, tmp_path):
        write(tmp_path, "common/a.py", "a\nb\nc\n")
        assert cfl.count_lines(tmp_path / "common/a.py") == 3

    def test_new_oversized_file_fails(self, cfl, tmp_path, capsys):
        write(tmp_path, "common/big.py", "\n" * 501)
        monkeypatch_argv = ["check_file_length.py"]
        original = sys.argv
        sys.argv = monkeypatch_argv
        try:
            assert cfl.main() == 1
        finally:
            sys.argv = original
        assert "未登记的新增巨型文件" in capsys.readouterr().out

    def test_baseline_only_shrink_never_grow(self, cfl, tmp_path, capsys):
        write(tmp_path, "common/big.py", "\n" * 503)
        cfl.BASELINE.update({"common/big.py": 505})
        original = sys.argv
        sys.argv = ["check_file_length.py"]
        try:
            assert cfl.main() == 0  # 503 <= 基线 505：放行
            capsys.readouterr()
            (tmp_path / "common/big.py").write_text("\n" * 506, encoding="utf-8")
            assert cfl.main() == 1  # 超基线：阻断
            assert "只减不增" in capsys.readouterr().out
        finally:
            sys.argv = original

    def test_report_mode_never_fails(self, cfl, tmp_path):
        write(tmp_path, "common/big.py", "\n" * 501)
        original = sys.argv
        sys.argv = ["check_file_length.py", "--report"]
        try:
            assert cfl.main() == 0
        finally:
            sys.argv = original

    def test_all_within_threshold_passes(self, cfl, tmp_path, capsys):
        write(tmp_path, "common/ok.py", "\n" * 499)
        original = sys.argv
        sys.argv = ["check_file_length.py"]
        try:
            assert cfl.main() == 0
        finally:
            sys.argv = original
        assert "巨型文件门禁通过" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# check_function_length.py
# ---------------------------------------------------------------------------


@pytest.fixture
def cfln(tmp_path, monkeypatch):
    module = load_gate("cfln_gate_under_test", "check_function_length")
    (tmp_path / "common").mkdir()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "SCAN_DIRS", ["common"])
    monkeypatch.setattr(module, "BASELINE", {})
    monkeypatch.setattr(module, "THRESHOLD", 100)
    return module


def _long_func(name: str, lines: int) -> str:
    """生成正好 lines 行（含 def 行）的函数源码。"""
    body = "\n".join(f"    x{i} = {i}" for i in range(lines - 2))
    return f"def {name}():\n{body}\n    return 0\n"


class TestFunctionLength:
    def test_ast_counts_exact_function_span(self, cfln, tmp_path):
        write(tmp_path, "common/a.py", _long_func("big", 101))
        rows = cfln.collect()
        assert [(rel, name, size) for rel, name, size in rows] == [("common/a.py", "big", 101)]

    def test_nested_and_method_qualname(self, cfln, tmp_path):
        write(
            tmp_path,
            "common/a.py",
            "class A:\n" + "\n".join("    " + line for line in _long_func("big", 101).splitlines()),
        )
        assert [(name, size) for _rel, name, size in cfln.collect()] == [("A.big", 101)]

    def test_below_threshold_not_collected(self, cfln, tmp_path):
        write(tmp_path, "common/a.py", _long_func("ok", 100))
        assert cfln.collect() == []

    def test_new_oversized_function_fails(self, cfln, tmp_path, capsys):
        write(tmp_path, "common/a.py", _long_func("big", 101))
        original = sys.argv
        sys.argv = ["check_function_length.py"]
        try:
            assert cfln.main() == 1
        finally:
            sys.argv = original
        assert "未登记的新增超长函数" in capsys.readouterr().out

    def test_baseline_only_shrink_never_grow(self, cfln, tmp_path, capsys):
        write(tmp_path, "common/a.py", _long_func("big", 103))
        cfln.BASELINE.update({"common/a.py::big": 105})
        original = sys.argv
        sys.argv = ["check_function_length.py"]
        try:
            assert cfln.main() == 0  # 103 <= 基线 105：放行
            capsys.readouterr()
            write(tmp_path, "common/a.py", _long_func("big", 106))
            assert cfln.main() == 1  # 超基线：阻断
            assert "只减不增" in capsys.readouterr().out
        finally:
            sys.argv = original

    def test_migrations_and_tests_excluded(self, cfln, tmp_path):
        write(tmp_path, "common/migrations/0001_x.py", _long_func("big", 101))
        write(tmp_path, "common/tests/test_x.py", _long_func("big", 101))
        assert cfln.collect() == []


# ---------------------------------------------------------------------------
# check_doc_size.py
# ---------------------------------------------------------------------------


@pytest.fixture
def cds(tmp_path, monkeypatch):
    module = load_gate("cds_gate_under_test", "check_doc_size")
    (tmp_path / "docs").mkdir()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "DOC_SIZE_BUDGET_KB", 40)
    monkeypatch.setattr(module, "DOC_SIZE_EXEMPT_PREFIXES", {})
    monkeypatch.setattr(module, "DOC_SIZE_EXEMPT", {})
    return module


def _run_main(module, *argv):
    original = sys.argv
    sys.argv = ["gate.py", *argv]
    try:
        return module.main()
    finally:
        sys.argv = original


class TestDocSize:
    def test_collect_recursive_markdown_only(self, cds, tmp_path):
        write(tmp_path, "docs/a.md", "x")
        write(tmp_path, "docs/sub/b.md", "y")
        write(tmp_path, "docs/c.txt", "z")
        assert [rel for rel, _ in cds.collect()] == ["docs/a.md", "docs/sub/b.md"]

    def test_new_oversized_doc_fails(self, cds, tmp_path, capsys):
        write(tmp_path, "docs/big.md", "x" * (41 * 1024))
        assert _run_main(cds) == 1
        assert "未登记的新增超预算文档" in capsys.readouterr().out

    def test_within_budget_passes(self, cds, tmp_path, capsys):
        write(tmp_path, "docs/ok.md", "x" * (39 * 1024))
        assert _run_main(cds) == 0
        assert "文档体积门禁通过" in capsys.readouterr().out

    def test_prefix_exempt_dir_passes(self, cds, tmp_path):
        cds.DOC_SIZE_EXEMPT_PREFIXES.update({"docs/plans/archive/": "只读历史归档"})
        write(tmp_path, "docs/plans/archive/big.md", "x" * (60 * 1024))
        assert _run_main(cds) == 0

    def test_per_file_exempt_only_shrink(self, cds, tmp_path, capsys):
        cds.DOC_SIZE_EXEMPT.update({"docs/big.md": {"reason": "承接中", "baseline_kb": 45}})
        write(tmp_path, "docs/big.md", "x" * (44 * 1024))
        assert _run_main(cds) == 0  # 44 <= 基线 45：放行
        capsys.readouterr()
        write(tmp_path, "docs/big.md", "x" * (46 * 1024))
        assert _run_main(cds) == 1  # 超基线：阻断
        assert "只减不增" in capsys.readouterr().out

    def test_report_mode_never_fails(self, cds, tmp_path):
        write(tmp_path, "docs/big.md", "x" * (50 * 1024))
        assert _run_main(cds, "--report") == 0


# ---------------------------------------------------------------------------
# check_adr_status.py
# ---------------------------------------------------------------------------


@pytest.fixture
def cas(tmp_path):
    module = load_gate("cas_gate_under_test", "check_adr_status")
    return module


def _write_adr(tmp_path: Path, name: str, status_value: str, body: str = "") -> None:
    adr = tmp_path / "docs" / "adr"
    adr.mkdir(parents=True, exist_ok=True)
    (adr / name).write_text(f"# {name[:7]}\n\n- 状态：{status_value}\n\n## 背景\n{body}\n", encoding="utf-8")


class TestAdrStatus:
    def test_normalized_status_passes(self, cas, tmp_path):
        _write_adr(tmp_path, "ADR-001-a.md", "已交付")
        _write_adr(tmp_path, "ADR-002-b.md", "已接受（2026-09-04）")
        violations, counts, _ = cas.collect_violations(tmp_path)
        assert violations == []
        assert counts["已交付"] == 1
        assert counts["已接受"] == 1

    def test_missing_status_line_reported(self, cas, tmp_path):
        adr = tmp_path / "docs" / "adr"
        adr.mkdir(parents=True)
        (adr / "ADR-001-a.md").write_text("# ADR-001\n\n## 背景\n", encoding="utf-8")
        violations, _, _ = cas.collect_violations(tmp_path)
        assert any("未找到状态行" in item for item in violations)

    def test_status_outside_closed_set_reported(self, cas, tmp_path):
        _write_adr(tmp_path, "ADR-001-a.md", "进行中")
        violations, _, _ = cas.collect_violations(tmp_path)
        assert any("不在规范闭集" in item for item in violations)

    def test_superseded_missing_target_reported(self, cas, tmp_path):
        _write_adr(tmp_path, "ADR-001-a.md", "被取代（Superseded by ADR-002）")
        violations, counts, _ = cas.collect_violations(tmp_path)
        assert counts["被取代"] == 1
        assert any("不存在" in item for item in violations)

    def test_superseded_chain_ok(self, cas, tmp_path):
        _write_adr(tmp_path, "ADR-001-a.md", "被取代（Superseded by ADR-002）")
        _write_adr(tmp_path, "ADR-002-b.md", "已交付", body="本决策整体取代 ADR-001（原方案弃用）。")
        violations, _, _ = cas.collect_violations(tmp_path)
        assert violations == []

    def test_superseded_bidirectional_note_required(self, cas, tmp_path):
        _write_adr(tmp_path, "ADR-001-a.md", "被取代（Superseded by ADR-002）")
        _write_adr(tmp_path, "ADR-002-b.md", "已交付")
        violations, _, _ = cas.collect_violations(tmp_path)
        assert any("双向一致" in item for item in violations)

    def test_trigger_required_for_deferred(self, cas, tmp_path):
        _write_adr(tmp_path, "ADR-001-a.md", "暂不实施（触发制登记）")
        violations, _, _ = cas.collect_violations(tmp_path)
        assert any("触发制任务清单" in item for item in violations)
        write(tmp_path, "docs/plans/触发制任务清单-长期.md", "| 项 | [ADR-001](../adr/ADR-001-a.md) 触发制 |\n")
        violations, _, _ = cas.collect_violations(tmp_path)
        assert violations == []

    def test_readme_status_lockstep(self, cas, tmp_path):
        _write_adr(tmp_path, "ADR-001-a.md", "已交付")
        write(
            tmp_path,
            "docs/adr/README.md",
            "| ADR | 状态 | 主题 |\n|-----|------|------|\n| [ADR-001](ADR-001-a.md) | 已接受 | x |\n",
        )
        violations, _, _ = cas.collect_violations(tmp_path)
        assert any("与文件内状态" in item for item in violations)


# ---------------------------------------------------------------------------
# check_captcha_coverage.py
# ---------------------------------------------------------------------------


class _CoveredHumanView:
    def post(self):
        return require_human(self.request, "login", "identity.login.basic")  # noqa: F821


class _UncoveredHumanView:
    def post(self):
        return None


class TestCaptchaCoverageGate:
    @pytest.fixture
    def gate(self):
        return load_gate("captcha_coverage_gate_under_test", "check_captcha_coverage")

    def test_covered_view_detected_by_source(self, gate):
        assert gate.is_covered(_CoveredHumanView) is True
        assert gate.is_covered(_UncoveredHumanView) is False

    def test_exemption_table_has_reasons(self, gate):
        assert gate.is_exempt("api/identity/^auth/captcha/challenge$") is True
        assert gate.is_exempt("api/identity/^some/new/write$") is False
        assert all(reason for _pattern, reason in gate.EXEMPTIONS)


# ---------------------------------------------------------------------------
# check_task_acks.py
# ---------------------------------------------------------------------------


class TestTaskAcksGate:
    """Celery 任务 acks 策略门禁自测：违例识别 / 三类合法声明 / 豁免登记。

    门禁是「漏配 acks_late」的根因收口（BE-M1 同类问题不得再漏）：新增任务
    必须显式落在 acks_late / 周期·启动自愈 / 豁免登记 三类之一，否则 CI 红。
    """

    @pytest.fixture
    def tacks(self, tmp_path, monkeypatch):
        module = load_gate("task_acks_gate_under_test", "check_task_acks")
        (tmp_path / "alpha").mkdir()
        monkeypatch.setattr(module, "ROOT", tmp_path)
        monkeypatch.setattr(module, "SCAN_DIRS", ["alpha"])
        return module

    def test_missing_declaration_is_violation(self, tacks, tmp_path):
        """未声明任何策略的按需任务 = 违例（worker 崩溃即丢消息）。"""
        write(
            tmp_path,
            "alpha/tasks.py",
            "from celery import shared_task\n\n\n@shared_task\ndef lost_task():\n    return 1\n",
        )
        records = tacks.scan_task_declarations()
        assert [(item["task"], item["status"]) for item in records] == [("alpha.tasks:lost_task", "violation")]

    def test_acks_late_true_passes(self, tacks, tmp_path):
        """显式 acks_late=True：一次性任务的正路声明。"""
        write(
            tmp_path,
            "alpha/tasks.py",
            "from celery import shared_task\n\n\n@shared_task(bind=True, acks_late=True)\ndef durable():\n    return 1\n",
        )
        records = tacks.scan_task_declarations()
        assert [(item["task"], item["policy"]) for item in records] == [("alpha.tasks:durable", "acks_late")]

    def test_acks_late_false_is_not_a_pass(self, tacks, tmp_path):
        """显式 acks_late=False 不等于「已声明」：仍需周期/启动/豁免归类。"""
        write(
            tmp_path,
            "alpha/tasks.py",
            "from celery import shared_task\n\n\n@shared_task(acks_late=False)\ndef eager_ack():\n    return 1\n",
        )
        assert tacks.scan_task_declarations()[0]["status"] == "violation"

    def test_periodic_task_self_heals(self, tacks, tmp_path):
        """@register_as_period_task：调度自愈，自动豁免（重投反而引入重复执行）。"""
        write(
            tmp_path,
            "alpha/tasks.py",
            "from celery import shared_task\n\n\n@shared_task\n@register_as_period_task(interval=300)\ndef clean_job():\n    return 1\n",
        )
        records = tacks.scan_task_declarations()
        assert records[0]["status"] == "ok" and records[0]["policy"] == "periodic"

    def test_startup_task_self_heals(self, tacks, tmp_path):
        """@after_app_ready_start：启动对账任务，自动豁免。"""
        write(
            tmp_path,
            "alpha/tasks.py",
            "from celery import shared_task\n\n\n@shared_task\n@after_app_ready_start\ndef bootstrap():\n    return 1\n",
        )
        records = tacks.scan_task_declarations()
        assert records[0]["status"] == "ok" and records[0]["policy"] == "startup"

    def test_exempt_entry_passes_with_reason(self, tacks, tmp_path, monkeypatch):
        """豁免登记：EXEMPT 表按「模块:函数名」命中即放行（理由必填由表结构自证）。"""
        write(
            tmp_path,
            "alpha/tasks.py",
            "from celery import shared_task\n\n\n@shared_task\ndef notify_fanout():\n    return 1\n",
        )
        monkeypatch.setitem(tacks.EXEMPT, "alpha.tasks:notify_fanout", "重投=重复通知（非幂等）")
        records = tacks.scan_task_declarations()
        assert records[0]["status"] == "exempt"

    def test_kernel_package_path_maps_to_import_name(self, tacks, tmp_path, monkeypatch):
        """内核包路径剥离：packages/xadmin-common/common/… → common.…（与任务名同口径）。"""
        monkeypatch.setattr(tacks, "SCAN_DIRS", ["packages/xadmin-common/common"])
        write(
            tmp_path,
            "packages/xadmin-common/common/tasks.py",
            "from celery import shared_task\n\n\n@shared_task\ndef kernel_task():\n    return 1\n",
        )
        records = tacks.scan_task_declarations()
        assert records[0]["task"] == "common.tasks:kernel_task"

    def test_workspace_app_package_path_maps_to_import_name(self, tacks, tmp_path, monkeypatch):
        """工作区官方 app 路径剥离：packages/xadmin-demo/demo/… → demo.…。"""
        monkeypatch.setattr(tacks, "SCAN_DIRS", ["packages/xadmin-demo/demo"])
        write(
            tmp_path,
            "packages/xadmin-demo/demo/tasks.py",
            "from celery import shared_task\n\n\n@shared_task\ndef demo_task():\n    return 1\n",
        )
        records = tacks.scan_task_declarations()
        assert records[0]["task"] == "demo.tasks:demo_task"

    def test_exemption_entries_all_have_reasons(self, tacks):
        """豁免表结构守护：登记必须写理由（空理由=逃逸口）。"""
        assert tacks.EXEMPT, "豁免表不应为空（存在真实豁免任务）"
        assert all(reason.strip() for reason in tacks.EXEMPT.values())


# ---------------------------------------------------------------------------
# check_i18n_catalog.py
# ---------------------------------------------------------------------------


@pytest.fixture
def i18n(tmp_path, monkeypatch):
    """加载词条同步门禁，把仓库根指向 tmp 树（用例内自建 locale 与源码）。"""
    module = load_gate("i18n_catalog_gate_under_test", "check_i18n_catalog")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    return module


def write_catalog(root: Path, lang: str, body: str) -> None:
    write(
        root,
        f"locale/{lang}/LC_MESSAGES/django.po",
        'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n' + body,
    )


class TestI18nCatalog:
    def test_in_sync_catalogs_pass(self, i18n, tmp_path):
        write(tmp_path, "app/views.py", 'def f():\n    return _("Hello")\n')
        write(tmp_path, "app/templates/mail.html", "{% trans 'Hi' %}")
        write_catalog(tmp_path, "zh", 'msgid "Hello"\nmsgstr "你好"\n\nmsgid "Hi"\nmsgstr "嗨"\n')
        write_catalog(tmp_path, "en", 'msgid "Hello"\nmsgstr ""\n\nmsgid "Hi"\nmsgstr ""\n')
        assert i18n.collect_problems(tmp_path) == []

    def test_missing_and_empty_translation_reported(self, i18n, tmp_path):
        write(tmp_path, "app/views.py", 'def f():\n    _("Hello")\n    _("Bye")\n')
        write_catalog(tmp_path, "zh", 'msgid "Hello"\nmsgstr ""\n')
        codes = {problem.code for problem in i18n.collect_problems(tmp_path)}
        assert "MISSING_MSGID" in codes  # Bye 不在词条里
        assert "EMPTY_TRANSLATION" in codes  # Hello 译文为空

    def test_stale_msgid_requires_regeneration(self, i18n, tmp_path):
        """源码已不再引用的 msgid = 词条该重新生成了（这是「是否需要更新」的信号）。"""
        write(tmp_path, "app/views.py", 'def f():\n    _("Hello")\n')
        write_catalog(tmp_path, "zh", 'msgid "Hello"\nmsgstr "你好"\n\nmsgid "Old"\nmsgstr "旧"\n')
        write_catalog(tmp_path, "en", 'msgid "Hello"\nmsgstr ""\n\nmsgid "Old"\nmsgstr ""\n')
        codes = {problem.code for problem in i18n.collect_problems(tmp_path)}
        assert "STALE_MSGID" in codes

    def test_fuzzy_and_duplicate_reported(self, i18n, tmp_path):
        write(tmp_path, "app/views.py", 'def f():\n    _("Hello")\n')
        write_catalog(tmp_path, "zh", 'msgid "Hello"\nmsgstr "你好"\n')
        write(
            tmp_path,
            "locale/en/LC_MESSAGES/django.po",
            'msgid ""\nmsgstr ""\n\n#, fuzzy\nmsgid "Hello"\nmsgstr "Hi"\n\nmsgid "Hello"\nmsgstr "Hello"\n',
        )
        codes = {problem.code for problem in i18n.collect_problems(tmp_path)}
        assert {"FUZZY", "DUPLICATE_MSGID"} <= codes

    def test_dynamic_gettext_rejected(self, i18n, tmp_path):
        """``_()`` 传变量无法被 xgettext 提取：必须在定义处用字面量登记。"""
        write(tmp_path, "app/views.py", "def f(name):\n    return _(name)\n")
        write_catalog(tmp_path, "zh", "")
        write_catalog(tmp_path, "en", "")
        codes = {problem.code for problem in i18n.collect_problems(tmp_path)}
        assert "DYNAMIC_GETTEXT" in codes

    def test_translation_object_method_not_treated_as_gettext(self, i18n, tmp_path):
        """``obj.gettext()`` 是独立翻译目录的方法，不属于中文词条面。"""
        write(tmp_path, "app/views.py", "def f(t, name):\n    return t.gettext(name)\n")
        write_catalog(tmp_path, "zh", "")
        write_catalog(tmp_path, "en", "")
        assert i18n.collect_problems(tmp_path) == []


# ---------------------------------------------------------------------------
# check_broad_exceptions.py
# ---------------------------------------------------------------------------


@pytest.fixture
def broad(tmp_path, monkeypatch):
    module = load_gate("broad_gate_under_test", "check_broad_exceptions")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "SCAN_DIRS", ["app"])
    (tmp_path / "app").mkdir()
    return module


class TestBroadExceptions:
    def test_scan_counts_only_undeclared_handlers(self, broad, tmp_path):
        write(
            tmp_path,
            "app/sample.py",
            "try:\n    pass\nexcept Exception:\n    pass\n"
            "try:\n    pass\nexcept Exception as exc:  # noqa: BLE001 有意降级\n    pass\n"
            "try:\n    pass\nexcept (ValueError, Exception):\n    pass\n"
            "try:\n    pass\nexcept:\n    pass\n"
            "try:\n    pass\nexcept ValueError:\n    pass\n",
        )
        assert broad.scan() == {"app/sample.py": 3}

    def test_declaration_requires_ble001_and_accepts_multiline(self, broad, tmp_path):
        # 行宽豁免（E501）不是容错声明；多行元组的声明写在类型收尾行；裸 noqa 视为已声明
        write(
            tmp_path,
            "app/sample.py",
            "try:\n    pass\nexcept Exception:  # noqa: E501\n    pass\n"
            "try:\n    pass\nexcept (\n    ValueError,\n    Exception,\n):  # noqa: BLE001 并行分支降级\n    pass\n"
            "try:\n    pass\nexcept Exception:  # noqa\n    pass\n",
        )
        assert broad.scan() == {"app/sample.py": 1}

    def test_scan_face_covers_core_business_apps(self):
        module = load_gate("broad_gate_scan_face", "check_broad_exceptions")
        assert {
            "packages/xadmin-approval/approval",
            "packages/xadmin-open-platform/open_platform",
            "packages/xadmin-dataset/dataset",
            "packages/xadmin-ai/ai",
            "task",
            "system",
            "identity",
            "file",
        } <= set(module.SCAN_DIRS)

    def test_violations_detect_growth_and_new_file(self, broad):
        baseline = {"app/old.py": 2}
        assert broad.find_violations({"app/old.py": 2}, baseline) == []
        assert broad.find_violations({"app/old.py": 3}, baseline)
        assert broad.find_violations({"app/new.py": 1}, baseline)

    def test_baseline_update_only_allows_decrease(self, broad):
        assert broad.build_baseline({"app/a.py": 2}, {"app/a.py": 3}) == {"app/a.py": 2}
        with pytest.raises(ValueError):
            broad.build_baseline({"app/a.py": 4}, {"app/a.py": 3})
        with pytest.raises(ValueError):
            broad.build_baseline({"app/new.py": 1}, {"app/a.py": 1})
        # 基线文件存在但为空（存量已清零）同样不给抬高：新增即拒绝
        with pytest.raises(ValueError):
            broad.build_baseline({"app/new.py": 1}, {})
        # 基线文件缺失（首次建立）才允许写入当前分布
        assert broad.build_baseline({"app/new.py": 1}, None) == {"app/new.py": 1}

    def test_baseline_file_roundtrip(self, broad, tmp_path):
        path = tmp_path / "baseline.json"
        broad.write_baseline(path, {"app/a.py": 2})
        assert broad.load_baseline(path) == {"app/a.py": 2}


# ---------------------------------------------------------------------------
# check_package_boundaries.py
# ---------------------------------------------------------------------------

BOUNDARY_BASELINE = "scripts/package_boundary_baseline.json"
#: 包可用性守卫的规范导入（守卫函数只能来自该读取口）
GUARD_IMPORT = "from common.core.package.availability import is_package_enabled\n"


@pytest.fixture
def cpb(tmp_path, monkeypatch):
    """加载包边界门禁并把仓库根 / 基线文件指向 tmp 迷你仓库（基线文件由用例按需写入）。"""
    module = load_gate("cpb_gate_under_test", "check_package_boundaries")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "BASELINE_PATH", tmp_path / BOUNDARY_BASELINE)
    return module


def write_package(root: Path, app: str, *, assembly: str = "core", modules=(), app_configs=None, dist=None) -> str:
    """在迷你仓库里落一个官方包（apps.py + xadmin.json）；dist 非空时放 packages/<dist>/<app>/，返回包目录相对路径。"""
    base = f"packages/{dist}/{app}" if dist else app
    write(root, f"{base}/apps.py", "")
    manifest = {
        "schemaVersion": 2,
        "id": app,
        "kind": "official",
        "backend": {
            "apps": [app],
            "appConfigs": [f"{app}.apps.Config"] if app_configs is None else app_configs,
            "assembly": assembly,
        },
        "modules": list(modules),
    }
    write(root, f"{base}/xadmin.json", json.dumps(manifest, ensure_ascii=False))
    return base


def write_boundary_baseline(root: Path, entries=()) -> None:
    write(root, BOUNDARY_BASELINE, json.dumps({"entries": list(entries)}, ensure_ascii=False))


def mini_repo(root: Path) -> None:
    """默认迷你仓库：alpha（根目录 core）/ beta（packages 布局 core）/ gamma（packages 布局 optional）+ 三处固定内核根。"""
    for fixed in ("server", "ops", "packages/xadmin-common/common"):
        write(root, f"{fixed}/__init__.py", "")
    write_package(root, "alpha", modules=[{"id": "core_a", "level": "core", "depends": []}])
    write_package(root, "beta", dist="xadmin-beta", modules=[{"id": "core_b", "level": "core", "depends": ["core_a"]}])
    write_package(
        root,
        "gamma",
        assembly="optional",
        dist="xadmin-gamma",
        modules=[{"id": "g_opt", "level": "optional", "depends": []}],
    )


def _hits(items):
    return sorted((item.file, item.line) for item in items)


class TestPackageBoundaries:
    """包边界门禁自测：可摘包的内核侧模块级 import / 守卫例外 / 内核依赖 / 放行前置 / 基线只减不增。"""

    def test_kernel_module_level_import_of_optional_package_is_violation(self, cpb, tmp_path):
        """固定三处内核代码根与常驻官方 app 里的模块级 import 全部命中，带行号与被 import 包。"""
        mini_repo(tmp_path)
        write(tmp_path, "packages/xadmin-common/common/x.py", "import os\nfrom gamma.tasks import run\n")
        write(tmp_path, "server/settings/x.py", "import gamma\n")
        write(tmp_path, "ops/x.py", "from gamma import helper\n")
        write(tmp_path, "alpha/views.py", "import gamma.tasks as tasks\n")

        result = cpb.scan(tmp_path)

        assert result.optional_ids == ("gamma",)
        assert _hits(result.violations) == [
            ("alpha/views.py", 1),
            ("ops/x.py", 1),
            ("packages/xadmin-common/common/x.py", 2),
            ("server/settings/x.py", 1),
        ]
        assert {item.kind for item in result.violations} == {cpb.KERNEL_IMPORT}
        assert {item.package for item in result.violations} == {"gamma"}

    def test_class_body_import_counts_and_function_import_is_observation(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write(
            tmp_path,
            "server/x.py",
            "class A:\n    from gamma import helper\n\n\ndef f():\n    import gamma\n    return gamma\n",
        )

        result = cpb.scan(tmp_path)

        assert _hits(result.violations) == [("server/x.py", 2)]  # 类体在导入期执行
        assert _hits(result.lazy_imports) == [("server/x.py", 6)]  # 函数内惰性：只观察

    def test_optional_package_importing_itself_is_not_counted(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write(tmp_path, "packages/xadmin-gamma/gamma/views.py", "from gamma.models import X\nimport gamma.tasks\n")

        result = cpb.scan(tmp_path)

        assert result.violations == [] and result.lazy_imports == [] and result.guarded_imports == []

    def test_imports_between_core_packages_are_not_counted(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write(tmp_path, "alpha/views.py", "from beta.models import B\n")

        result = cpb.scan(tmp_path)

        assert result.violations == [] and result.lazy_imports == []

    def test_type_checking_block_is_ignored(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write(
            tmp_path,
            "server/x.py",
            "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    from gamma.models import G\n\n\ndef f(g: G) -> None:\n    return None\n",
        )

        result = cpb.scan(tmp_path)

        assert result.violations == [] and result.lazy_imports == []

    def test_excluded_files_are_not_scanned(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write(tmp_path, "alpha/migrations/0001.py", "from gamma.models import G\n")
        write(tmp_path, "alpha/tests/test_x.py", "from gamma.models import G\n")
        write(tmp_path, "server/test_helper.py", "from gamma.models import G\n")

        assert cpb.scan(tmp_path).violations == []

    def test_non_resident_packages_are_neither_kernel_roots_nor_scanned(self, cpb, tmp_path):
        """xadmin-apps / demo-seed 这类非常驻包不保证在场：不算内核代码根，其 import 由清单 requires 守护。"""
        mini_repo(tmp_path)
        write_package(tmp_path, "demo", assembly="xadmin-apps")
        write(tmp_path, "demo/views.py", "from gamma.models import G\n")

        result = cpb.scan(tmp_path)

        assert set(result.kernel_roots) == {
            "ops",
            "server",
            "alpha",
            "packages/xadmin-beta/beta",
            "packages/xadmin-common/common",
        }
        assert result.violations == []

    @pytest.mark.parametrize(
        ("imports", "guard"),
        [
            (GUARD_IMPORT, "is_package_enabled"),
            ("from common.core.package import is_package_enabled as enabled\n", "enabled"),
            ("from common.core.package import availability\n", "availability.is_package_enabled"),
            ("import common.core.package.availability as availability\n", "availability.is_package_enabled"),
            ("import common.core.package.availability\n", "common.core.package.availability.is_package_enabled"),
        ],
    )
    def test_guarded_import_with_matching_package_passes(self, cpb, tmp_path, imports, guard):
        """守卫式 import：函数外 if is_package_enabled("<包 id>") 包住同包 import → 不违例、不进观察项。"""
        mini_repo(tmp_path)
        write(tmp_path, "server/urls.py", f"{imports}if {guard}('gamma'):\n    from gamma.urls import urlpatterns\n")

        result = cpb.scan(tmp_path)

        assert result.violations == [] and result.lazy_imports == []
        assert _hits(result.guarded_imports) == [("server/urls.py", 3)]

    def test_guard_covers_imports_nested_in_inner_blocks(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write(
            tmp_path,
            "server/urls.py",
            f"{GUARD_IMPORT}if is_package_enabled('gamma'):\n    if DEBUG:\n        from gamma import helper\n"
            "    try:\n        import gamma.tasks\n    except ImportError:\n        pass\n",
        )

        result = cpb.scan(tmp_path)

        assert result.violations == []
        assert _hits(result.guarded_imports) == [("server/urls.py", 4), ("server/urls.py", 6)]

    def test_guard_with_mismatched_package_is_violation(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write(
            tmp_path,
            "server/urls.py",
            f"{GUARD_IMPORT}if is_package_enabled('alpha'):\n    from gamma.urls import urlpatterns\n",
        )

        result = cpb.scan(tmp_path)

        assert _hits(result.violations) == [("server/urls.py", 3)]
        assert result.guarded_imports == []

    def test_guard_inside_function_does_not_cover_module_level_import(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write(
            tmp_path,
            "server/x.py",
            f"{GUARD_IMPORT}def setup():\n    if is_package_enabled('gamma'):\n        from gamma.urls import urlpatterns\n"
            "from gamma.tasks import run\n",
        )

        result = cpb.scan(tmp_path)

        assert _hits(result.violations) == [("server/x.py", 5)]
        assert _hits(result.lazy_imports) == [("server/x.py", 4)]
        assert result.guarded_imports == []

    @pytest.mark.parametrize(
        "source",
        [
            f"{GUARD_IMPORT}if not is_package_enabled('gamma'):\n    from gamma import x\n",
            f"{GUARD_IMPORT}if is_package_enabled('gamma') and DEBUG:\n    from gamma import x\n",
            f"{GUARD_IMPORT}if is_package_enabled(name):\n    from gamma import x\n",
            "def is_package_enabled(package_id):\n    return True\n\n\nif is_package_enabled('gamma'):\n    from gamma import x\n",
            "from other.module import is_package_enabled\n\n\nif is_package_enabled('gamma'):\n    from gamma import x\n",
            f"{GUARD_IMPORT}if is_package_enabled('gamma'):\n    pass\nelse:\n    from gamma import x\n",
        ],
    )
    def test_non_guard_conditions_do_not_excuse_import(self, cpb, tmp_path, source):
        """只认守卫来源函数的纯调用：not / 布尔组合 / 变量参数 / 同名外来函数 / else 分支都不豁免。"""
        mini_repo(tmp_path)
        write(tmp_path, "server/x.py", source)

        result = cpb.scan(tmp_path)

        assert [(item.kind, item.package) for item in result.violations] == [(cpb.KERNEL_IMPORT, "gamma")]
        assert result.guarded_imports == []

    def test_core_module_depending_on_optional_module_is_violation(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write_package(
            tmp_path,
            "alpha",
            modules=[
                {"id": "core_a", "level": "core", "depends": ["g_opt", "core_rbac"]},
                {"id": "opt_a", "level": "optional", "depends": ["g_opt"]},
            ],
        )

        result = cpb.scan(tmp_path)

        depends = [item for item in result.violations if item.kind == cpb.CORE_DEPENDS]
        assert [(item.file, item.package) for item in depends] == [("alpha/xadmin.json", "gamma")]
        assert "core_a" in depends[0].message and "g_opt" in depends[0].message

    def test_optional_package_without_valid_app_configs_is_violation(self, cpb, tmp_path):
        """放行前置：appConfigs 为空 / 形态非法都拦在门禁，不得等到摘包后装配期才暴露。"""
        mini_repo(tmp_path)
        write_package(tmp_path, "delta", assembly="optional", app_configs=[])
        write_package(tmp_path, "epsilon", assembly="optional", app_configs=["epsilon.apps"])

        result = cpb.scan(tmp_path)

        assert {(item.kind, item.file, item.package) for item in result.violations} == {
            (cpb.APP_CONFIGS, "delta/xadmin.json", "delta"),
            (cpb.APP_CONFIGS, "epsilon/xadmin.json", "epsilon"),
        }
        assert any("为空" in item.message for item in result.violations)
        assert any("数量" in item.message for item in result.violations)
        assert any("含非法项" in item.message for item in result.violations)

    def test_unparseable_manifest_exits_2(self, cpb, tmp_path, capsys):
        mini_repo(tmp_path)
        write(tmp_path, "alpha/xadmin.json", "{not json")
        write_boundary_baseline(tmp_path)

        assert cpb.main([]) == 2
        assert "包边界门禁失败：官方清单或内核源码不可解析" in capsys.readouterr().out

    def test_baseline_entry_excuses_and_vanished_entry_is_hinted(self, cpb, tmp_path, capsys):
        mini_repo(tmp_path)
        write(tmp_path, "server/x.py", "from gamma.tasks import run\n")
        write_boundary_baseline(tmp_path)
        assert cpb.main([]) == 1
        assert "包边界门禁失败：1 处违例" in capsys.readouterr().out

        write_boundary_baseline(tmp_path, [{"file": "server/x.py", "module": "gamma", "reason": "迁移期存量"}])
        assert cpb.main([]) == 0
        assert "包边界门禁通过" in capsys.readouterr().out

        # 基线条目对应的 import 已移除：放行并提示收缩（只减不增）
        write(tmp_path, "server/x.py", "from alpha.services import thing\n")
        assert cpb.main([]) == 0
        assert "1 个基线条目已消失" in capsys.readouterr().out

    def test_baseline_does_not_excuse_declared_rules(self, cpb, tmp_path, capsys):
        """基线只豁免规则 1：内核依赖与放行前置违例即使登记了同名条目也失败。"""
        mini_repo(tmp_path)
        write_package(tmp_path, "alpha", modules=[{"id": "core_a", "level": "core", "depends": ["g_opt"]}])
        write_boundary_baseline(tmp_path, [{"file": "alpha/xadmin.json", "module": "gamma", "reason": "不应生效"}])

        assert cpb.main([]) == 1
        assert "包边界门禁失败：1 处违例" in capsys.readouterr().out

    def test_report_mode_never_fails(self, cpb, tmp_path, capsys):
        mini_repo(tmp_path)
        write(tmp_path, "server/x.py", "from gamma.tasks import run\n")

        assert cpb.main(["--report"]) == 0
        assert "包边界门禁失败：1 处违例" in capsys.readouterr().out

    def test_missing_baseline_fails_gate_but_not_report(self, cpb, tmp_path, capsys):
        mini_repo(tmp_path)
        write(tmp_path, "server/x.py", "import os\n")

        assert cpb.main([]) == 1
        assert "包边界基线校验失败" in capsys.readouterr().out
        assert cpb.main(["--report"]) == 0
        assert "[report] 基线不可用" in capsys.readouterr().out

    def test_passes_when_optional_set_is_empty(self, cpb, tmp_path, capsys):
        """没有可摘包时门禁恒通过：对非官方包 / 三方库的 import 不在管辖面内。"""
        write_package(tmp_path, "alpha")
        write(tmp_path, "server/x.py", "import requests\nfrom third_party.sdk import Client\n")
        write_boundary_baseline(tmp_path)

        result = cpb.scan(tmp_path)

        assert result.optional_ids == () and result.violations == []
        assert cpb.main([]) == 0
        assert "包边界门禁通过" in capsys.readouterr().out

    def test_third_party_manifest_is_not_official(self, cpb, tmp_path):
        write(tmp_path, "vendor/apps.py", "")
        write(tmp_path, "vendor/xadmin.json", json.dumps({"schemaVersion": 2, "id": "vendor", "kind": "third-party"}))
        write(tmp_path, "legacy/apps.py", "")
        write(
            tmp_path,
            "legacy/xadmin.json",
            json.dumps({"schemaVersion": 2, "id": "legacy", "backend": {"assembly": "optional"}}),
        )

        assert cpb.load_official_packages(tmp_path) == ()

    def test_module_level_include_of_optional_package_is_violation(self, cpb, tmp_path):
        """URLConf 字符串挂载 include("<可摘包>...") 与模块级 import 同等处理（摘除即加载失败）。"""
        mini_repo(tmp_path)
        write(
            tmp_path,
            "server/urls.py",
            'from django.urls import include, re_path\n\nurlpatterns = [re_path("^api/g/", include("gamma.urls"))]\n',
        )

        result = cpb.scan(tmp_path)

        assert [(item.file, item.line, item.package) for item in result.violations] == [("server/urls.py", 3, "gamma")]
        assert 'include("gamma…")' in result.violations[0].message
        assert result.violations[0].kind == cpb.KERNEL_IMPORT

    def test_guarded_include_with_matching_package_passes(self, cpb, tmp_path):
        mini_repo(tmp_path)
        write(
            tmp_path,
            "server/urls.py",
            f"{GUARD_IMPORT}from django.urls import include, re_path\n\nurlpatterns = []\n"
            'if is_package_enabled("gamma"):\n    urlpatterns.append(re_path("^api/g/", include("gamma.urls")))\n',
        )

        result = cpb.scan(tmp_path)

        assert result.violations == [] and result.lazy_imports == []
        assert _hits(result.guarded_imports) == [("server/urls.py", 6)]

    def test_scan_face_covers_kernel_roots_and_resident_apps(self):
        """真实仓库：固定三处 + 常驻官方 app 进内核代码根；非常驻 / 可摘包不在其列。"""
        module = load_gate("cpb_gate_scan_face", "check_package_boundaries")
        packages = module.load_official_packages()
        roots = module.kernel_roots(module.REPO_ROOT, packages)

        assert {"packages/xadmin-common/common", "server", "ops", "system"} <= set(roots)
        assert not {"demo", "demo_seed", "integrations", "packages/xadmin-open-platform/open_platform"} & set(roots)
