# -*- coding: utf-8 -*-
"""``xadmin package seeds`` 对账单测：内置包零问题、五类问题码探针、JSON 纯度与人类输出。"""

import io
import json
from pathlib import Path
from types import SimpleNamespace

from django.core.management import call_command

from common.core.package import BackendDeclaration, PackageManifest, PackageRecord
from devtools.services.xadmin_cli import seeds as seeds_cli


def _run(*args):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


class _FakeApps:
    """最小 django.apps 替身：隔离真实 app 注册表，避免污染文件系统。"""

    def __init__(self, configs=()):
        self._configs = list(configs)
        self._by_label = {config.label: config for config in self._configs}

    def get_app_config(self, label):
        if label not in self._by_label:
            raise LookupError(label)
        return self._by_label[label]

    def get_app_configs(self):
        return iter(self._configs)


def _fake_app(label, path):
    return SimpleNamespace(label=label, name=f"{label}.apps", path=str(path))


def _patch_cli(monkeypatch, records, configs=()):
    monkeypatch.setattr(seeds_cli, "discover_package_records", lambda: list(records))
    monkeypatch.setattr(seeds_cli, "django_apps", _FakeApps(configs))


def _record(package_id, *, apps=None, seeds=("seeds",), manifest_path=""):
    manifest = PackageManifest(
        id=package_id,
        name=f"{package_id} 名称",
        version="0.1.0",
        kind="official",
        backend=BackendDeclaration(apps=tuple(apps) if apps is not None else (package_id,)),
        seeds=tuple(seeds),
    )
    return PackageRecord(manifest=manifest, source="xadmin.json", entry=package_id, manifest_path=manifest_path)


def _write_seed_dir(
    package_dir,
    *,
    app,
    files=("menu.json",),
    create_files=True,
    overrides=None,
    extra_files=(),
):
    seeds = package_dir / "seeds"
    seeds.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "app": app,
        "files": [
            {"name": name, "model": "system.menu", "kind": "contract", "order": 10 * (index + 1)}
            for index, name in enumerate(files)
        ],
    }
    if overrides:
        payload.update(overrides)
    (seeds / "manifest.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    if create_files:
        for name in files:
            target = seeds / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("[]", encoding="utf-8")
    for name in extra_files:
        target = seeds / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}", encoding="utf-8")
    return seeds


# ---------------------------------------------------------------- 内置包与 JSON 协议


def test_builtin_packages_reconcile_clean_json():
    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert set(payload) == {"ok", "checked", "declared", "entries", "problems"}
    assert payload["ok"] is True
    assert payload["problems"] == []
    assert payload["checked"] > 0
    assert payload["declared"] == len(payload["entries"]) >= 15
    assert all(entry["ok"] for entry in payload["entries"])
    system = next(entry for entry in payload["entries"] if entry["package"] == "system")
    assert system == {
        "package": "system",
        "app": "system",
        "path": "system/seeds",
        "manifest": "system/seeds/manifest.json",
        "files": 5,
        "ok": True,
    }


# ---------------------------------------------------------------- 示例插件种子字段合法性


def test_example_plugin_seed_fixtures_match_current_models():
    """示例插件 seeds 的 fixture 字段必须是当前模型字段（陈旧字段会让 load_init_json 失败）。"""

    from django.core.exceptions import FieldDoesNotExist

    examples = Path(__file__).resolve().parents[3] / "examples"
    fixtures = [path for path in sorted(examples.rglob("seeds/*.json")) if path.name != "manifest.json"]
    assert fixtures, "未找到示例插件种子 fixture"
    for path in fixtures:
        items = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(items, list), path
        for item in items:
            model = _model_for_fixture(item, path)
            for field_name in item.get("fields", {}):
                try:
                    model._meta.get_field(field_name)
                except FieldDoesNotExist as exc:
                    raise AssertionError(f"{path}：{item['model']} 无字段 {field_name}") from exc


def _model_for_fixture(item, path):
    from django.apps import apps as django_apps

    try:
        return django_apps.get_model(item["model"])
    except (KeyError, LookupError) as exc:
        raise AssertionError(f"{path}：fixture 引用了未知模型 {item.get('model')!r}") from exc


# ---------------------------------------------------------------- 五类问题码探针


def test_probe_seed_001_missing_dir_and_manifest(tmp_path, monkeypatch):
    missing = tmp_path / "missing_pkg"
    missing.mkdir()
    record = _record("missing_pkg", apps=["missing_pkg"], manifest_path=str(missing / "xadmin.json"))
    _patch_cli(monkeypatch, [record])

    code, stdout, stderr = _run("package", "seeds", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    entry = payload["entries"][0]
    assert entry["ok"] is False
    assert entry["manifest"] is None
    assert entry["files"] == 0
    assert entry["app"] == "missing_pkg"
    problem = payload["problems"][0]
    assert problem["code"] == "XADM-SEED-001"
    assert problem["package"] == "missing_pkg"
    assert problem["path"] == str((missing / "seeds").resolve())
    assert "XADM-SEED-001" in stderr

    no_manifest = tmp_path / "no_manifest_pkg"
    (no_manifest / "seeds").mkdir(parents=True)
    record = _record(
        "no_manifest_pkg",
        apps=["no_manifest_pkg"],
        manifest_path=str(no_manifest / "xadmin.json"),
    )
    _patch_cli(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["entries"][0]["ok"] is False
    assert payload["entries"][0]["manifest"] is None
    problem = payload["problems"][0]
    assert problem["code"] == "XADM-SEED-001"
    assert problem["path"] == str((no_manifest / "seeds" / "manifest.json").resolve())


def test_probe_seed_002_bad_json_and_invalid_schema(tmp_path, monkeypatch):
    bad_json = tmp_path / "bad_json_pkg"
    seeds = bad_json / "seeds"
    seeds.mkdir(parents=True)
    (seeds / "manifest.json").write_text("{not json", encoding="utf-8")
    record = _record("bad_json_pkg", apps=["bad_json_pkg"], manifest_path=str(bad_json / "xadmin.json"))
    _patch_cli(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 1
    payload = json.loads(stdout)
    entry = payload["entries"][0]
    assert entry["ok"] is False
    assert entry["files"] == 0
    assert entry["manifest"] == str((seeds / "manifest.json").resolve())
    assert [problem["code"] for problem in payload["problems"]] == ["XADM-SEED-002"]
    assert "无法解析" in payload["problems"][0]["message"]

    bad_schema = tmp_path / "bad_schema_pkg"
    seeds = bad_schema / "seeds"
    seeds.mkdir(parents=True)
    raw = {"version": 2, "app": "", "files": "oops"}
    (seeds / "manifest.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    record = _record("bad_schema_pkg", apps=["bad_schema_pkg"], manifest_path=str(bad_schema / "xadmin.json"))
    _patch_cli(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["entries"][0]["ok"] is False
    problems = payload["problems"]
    assert problems and {problem["code"] for problem in problems} == {"XADM-SEED-002"}
    messages = " ".join(problem["message"] for problem in problems)
    assert "version" in messages
    assert "app" in messages
    assert "files" in messages


def test_probe_seed_002_missing_declared_files_and_grants(tmp_path, monkeypatch):
    pkg = tmp_path / "missing_files_pkg"
    seeds = _write_seed_dir(
        pkg,
        app="missing_files_pkg",
        files=("menu.json", "missing.json"),
        create_files=False,
        overrides={"grants": "grants.json"},
    )
    (seeds / "menu.json").write_text("[]", encoding="utf-8")
    record = _record(
        "missing_files_pkg",
        apps=["missing_files_pkg"],
        manifest_path=str(pkg / "xadmin.json"),
    )
    _patch_cli(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 1
    payload = json.loads(stdout)
    entry = payload["entries"][0]
    assert entry["ok"] is False
    assert entry["files"] == 2
    assert entry["app"] == "missing_files_pkg"
    problems = payload["problems"]
    assert [problem["code"] for problem in problems] == ["XADM-SEED-002", "XADM-SEED-002"]
    messages = " ".join(problem["message"] for problem in problems)
    assert "missing.json" in messages
    assert "grants.json" in messages
    paths = {problem["path"] for problem in problems}
    assert str((seeds / "missing.json").resolve()) in paths
    assert str((seeds / "grants.json").resolve()) in paths


def test_probe_seed_003_app_not_in_package(tmp_path, monkeypatch):
    pkg = tmp_path / "mismatch_pkg"
    _write_seed_dir(pkg, app="foreign_app")
    record = _record("mismatch_pkg", apps=["mismatch_pkg"], manifest_path=str(pkg / "xadmin.json"))
    _patch_cli(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 1
    payload = json.loads(stdout)
    entry = payload["entries"][0]
    assert entry["app"] == "foreign_app"
    assert entry["ok"] is False
    problem = payload["problems"][0]
    assert problem["code"] == "XADM-SEED-003"
    assert problem["package"] == "mismatch_pkg"
    assert problem["path"] == str((pkg / "seeds" / "manifest.json").resolve())
    assert "foreign_app" in problem["message"]

    ok_pkg = tmp_path / "member_pkg"
    _write_seed_dir(ok_pkg, app="member_b")
    record = _record(
        "member_pkg",
        apps=["member_a", "member_b"],
        manifest_path=str(ok_pkg / "xadmin.json"),
    )
    _patch_cli(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 0
    assert json.loads(stdout)["problems"] == []


def test_probe_seed_004_installed_app_not_declared(tmp_path, monkeypatch):
    undeclared = tmp_path / "undeclared_app"
    undeclared_seeds = _write_seed_dir(undeclared, app="undeclared_app")
    declared = tmp_path / "declared_app"
    _write_seed_dir(declared, app="declared_app")
    record = _record(
        "declared_pkg",
        apps=["declared_app"],
        manifest_path=str(declared / "xadmin.json"),
    )
    configs = [
        _fake_app("undeclared_app", undeclared),
        _fake_app("declared_app", declared),
    ]
    _patch_cli(monkeypatch, [record], configs)

    code, stdout, stderr = _run("package", "seeds", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert len(payload["entries"]) == 1
    assert payload["entries"][0]["ok"] is True
    assert [problem["code"] for problem in payload["problems"]] == ["XADM-SEED-004"]
    problem = payload["problems"][0]
    assert problem["package"] == "undeclared_app"
    assert problem["path"] == str((undeclared_seeds / "manifest.json").resolve())
    assert "未被任何包清单声明" in problem["message"]
    assert "XADM-SEED-004" in stderr


def test_probe_seed_005_duplicate_declarations_across_manifests(tmp_path, monkeypatch):
    pkg_a = tmp_path / "pkg_a"
    seeds_a = _write_seed_dir(
        pkg_a,
        app="pkg_a",
        overrides={
            "url_prefixes": ["api/dup/"],
            "config_keys": ["DUP_KEY"],
            "dict_codes": ["dup_code"],
        },
    )
    pkg_b = tmp_path / "pkg_b"
    seeds_b = _write_seed_dir(
        pkg_b,
        app="pkg_b",
        overrides={
            "url_prefixes": ["api/dup/"],
            "config_keys": ["DUP_KEY"],
            "dict_codes": ["dup_code"],
        },
    )
    records = [
        _record("pkg_a", apps=["pkg_a"], manifest_path=str(pkg_a / "xadmin.json")),
        _record("pkg_b", apps=["pkg_b"], manifest_path=str(pkg_b / "xadmin.json")),
    ]
    _patch_cli(monkeypatch, records)

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert all(entry["ok"] for entry in payload["entries"])
    problems = payload["problems"]
    assert len(problems) == 3
    assert {problem["code"] for problem in problems} == {"XADM-SEED-005"}
    display_a = str((seeds_a / "manifest.json").resolve())
    display_b = str((seeds_b / "manifest.json").resolve())
    expected = {
        "url_prefixes": "api/dup/",
        "config_keys": "DUP_KEY",
        "dict_codes": "dup_code",
    }
    for field_name, key in expected.items():
        problem = next(item for item in problems if field_name in item["message"])
        assert key in problem["message"]
        assert display_a in problem["message"]
        assert display_b in problem["message"]
        assert problem["package"] == "pkg_a"
        assert problem["path"] == display_a


def test_probe_seed_005_duplicate_within_single_manifest(tmp_path, monkeypatch):
    pkg = tmp_path / "self_dup_pkg"
    _write_seed_dir(pkg, app="self_dup_pkg", overrides={"config_keys": ["SAME", "SAME"]})
    record = _record("self_dup_pkg", apps=["self_dup_pkg"], manifest_path=str(pkg / "xadmin.json"))
    _patch_cli(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert [problem["code"] for problem in payload["problems"]] == ["XADM-SEED-005"]
    assert "SAME" in payload["problems"][0]["message"]
    assert payload["entries"][0]["ok"] is True


# ---------------------------------------------------------------- 包根解析与人类输出


def test_package_root_falls_back_to_app_config(tmp_path, monkeypatch):
    pkg = tmp_path / "legacy_pkg"
    seeds = _write_seed_dir(pkg, app="legacy_app")
    record = _record("legacy_app", apps=["legacy_app"], manifest_path="")
    _patch_cli(monkeypatch, [record], [_fake_app("legacy_app", pkg)])

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 0
    payload = json.loads(stdout)
    entry = payload["entries"][0]
    assert entry["ok"] is True
    assert entry["path"] == str((pkg / "seeds").resolve())
    assert entry["manifest"] == str((seeds / "manifest.json").resolve())


def test_human_table_columns_and_summary(tmp_path, monkeypatch):
    pkg = tmp_path / "human_pkg"
    _write_seed_dir(pkg, app="human_app")
    record = _record("human_pkg", apps=["human_app"], manifest_path=str(pkg / "xadmin.json"))
    _patch_cli(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "seeds")

    assert code == 0
    for column in ("包", "APPS", "种子目录", "APP", "种子数", "状态"):
        assert column in stdout
    assert "human_pkg" in stdout
    assert "human_app" in stdout
    assert "通过" in stdout
    assert "问题 0 个" in stdout


def test_human_empty_declaration_hint(monkeypatch):
    record = _record("no_seed_pkg", apps=["no_seed_pkg"], seeds=())
    _patch_cli(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "seeds")

    assert code == 0
    assert "未发现" in stdout
    assert "APPS" not in stdout

    code, stdout, _stderr = _run("package", "seeds", "--json")

    assert code == 0
    assert json.loads(stdout) == {
        "ok": True,
        "checked": 1,
        "declared": 0,
        "entries": [],
        "problems": [],
    }
