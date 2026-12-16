# -*- coding: utf-8 -*-
"""插件一键安装（plugin_install）与 config.yml 注册单测。

不依赖真 pip / 真库：内核清单 API、安装执行器、``call_command`` 全部按需替换，
覆盖 dry-run 不落盘、坏清单 / 宿主不匹配的非零退出、XADMIN_APPS 幂等写入、
``--no-enable`` 与「已注册跳过」。
"""

import io
import json
from pathlib import Path

import pytest
import yaml
from django.core.management import call_command
from django.core.management.base import CommandError

from common.core.plugin_manifest import PluginManifest, PluginManifestError
from devtools.management.commands import plugin_install as cmd_module
from devtools.services.config_registration import register_apps


def _manifest(**overrides) -> PluginManifest:
    data = {
        "id": "my_plugin",
        "name": "我的插件",
        "version": "1.0.0",
        "host": ">=5.1",
        "apps": ("my_plugin",),
        "root": Path("/tmp/my-plugin"),
    }
    data.update(overrides)
    return PluginManifest(**data)


@pytest.fixture
def plugin_dir(tmp_path):
    root = tmp_path / "my-plugin"
    root.mkdir()
    (root / "plugin.json").write_text('{"id": "my_plugin"}', encoding="utf-8")
    return root


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("# 宿主配置\nXADMIN_APPS:\n  - demo  # 保留注释\nDEBUG: false\n", encoding="utf-8")
    return path


@pytest.fixture
def patched(monkeypatch, plugin_dir, config_file):
    """默认全绿的内核清单 API / call_command 替身（各用例按需改写其中一个）。"""

    monkeypatch.setattr(cmd_module, "load_manifest", lambda path: _manifest(root=Path(path).parent))
    monkeypatch.setattr(cmd_module, "validate_manifest", lambda manifest, host: [])
    monkeypatch.setattr(cmd_module, "_find_config", lambda: config_file)
    calls: list[tuple] = []
    monkeypatch.setattr(cmd_module, "call_command", lambda *args, **kwargs: calls.append(args))
    return calls


def test_dry_run_plans_only(plugin_dir, config_file, patched):
    before = config_file.read_text(encoding="utf-8")
    out = io.StringIO()

    call_command("plugin_install", str(plugin_dir), "--dry-run", stdout=out)

    assert config_file.read_text(encoding="utf-8") == before, "dry-run 不得写 config"
    assert patched == [], "dry-run 不得执行 migrate / 种子 / doctor"
    text = out.getvalue()
    assert "将执行" in text
    assert "doctor --plugin my_plugin" in text


def test_unreadable_manifest_fails(plugin_dir, monkeypatch):
    def boom(path):
        raise PluginManifestError(f"{path} 缺少必填字段 id（非空字符串）")

    monkeypatch.setattr(cmd_module, "load_manifest", boom)

    with pytest.raises(CommandError) as exc:
        call_command("plugin_install", str(plugin_dir))

    message = str(exc.value)
    assert "plugin.json" in message
    assert "下一步" in message, "错误信息必须给出下一步命令"


def test_missing_manifest_in_dir_fails(plugin_dir):
    (plugin_dir / "plugin.json").unlink()

    with pytest.raises(CommandError) as exc:
        call_command("plugin_install", str(plugin_dir))

    assert "plugin.json" in str(exc.value)


def test_host_version_mismatch_blocks(plugin_dir, monkeypatch):
    monkeypatch.setattr(cmd_module, "load_manifest", lambda path: _manifest(host=">=9.0"))
    monkeypatch.setattr(
        cmd_module,
        "validate_manifest",
        lambda manifest, host: [f"host 约束 {manifest.host} 不包含当前宿主版本 {host}"],
    )
    out = io.StringIO()

    with pytest.raises(CommandError) as exc:
        call_command("plugin_install", str(plugin_dir), stdout=out)

    assert "宿主版本" in out.getvalue(), "校验错误需逐条打印"
    assert "校验未通过" in str(exc.value)


def test_unknown_target_fails(monkeypatch):
    monkeypatch.setattr(cmd_module, "plugin_manifest_path", lambda label: None)

    with pytest.raises(CommandError) as exc:
        call_command("plugin_install", "not_installed_plugin")

    assert "doctor" in str(exc.value)


def test_missing_config_gives_next_step(plugin_dir, monkeypatch):
    monkeypatch.setattr(cmd_module, "load_manifest", lambda path: _manifest())
    monkeypatch.setattr(cmd_module, "validate_manifest", lambda manifest, host: [])
    monkeypatch.setattr(cmd_module, "_find_config", lambda: None)

    with pytest.raises(CommandError) as exc:
        call_command("plugin_install", str(plugin_dir), "--no-install", "--skip-migrate", "--skip-seeds")

    assert "config_example.yml" in str(exc.value)


def test_no_enable_does_not_touch_config(plugin_dir, config_file, patched, monkeypatch):
    monkeypatch.setattr(cmd_module, "register_apps", lambda *args, **kwargs: pytest.fail("--no-enable 不应写 config"))
    before = config_file.read_text(encoding="utf-8")
    out = io.StringIO()

    call_command(
        "plugin_install",
        str(plugin_dir),
        "--no-enable",
        "--no-install",
        "--skip-migrate",
        "--skip-seeds",
        stdout=out,
    )

    assert config_file.read_text(encoding="utf-8") == before
    assert "--no-enable" in out.getvalue()


def test_already_registered_is_skipped(plugin_dir, monkeypatch, tmp_path):
    config = tmp_path / "config.yml"
    config.write_text("XADMIN_APPS:\n  - my_plugin\n", encoding="utf-8")
    monkeypatch.setattr(cmd_module, "load_manifest", lambda path: _manifest())
    monkeypatch.setattr(cmd_module, "validate_manifest", lambda manifest, host: [])
    monkeypatch.setattr(cmd_module, "_find_config", lambda: config)
    monkeypatch.setattr(cmd_module, "call_command", lambda *args, **kwargs: None)
    before = config.read_text(encoding="utf-8")
    out = io.StringIO()

    call_command(
        "plugin_install",
        str(plugin_dir),
        "--no-install",
        "--skip-migrate",
        "--skip-seeds",
        stdout=out,
    )

    assert config.read_text(encoding="utf-8") == before
    assert "已在" in out.getvalue()


def test_enable_writes_new_app(plugin_dir, config_file, patched):
    out = io.StringIO()

    call_command(
        "plugin_install",
        str(plugin_dir),
        "--no-install",
        "--skip-migrate",
        "--skip-seeds",
        stdout=out,
    )

    parsed = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert sorted(parsed["XADMIN_APPS"]) == ["demo", "my_plugin"]
    assert "+my_plugin" in out.getvalue()


def test_json_output_is_machine_readable(plugin_dir, patched):
    out = io.StringIO()

    call_command("plugin_install", str(plugin_dir), "--dry-run", "--json", stdout=out)

    payload = json.loads(out.getvalue())
    assert payload["plugin"]["id"] == "my_plugin"
    assert payload["dry_run"] is True
    assert payload["ok"] is True
    assert {step["step"] for step in payload["steps"]} == {"install", "enable", "migrate", "seeds", "selfcheck"}


def test_deprecation_notice_on_stderr_and_json_stdout_pure(plugin_dir, patched):
    out, err = io.StringIO(), io.StringIO()

    call_command("plugin_install", str(plugin_dir), "--dry-run", "--json", stdout=out, stderr=err)

    assert "[deprecated]" in err.getvalue()
    assert "[deprecated]" not in out.getvalue()
    payload = json.loads(out.getvalue())
    assert payload["ok"] is True
    assert payload["dry_run"] is True


def test_seed_step_reports_permission_gaps(plugin_dir, config_file, monkeypatch):
    monkeypatch.setattr(cmd_module, "load_manifest", lambda path: _manifest())
    monkeypatch.setattr(cmd_module, "validate_manifest", lambda manifest, host: [])
    monkeypatch.setattr(cmd_module, "_find_config", lambda: config_file)

    def fake_call(name, *args, **kwargs):
        if name == "sync_menu_permissions":
            kwargs["stdout"].write("[权限] 扫描路由 10 条 / 权限点 3 个；缺口 2 条 → 计划新增 2 个（无法归属 0）")

    monkeypatch.setattr(cmd_module, "call_command", fake_call)
    out = io.StringIO()

    call_command(
        "plugin_install",
        str(plugin_dir),
        "--no-install",
        "--skip-migrate",
        stdout=out,
    )

    assert "权限点仍有 2 条缺口" in out.getvalue()
    assert "sync_menu_permissions --update-seed" in out.getvalue()


def test_doctor_without_plugin_option_degrades(plugin_dir, config_file, monkeypatch):
    monkeypatch.setattr(cmd_module, "load_manifest", lambda path: _manifest())
    monkeypatch.setattr(cmd_module, "validate_manifest", lambda manifest, host: [])
    monkeypatch.setattr(cmd_module, "_find_config", lambda: config_file)
    monkeypatch.setattr(cmd_module, "register_apps", lambda *args, **kwargs: [])

    def legacy_doctor(name, *args, **kwargs):
        if name == "doctor":
            raise TypeError("Unknown option(s) for doctor command: --plugin")

    monkeypatch.setattr(cmd_module, "call_command", legacy_doctor)
    out = io.StringIO()

    call_command(
        "plugin_install",
        str(plugin_dir),
        "--no-install",
        "--skip-migrate",
        "--skip-seeds",
        stdout=out,
    )

    assert "未支持 --plugin" in out.getvalue()
    assert "python manage.py doctor（全量自检）" in out.getvalue()


PACKAGE_MANIFEST = {
    "schemaVersion": 2,
    "id": "my_package",
    "name": "我的包",
    "version": "1.0.0",
    "host": ">=5.0",
    "backend": {"apps": ["my_package"]},
    "frontend": {"mode": "bundled", "extensions": "my-package"},
    "contracts": {"provides": [{"name": "guarded_models", "version": "1"}]},
    "modules": [{"id": "my_package"}],
    "seeds": ["seeds"],
}


@pytest.fixture
def package_dir(tmp_path):
    root = tmp_path / "my-package"
    root.mkdir()
    (root / "xadmin.json").write_text(json.dumps(PACKAGE_MANIFEST, ensure_ascii=False), encoding="utf-8")
    return root


def test_v2_dry_run_plans_only(package_dir, config_file, patched):
    before = config_file.read_text(encoding="utf-8")
    out = io.StringIO()

    call_command("plugin_install", str(package_dir), "--dry-run", stdout=out)

    assert config_file.read_text(encoding="utf-8") == before, "dry-run 不得写 config"
    assert patched == [], "dry-run 不得执行 migrate / 种子 / doctor"
    text = out.getvalue()
    assert "将执行" in text
    assert "xadmin.json" in text
    assert "doctor --plugin my_package" in text


def test_v2_json_output_is_machine_readable(package_dir, patched):
    out = io.StringIO()

    call_command("plugin_install", str(package_dir), "--dry-run", "--json", stdout=out)

    payload = json.loads(out.getvalue())
    assert payload["plugin"] == {
        "id": "my_package",
        "name": "我的包",
        "version": "1.0.0",
        "apps": ["my_package"],
    }
    assert payload["dry_run"] is True
    assert payload["ok"] is True
    assert {step["step"] for step in payload["steps"]} == {"install", "enable", "migrate", "seeds", "selfcheck"}


def test_v2_validation_failure_prints_codes(package_dir):
    payload = {**PACKAGE_MANIFEST, "host": ">=9,<10"}
    (package_dir / "xadmin.json").write_text(json.dumps(payload), encoding="utf-8")
    out = io.StringIO()

    with pytest.raises(CommandError) as exc:
        call_command("plugin_install", str(package_dir), stdout=out)

    assert "XADM-PKG-206" in str(exc.value)
    assert "XADM-PKG-206" in out.getvalue()
    assert "校验未通过" in str(exc.value)


def test_v2_broken_json_reports_101(package_dir):
    (package_dir / "xadmin.json").write_text("{not json", encoding="utf-8")
    out = io.StringIO()

    with pytest.raises(CommandError) as exc:
        call_command("plugin_install", str(package_dir), stdout=out)

    assert "XADM-PKG-101" in str(exc.value)
    assert "XADM-PKG-101" in out.getvalue()


def test_v2_no_enable_does_not_touch_config(package_dir, config_file, patched, monkeypatch):
    monkeypatch.setattr(cmd_module, "register_apps", lambda *args, **kwargs: pytest.fail("--no-enable 不应写 config"))
    before = config_file.read_text(encoding="utf-8")
    out = io.StringIO()

    call_command(
        "plugin_install",
        str(package_dir),
        "--no-enable",
        "--no-install",
        "--skip-migrate",
        "--skip-seeds",
        stdout=out,
    )

    assert config_file.read_text(encoding="utf-8") == before
    assert "--no-enable" in out.getvalue()


def test_v2_xadmin_json_preferred_over_plugin_json(package_dir, patched):
    legacy = {"id": "old_plugin", "name": "Old", "version": "0.1.0", "apps": ["old_plugin"]}
    (package_dir / "plugin.json").write_text(json.dumps(legacy), encoding="utf-8")
    out = io.StringIO()

    call_command("plugin_install", str(package_dir), "--dry-run", "--json", stdout=out)

    payload = json.loads(out.getvalue())
    assert payload["plugin"]["id"] == "my_package"


def test_v2_distribution_root_with_nested_manifest(package_dir, patched):
    root = package_dir.parent
    out = io.StringIO()

    call_command("plugin_install", str(root), "--dry-run", "--json", stdout=out)

    payload = json.loads(out.getvalue())
    assert payload["plugin"]["id"] == "my_package"
    assert payload["ok"] is True


def test_register_apps_keeps_comments_and_is_idempotent(config_file):
    assert register_apps(config_file, ["my_plugin"]) == ["my_plugin"]

    text = config_file.read_text(encoding="utf-8")
    assert "# 保留注释" in text, "文本级编辑必须保留原注释"
    assert sorted(yaml.safe_load(text)["XADMIN_APPS"]) == ["demo", "my_plugin"]
    assert register_apps(config_file, ["my_plugin"]) == []
    assert config_file.read_text(encoding="utf-8") == text


def test_register_apps_handles_inline_and_missing_key(tmp_path):
    inline = tmp_path / "inline.yml"
    inline.write_text("XADMIN_APPS: [demo]  # 注释\n", encoding="utf-8")
    assert register_apps(inline, ["p1", "p2"]) == ["p1", "p2"]
    inline_text = inline.read_text(encoding="utf-8")
    assert yaml.safe_load(inline_text)["XADMIN_APPS"] == ["demo", "p1", "p2"]
    assert "# 注释" in inline_text

    fresh = tmp_path / "fresh.yml"
    fresh.write_text("DEBUG: false\n", encoding="utf-8")
    assert register_apps(fresh, ["p1"]) == ["p1"]
    assert yaml.safe_load(fresh.read_text(encoding="utf-8"))["XADMIN_APPS"] == ["p1"]
