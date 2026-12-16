# -*- coding: utf-8 -*-
"""跨 app 服务依赖边界门禁（scripts/check_package_dependencies.py）自测。

用 tmp_path 构造迷你仓库树与基线，覆盖违例识别、基线豁免、计数增长、低于基线、
`--update-baseline` 原因保留与坏基线失败；不触碰仓库真实基线。
"""

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"


def load_gate(module_name: str, script_name: str):
    spec = importlib.util.spec_from_file_location(module_name, SCRIPTS / f"{script_name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@pytest.fixture
def gate(tmp_path, monkeypatch):
    module = load_gate("package_dependency_gate_under_test", "check_package_dependencies")
    (tmp_path / "scripts").mkdir()
    for app in ("alpha", "beta"):
        (tmp_path / app).mkdir()
        (tmp_path / app / "apps.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "BASELINE_PATH", tmp_path / "scripts" / "package_dependency_baseline.json")
    return module


def _write_baseline(gate, entries) -> None:
    gate.write_baseline(gate.BASELINE_PATH, entries)


class TestDependencyScan:
    def test_detects_services_utils_sdk_and_skips_others(self, gate, tmp_path):
        write(
            tmp_path,
            "alpha/views/x.py",
            "from beta.services.orders import create\n"
            "import beta.utils as helpers\n"
            "from beta.sdk.client import Client\n"
            "import beta.models\n"
            "from beta.contracts import get_something\n"
            "from alpha.services import local\n"
            "from os.path import join\n",
        )
        assert gate.scan() == {
            ("alpha/views/x.py", "beta.services"): 1,
            ("alpha/views/x.py", "beta.utils"): 1,
            ("alpha/views/x.py", "beta.sdk"): 1,
        }

    def test_top_level_control_flow_counted_lazy_skipped(self, gate, tmp_path):
        write(
            tmp_path,
            "alpha/views/y.py",
            "if True:\n"
            "    from beta.services import a\n"
            "try:\n"
            "    import beta.sdk as sdk\n"
            "except ImportError:\n"
            "    pass\n"
            "class Holder:\n"
            "    from beta.services import b\n"
            "def lazy():\n"
            "    from beta.services import c\n"
            "    return c\n",
        )
        assert gate.scan() == {
            ("alpha/views/y.py", "beta.services"): 1,
            ("alpha/views/y.py", "beta.sdk"): 1,
        }

    def test_import_alias_and_from_statement_counting(self, gate, tmp_path):
        write(
            tmp_path,
            "alpha/views/z.py",
            "import beta.services.a, beta.services.b\nfrom beta.services.x import first, second\n",
        )
        assert gate.scan() == {("alpha/views/z.py", "beta.services"): 3}

    def test_excluded_dirs_and_non_app_dirs_ignored(self, gate, tmp_path):
        write(tmp_path, "alpha/migrations/0001_initial.py", "from beta.services import a\n")
        write(tmp_path, "alpha/tests/test_x.py", "from beta.services import a\n")
        write(tmp_path, "gamma/mod.py", "from beta.services import a\n")
        assert gate.scan() == {}

    def test_workspace_member_app_scanned_by_package_path(self, gate, tmp_path):
        write(tmp_path, "packages/xadmin-gamma/gamma/apps.py", "")
        write(tmp_path, "packages/xadmin-gamma/gamma/views.py", "from beta.services import a\n")
        assert gate.scan() == {("packages/xadmin-gamma/gamma/views.py", "beta.services"): 1}


class TestDependencyGate:
    def test_new_violation_fails_with_location(self, gate, tmp_path, capsys):
        write(tmp_path, "alpha/views/x.py", "from beta.services.orders import create\n")
        _write_baseline(gate, [])

        assert gate.main([]) == 1
        output = capsys.readouterr().out
        assert "alpha/views/x.py: beta.services（当前 1，基线 0）" in output

    def test_missing_baseline_fails(self, gate, tmp_path, capsys):
        write(tmp_path, "alpha/views/x.py", "from beta.services import create\n")

        assert gate.main([]) == 1
        assert "基线文件不存在" in capsys.readouterr().out

    def test_bad_baseline_json_fails(self, gate, tmp_path, capsys):
        gate.BASELINE_PATH.write_text("{not json", encoding="utf-8")

        assert gate.main([]) == 1
        assert "不是合法 JSON" in capsys.readouterr().out
        assert gate.main(["--report"]) == 0

    def test_baseline_entry_exempts(self, gate, tmp_path, capsys):
        write(tmp_path, "alpha/views/x.py", "from beta.services.orders import create\n")
        _write_baseline(
            gate,
            [{"file": "alpha/views/x.py", "module": "beta.services", "count": 1, "reason": "存量"}],
        )

        assert gate.main([]) == 0
        assert "[ok]" in capsys.readouterr().out

    def test_count_growth_fails(self, gate, tmp_path, capsys):
        write(
            tmp_path,
            "alpha/views/x.py",
            "from beta.services.a import one\nfrom beta.services.b import two\n",
        )
        _write_baseline(
            gate,
            [{"file": "alpha/views/x.py", "module": "beta.services", "count": 1, "reason": "存量"}],
        )

        assert gate.main([]) == 1
        assert "alpha/views/x.py: beta.services（当前 2，基线 1）" in capsys.readouterr().out

    def test_lower_than_baseline_passes_with_hint(self, gate, tmp_path, capsys):
        write(tmp_path, "alpha/views/x.py", "from beta.services.a import one\n")
        _write_baseline(
            gate,
            [
                {"file": "alpha/views/x.py", "module": "beta.services", "count": 2, "reason": "存量"},
                {"file": "alpha/views/gone.py", "module": "beta.utils", "count": 1, "reason": "已清理"},
            ],
        )

        assert gate.main([]) == 0
        output = capsys.readouterr().out
        assert "低于基线" in output
        assert "alpha/views/x.py: beta.services（当前 1，基线 2）" in output
        assert "alpha/views/gone.py: beta.utils（当前 0，基线 1）" in output

    def test_report_mode_never_fails(self, gate, tmp_path, capsys):
        write(tmp_path, "alpha/views/x.py", "from beta.services import create\n")
        _write_baseline(gate, [])

        assert gate.main(["--report"]) == 0
        output = capsys.readouterr().out
        assert "alpha/views/x.py: beta.services（当前 1）" in output
        assert "alpha/views/x.py: beta.services（当前 1，基线 0）" in output

    def test_root_option_uses_root_local_baseline(self, gate, tmp_path, capsys):
        write(tmp_path, "scripts/package_dependency_baseline.json", json.dumps({"version": 1, "entries": []}))
        write(tmp_path, "alpha/views/x.py", "from beta.services import create\n")

        assert gate.main(["--root", str(tmp_path)]) == 1
        assert "alpha/views/x.py: beta.services（当前 1，基线 0）" in capsys.readouterr().out


class TestBaselineUpdate:
    def test_update_preserves_reason_and_defaults_new(self, gate, tmp_path, capsys):
        write(tmp_path, "alpha/views/old.py", "from beta.services import a\n")
        write(tmp_path, "alpha/views/new.py", "from beta.sdk import b\n")
        _write_baseline(
            gate,
            [{"file": "alpha/views/old.py", "module": "beta.services", "count": 1, "reason": "手工保留原因"}],
        )

        assert gate.main(["--update-baseline"]) == 0
        assert "2 个 (文件, 模块) 条目" in capsys.readouterr().out

        raw = gate.BASELINE_PATH.read_text(encoding="utf-8")
        assert raw.endswith("\n")
        assert '  "version": 1' in raw
        payload = json.loads(raw)
        assert payload["version"] == 1
        assert payload["entries"] == [
            {
                "file": "alpha/views/new.py",
                "module": "beta.sdk",
                "count": 1,
                "reason": gate.DEFAULT_REASON,
            },
            {
                "file": "alpha/views/old.py",
                "module": "beta.services",
                "count": 1,
                "reason": "手工保留原因",
            },
        ]

    def test_update_creates_baseline_when_absent(self, gate, tmp_path):
        write(tmp_path, "alpha/views/x.py", "from beta.services import a\n")
        assert not gate.BASELINE_PATH.exists()

        assert gate.main(["--update-baseline"]) == 0
        payload = json.loads(gate.BASELINE_PATH.read_text(encoding="utf-8"))
        assert payload["entries"] == [
            {
                "file": "alpha/views/x.py",
                "module": "beta.services",
                "count": 1,
                "reason": gate.DEFAULT_REASON,
            }
        ]
        assert gate.main([]) == 0

    def test_update_refuses_bad_existing_baseline(self, gate, tmp_path, capsys):
        write(tmp_path, "alpha/views/x.py", "from beta.services import a\n")
        gate.BASELINE_PATH.write_text("{not json", encoding="utf-8")

        assert gate.main(["--update-baseline"]) == 1
        assert "基线更新失败" in capsys.readouterr().out


class TestRepositoryBaselineIsEmpty:
    """真实仓库基线已归零：扫描面无跨 app services/utils/sdk 顶层依赖。"""

    def test_baseline_entries_empty(self):
        gate = load_gate("package_dependency_gate_repo_baseline", "check_package_dependencies")
        assert gate.load_baseline() == {}

    def test_repo_scan_is_empty(self):
        gate = load_gate("package_dependency_gate_repo_scan", "check_package_dependencies")
        assert gate.scan() == {}
