# -*- coding: utf-8 -*-
"""镜像硬剥离脚本（scripts/strip_disabled_packages.py）行为守护。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "strip_disabled_packages.py"


def load_script():
    spec = importlib.util.spec_from_file_location("strip_disabled_packages_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _manifest(package_id: str, *, assembly: str = "optional", requires: list[str] | None = None) -> str:
    payload = {
        "schemaVersion": 2,
        "id": package_id,
        "name": package_id,
        "version": "1.0.0",
        "kind": "official",
        "requires": requires or [],
        "backend": {
            "apps": [package_id],
            "appConfigs": [f"{package_id}.apps.{package_id.title()}Config"],
            "assembly": assembly,
            "order": 10,
        },
    }
    return json.dumps(payload, ensure_ascii=False)


@pytest.fixture
def mini_repo(tmp_path):
    root = tmp_path / "repo"
    _write(root / "packages/xadmin-chat/pyproject.toml", "[project]\nname='xadmin-chat'\n")
    _write(root / "packages/xadmin-chat/message/xadmin.json", _manifest("message"))
    _write(root / "packages/xadmin-chat/message/__init__.py", "")
    _write(root / "packages/xadmin-chat/message/apps.py", "class Config: pass\n")
    _write(root / "packages/xadmin-chat/message/migrations/0001_initial.py", "")
    _write(root / "packages/xadmin-chat/message/seeds/menu.json", "[]")
    _write(root / "packages/xadmin-dataset/pyproject.toml", "[project]\nname='xadmin-dataset'\n")
    _write(root / "packages/xadmin-dataset/dataset/xadmin.json", _manifest("dataset", requires=["approval"]))
    _write(root / "packages/xadmin-dataset/dataset/__init__.py", "")
    _write(root / "packages/xadmin-approval/pyproject.toml", "[project]\nname='xadmin-approval'\n")
    _write(root / "packages/xadmin-approval/approval/xadmin.json", _manifest("approval"))
    _write(root / "packages/xadmin-approval/approval/__init__.py", "")
    _write(root / "packages/xadmin-demo/pyproject.toml", "[project]\nname='xadmin-demo'\n")
    _write(root / "packages/xadmin-demo/demo/xadmin.json", _manifest("demo", assembly="xadmin-apps"))
    _write(root / "packages/xadmin-demo/demo/__init__.py", "")
    _write(root / "system/xadmin.json", _manifest("system", assembly="core"))
    _write(root / "system/__init__.py", "")
    return root


def test_official_id_whitelist_matches_runtime_assembly():
    script = load_script()
    from common.core.package.assembly import OFFICIAL_PACKAGE_IDS

    assert script.OFFICIAL_PACKAGE_IDS == OFFICIAL_PACKAGE_IDS


def test_real_repo_manifests_load_and_optional_set(mini_repo):
    script = load_script()
    entries = script.load_official_packages(REPO_ROOT)
    assert len(entries) == 22
    optional = {pid for pid, entry in entries.items() if entry.assembly == script.ASSEMBLY_OPTIONAL}
    assert optional == {
        "ai",
        "approval",
        "dataset",
        "integrations",
        "message",
        "open_platform",
        "plugin_market",
        "ldap",
        "ops_monitor",
        "datamask",
    }


def test_normalize_disable_splits_and_dedupes():
    script = load_script()
    assert script.normalize_disable("open_platform, message  open_platform") == ("open_platform", "message")
    assert script.normalize_disable(["ai,dataset", "ai"]) == ("ai", "dataset")
    assert script.normalize_disable("") == ()


def test_validate_disable_rejects_unknown_and_non_optional(mini_repo):
    script = load_script()
    entries = script.load_official_packages(mini_repo)
    with pytest.raises(script.StripError, match="未知官方包"):
        script.validate_disable(("ghost",), entries)
    with pytest.raises(script.StripError, match="不可摘除包"):
        script.validate_disable(("system",), entries)
    with pytest.raises(script.StripError, match="requires 冲突"):
        script.validate_disable(("approval",), entries)
    script.validate_disable(("approval", "dataset"), entries)


def test_dry_run_keeps_files_and_reports_plan(mini_repo):
    script = load_script()
    entries = script.load_official_packages(mini_repo)
    report = script.strip_packages(mini_repo, ("message",), entries, apply=False)
    assert report.applied is False
    assert report.disabled == ["message"]
    assert report.removed_files == 0
    assert (mini_repo / "packages/xadmin-chat/message/apps.py").is_file()
    assert (mini_repo / "packages/xadmin-chat/message/xadmin.json").is_file()
    assert report.packages[0]["removed"]


def test_apply_strips_sources_keeps_manifest_and_member_pyproject(mini_repo):
    script = load_script()
    entries = script.load_official_packages(mini_repo)
    report = script.strip_packages(mini_repo, ("message",), entries, apply=True)
    assert report.applied is True
    assert report.removed_files >= 4
    message_dir = mini_repo / "packages/xadmin-chat/message"
    assert (message_dir / "xadmin.json").is_file()
    assert not (message_dir / "__init__.py").exists()
    assert not (message_dir / "apps.py").exists()
    assert not (message_dir / "migrations").exists()
    assert not (message_dir / "seeds").exists()
    assert not (mini_repo / "packages/xadmin-chat/pyproject.toml").exists()
    # 未被摘除的成员保持完整
    assert (mini_repo / "packages/xadmin-dataset/dataset/__init__.py").is_file()
    assert (mini_repo / "packages/xadmin-dataset/pyproject.toml").is_file()
    # 报告记录保留清单
    assert report.packages[0]["kept_manifest"] is True


def test_apply_coupled_requires_both_removed(mini_repo):
    script = load_script()
    entries = script.load_official_packages(mini_repo)
    script.strip_packages(mini_repo, ("approval", "dataset"), entries, apply=True)
    assert (mini_repo / "packages/xadmin-approval/approval/xadmin.json").is_file()
    assert not (mini_repo / "packages/xadmin-approval/approval/__init__.py").exists()
    assert not (mini_repo / "packages/xadmin-dataset/dataset/__init__.py").exists()


def test_lock_package_disable_is_merged_and_applied(mini_repo):
    script = load_script()
    lock = mini_repo / "xadmin.lock"
    lock.write_text(json.dumps({"schemaVersion": 1, "packageDisable": ["message"]}), encoding="utf-8")
    options = script.build_parser().parse_args(["--root", str(mini_repo), "--lock", str(lock), "--apply"])
    assert script.main(["--root", str(mini_repo), "--lock", str(lock), "--apply"]) == 0
    assert options.lock == str(lock)
    assert not (mini_repo / "packages/xadmin-chat/message/apps.py").exists()
    assert (mini_repo / "packages/xadmin-chat/message/xadmin.json").is_file()


def test_invalid_lock_reports_error(mini_repo, capsys):
    script = load_script()
    lock = mini_repo / "xadmin.lock"
    lock.write_text(json.dumps({"schemaVersion": 1, "packageDisable": "message"}), encoding="utf-8")
    assert script.main(["--root", str(mini_repo), "--lock", str(lock)]) == 2
    assert "packageDisable" in capsys.readouterr().err


def test_profile_resolves_from_server_single_source():
    script = load_script()
    assert script.resolve_profile_disable(REPO_ROOT, "full") == ()
    assert script.resolve_profile_disable(REPO_ROOT, "standard") == ("open_platform", "integrations")
    assert set(script.resolve_profile_disable(REPO_ROOT, "minimal")) == {
        "open_platform",
        "integrations",
        "message",
        "dataset",
        "ai",
        "approval",
        "plugin_market",
        "ldap",
        "ops_monitor",
        "datamask",
    }


def test_parser_defaults_read_env(monkeypatch):
    script = load_script()
    monkeypatch.setenv("PACKAGE_DISABLE", "message")
    monkeypatch.setenv("PACKAGE_PROFILE", "standard")
    monkeypatch.setenv("PACKAGE_LOCK", "/tmp/xadmin.lock")
    options = script.build_parser().parse_args([])
    assert options.disable == "message"
    assert options.profile == "standard"
    assert options.lock == "/tmp/xadmin.lock"


def test_dockerfile_and_entrypoint_wire_strip():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG PACKAGE_DISABLE" in dockerfile
    assert "ARG PACKAGE_PROFILE" in dockerfile
    assert "ARG PACKAGE_LOCK" in dockerfile
    assert "strip_disabled_packages.py --root . --apply" in dockerfile
    entrypoint = (REPO_ROOT / "entrypoint.sh").read_text(encoding="utf-8")
    assert "build_pythonpath" in entrypoint
    assert "/data/xadmin-server/packages/*" in entrypoint
