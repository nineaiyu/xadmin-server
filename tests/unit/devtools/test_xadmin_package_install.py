# -*- coding: utf-8 -*-
"""``xadmin package install`` 单测：清单校验、步骤开关、输出形状、退出码与配置注册。

不依赖真 pip / 真库：安装执行器、``call_command``、配置定位均按需替换。
"""

import io
import json

import pytest
import yaml
from django.core.management import call_command
from django.core.management.base import CommandError

from devtools.services.config_registration import register_apps
from devtools.services.xadmin_cli import package_install as install_module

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


def _run(*args):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except CommandError as exc:
        code = 1
        err.write(str(exc))
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def package_dir(tmp_path):
    root = tmp_path / "my-package"
    root.mkdir()
    (root / "xadmin.json").write_text(json.dumps(PACKAGE_MANIFEST, ensure_ascii=False), encoding="utf-8")
    return root


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("# 宿主配置\nXADMIN_APPS:\n  - demo  # 保留注释\nDEBUG: false\n", encoding="utf-8")
    return path


@pytest.fixture
def patched(monkeypatch, config_file):
    """默认全绿的配置定位 / call_command / INSTALLED_APPS 替身（各用例按需改写其中一个）。"""

    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    # 既有步骤用例模拟 app 已在当前进程 INSTALLED_APPS（重跑 / pending-restart 由新增用例覆盖）
    monkeypatch.setattr(install_module, "missing_installed_apps", lambda apps: [])
    calls: list[tuple] = []
    monkeypatch.setattr(install_module, "call_command", lambda *args, **kwargs: calls.append(args))
    return calls


def test_dry_run_plans_only(package_dir, config_file, patched):
    before = config_file.read_text(encoding="utf-8")
    code, stdout, _stderr = _run("package", "install", str(package_dir), "--dry-run")

    assert code == 0
    assert config_file.read_text(encoding="utf-8") == before, "dry-run 不得写 config"
    assert patched == [], "dry-run 不得执行 migrate / 种子 / doctor"
    assert "将执行" in stdout
    assert "xadmin.json" in stdout
    assert "doctor --plugin my_package" in stdout


def test_dry_run_json_is_machine_readable(package_dir, patched):
    code, stdout, stderr = _run("package", "install", str(package_dir), "--dry-run", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["plugin"] == {
        "id": "my_package",
        "name": "我的包",
        "version": "1.0.0",
        "apps": ["my_package"],
    }
    assert payload["dry_run"] is True
    assert payload["ok"] is True
    assert {step["step"] for step in payload["steps"]} == {"install", "enable", "migrate", "seeds", "selfcheck"}
    assert stdout.strip().startswith("{") and stdout.strip().endswith("}")
    assert "[xadmin package install]" in stderr


def test_json_mode_routes_call_command_output_to_stderr(package_dir, config_file, monkeypatch):
    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "missing_installed_apps", lambda apps: [])

    def noisy_call_command(name, *args, **kwargs):
        stream = kwargs["stdout"]
        stream.write(f"human output: {name}\n")

    monkeypatch.setattr(install_module, "call_command", noisy_call_command)
    code, stdout, stderr = _run("package", "install", str(package_dir), "--no-install", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert "human output: migrate" in stderr
    assert "human output: migrate" not in stdout


def test_app_without_migrations_is_skipped(tmp_path, monkeypatch):
    from django.apps import apps as django_apps

    from devtools.services.xadmin_cli.package_install_runtime import app_has_no_migrations

    class _FakeAppConfig:
        path = str(tmp_path)

    monkeypatch.setitem(django_apps.app_configs, "probe_no_migrations", _FakeAppConfig())
    assert app_has_no_migrations("probe_no_migrations") is True
    (tmp_path / "migrations").mkdir()
    (tmp_path / "migrations" / "__init__.py").write_text("", encoding="utf-8")
    assert app_has_no_migrations("probe_no_migrations") is True
    (tmp_path / "migrations" / "0001_initial.py").write_text("", encoding="utf-8")
    assert app_has_no_migrations("probe_no_migrations") is False


def test_unreadable_manifest_reports_101(package_dir):
    (package_dir / "xadmin.json").write_text("{not json", encoding="utf-8")
    code, _stdout, stderr = _run("package", "install", str(package_dir))

    assert code == 1
    assert "XADM-PKG-101" in stderr


def test_missing_manifest_in_dir_fails(package_dir):
    (package_dir / "xadmin.json").unlink()
    code, _stdout, stderr = _run("package", "install", str(package_dir))

    assert code == 1
    assert "xadmin.json" in stderr
    assert "下一步" in stderr


def test_host_version_mismatch_blocks(package_dir):
    broken = {**PACKAGE_MANIFEST, "host": ">=9,<10"}
    (package_dir / "xadmin.json").write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    code, _stdout, stderr = _run("package", "install", str(package_dir))

    assert code == 1
    assert "XADM-PKG-206" in stderr
    assert "校验未通过" in stderr


def test_unknown_target_fails(monkeypatch):
    monkeypatch.setattr(install_module, "v2_manifest_path", lambda label: None)
    code, _stdout, stderr = _run("package", "install", "not_installed_plugin")

    assert code == 1
    assert "doctor" in stderr


def test_missing_config_gives_next_step(package_dir, monkeypatch):
    monkeypatch.setattr(install_module, "find_config", lambda: None)
    code, _stdout, stderr = _run(
        "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds"
    )

    assert code == 1
    assert "config_example.yml" in stderr


def test_no_enable_does_not_touch_config(package_dir, config_file, patched, monkeypatch):
    monkeypatch.setattr(
        install_module, "register_apps", lambda *args, **kwargs: pytest.fail("--no-enable 不应写 config")
    )
    before = config_file.read_text(encoding="utf-8")
    code, stdout, _stderr = _run(
        "package",
        "install",
        str(package_dir),
        "--no-enable",
        "--no-install",
        "--skip-migrate",
        "--skip-seeds",
    )

    assert code == 0
    assert config_file.read_text(encoding="utf-8") == before
    assert "--no-enable" in stdout


def test_already_registered_is_skipped(package_dir, tmp_path, monkeypatch):
    config = tmp_path / "config.yml"
    config.write_text("XADMIN_APPS:\n  - my_package\n", encoding="utf-8")
    monkeypatch.setattr(install_module, "find_config", lambda: config)
    monkeypatch.setattr(install_module, "missing_installed_apps", lambda apps: [])
    monkeypatch.setattr(install_module, "call_command", lambda *args, **kwargs: None)
    before = config.read_text(encoding="utf-8")
    code, stdout, _stderr = _run(
        "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds"
    )

    assert code == 0
    assert config.read_text(encoding="utf-8") == before
    assert "已在" in stdout


def test_enable_writes_new_app(package_dir, config_file, patched):
    code, stdout, _stderr = _run(
        "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds"
    )

    assert code == 0
    parsed = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert sorted(parsed["XADMIN_APPS"]) == ["demo", "my_package"]
    assert "+my_package" in stdout
    assert "# 保留注释" in config_file.read_text(encoding="utf-8")
    assert "uv sync --all-groups --inexact" in stdout


def test_seed_step_reports_permission_gaps(package_dir, config_file, monkeypatch):
    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "missing_installed_apps", lambda apps: [])

    class _FakeCommand:
        summary: dict[str, int] = {}

    fake_command = _FakeCommand()
    monkeypatch.setattr(install_module, "load_command_class", lambda *args: fake_command)

    def fake_call(command, *args, **kwargs):
        if command is fake_command:
            kwargs["stdout"].write("任意中文文案：缺口若干")
            command.summary = {"permission_gaps": 2}
        return None

    monkeypatch.setattr(install_module, "call_command", fake_call)
    code, stdout, _stderr = _run("package", "install", str(package_dir), "--no-install", "--skip-migrate")

    assert code == 0
    assert "权限点仍有 2 条缺口" in stdout
    assert "sync_menu_permissions --update-seed" in stdout


def test_seed_step_gap_count_ignores_text_changes(package_dir, config_file, monkeypatch):
    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "missing_installed_apps", lambda apps: [])

    class _FakeCommand:
        summary: dict[str, int] = {}

    fake_command = _FakeCommand()
    monkeypatch.setattr(install_module, "load_command_class", lambda *args: fake_command)

    def fake_call(command, *args, **kwargs):
        if command is fake_command:
            kwargs["stdout"].write("文案已改：权限点缺口若干")
            command.summary = {"permission_gaps": 3}
        return None

    monkeypatch.setattr(install_module, "call_command", fake_call)
    code, stdout, _stderr = _run("package", "install", str(package_dir), "--no-install", "--skip-migrate")

    assert code == 0
    assert "权限点仍有 3 条缺口" in stdout


def test_doctor_without_plugin_option_degrades(package_dir, config_file, monkeypatch):
    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "missing_installed_apps", lambda apps: [])
    monkeypatch.setattr(install_module, "register_apps", lambda *args, **kwargs: [])

    def broken_doctor(name, *args, **kwargs):
        if name == "doctor":
            raise TypeError("Unknown option(s) for doctor command: --plugin")

    monkeypatch.setattr(install_module, "call_command", broken_doctor)
    code, stdout, _stderr = _run(
        "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds"
    )

    assert code == 0
    assert "未支持 --plugin" in stdout
    assert "python manage.py doctor（全量自检）" in stdout


def test_install_failure_raises_command_error(package_dir, config_file, patched, monkeypatch):
    monkeypatch.setattr(install_module, "_run_install", lambda cmd: (2, "boom"))
    code, _stdout, stderr = _run("package", "install", str(package_dir), "--skip-migrate", "--skip-seeds")

    assert code == 1
    assert "安装失败" in stderr


def test_distribution_root_with_nested_manifest(package_dir, patched):
    code, stdout, _stderr = _run("package", "install", str(package_dir.parent), "--dry-run", "--json")

    assert code == 0
    payload = json.loads(stdout)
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


# ---------------------------------------------------------------- 首次安装重跑 / pending-restart（PM-45）


def test_first_install_reruns_in_child_and_passes_through_json(package_dir, config_file, monkeypatch):
    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    cmd = ["python", "manage.py", "xadmin", "package", "install", str(package_dir), "--json"]
    monkeypatch.setattr(install_module, "self_command", lambda **kwargs: cmd)
    captured = {}

    def fake_rerun(command, env):
        captured["cmd"] = command
        captured["env"] = env
        return 0, '{"ok": true, "pending_restart": false, "steps": []}\n', "child stderr\n"

    monkeypatch.setattr(install_module, "run_rerun_command", fake_rerun)
    monkeypatch.setattr(install_module, "call_command", lambda *a, **k: pytest.fail("父进程不应执行真实步骤"))

    code, stdout, stderr = _run("package", "install", str(package_dir), "--no-install", "--json")

    assert code == 0
    assert captured["cmd"] == cmd
    assert captured["env"]["XADMIN_PACKAGE_INSTALL_RERUN"] == "1"
    # JSON 模式只透传子进程一份 JSON，父进程不再追加
    assert json.loads(stdout) == {"ok": True, "pending_restart": False, "steps": []}
    assert "child stderr" in stderr
    assert "子进程续跑" in stderr
    assert "流程完成" not in stdout


def test_first_install_child_failure_passes_through_exit_code(package_dir, config_file, monkeypatch):
    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "self_command", lambda **kwargs: ["python", "manage.py"])
    monkeypatch.setattr(
        install_module,
        "run_rerun_command",
        lambda cmd, env: (1, '{"ok": false, "steps": []}\n', "child error\n"),
    )

    code, stdout, stderr = _run("package", "install", str(package_dir), "--no-install", "--json")

    assert code == 1
    assert json.loads(stdout)["ok"] is False
    assert "child error" in stderr


def test_rerun_guard_falls_back_to_pending_restart_json(package_dir, config_file, monkeypatch):
    monkeypatch.setenv("XADMIN_PACKAGE_INSTALL_RERUN", "1")
    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "run_rerun_command", lambda *a, **k: pytest.fail("守卫态不应再派生子进程"))
    monkeypatch.setattr(install_module, "call_command", lambda *a, **k: pytest.fail("pending-restart 不应执行三步"))

    code, stdout, stderr = _run("package", "install", str(package_dir), "--no-install", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["pending_restart"] is True
    assert payload["pending_apps"] == ["my_package"]
    statuses = {step["step"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "install": "skipped",
        "enable": "done",
        "migrate": "pending-restart",
        "seeds": "pending-restart",
        "selfcheck": "pending-restart",
    }
    assert "重启宿主进程后重跑本命令" in stderr


def test_pending_restart_human_marks_skipped_steps(package_dir, config_file, monkeypatch):
    monkeypatch.setenv("XADMIN_PACKAGE_INSTALL_RERUN", "1")
    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "call_command", lambda *a, **k: pytest.fail("pending-restart 不应执行三步"))

    code, stdout, _stderr = _run(
        "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds"
    )

    assert code == 1
    assert "pending-restart" in stdout
    assert "尚未完成（pending-restart）" in stdout
    assert "--skip-migrate：跳过迁移" in stdout
    assert "--skip-seeds：跳过种子与权限点扫描" in stdout
    assert "[selfcheck]" in stdout


def test_rerun_unavailable_falls_back_to_pending_restart(package_dir, config_file, monkeypatch):
    monkeypatch.delenv("XADMIN_PACKAGE_INSTALL_RERUN", raising=False)
    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "self_command", lambda **kwargs: ["python", "manage.py"])

    def broken_runner(cmd, env):
        raise OSError("no subprocess")

    monkeypatch.setattr(install_module, "run_rerun_command", broken_runner)
    monkeypatch.setattr(
        install_module, "call_command", lambda *a, **k: pytest.fail("回退 pending-restart 不应执行三步")
    )

    code, stdout, stderr = _run("package", "install", str(package_dir), "--no-install", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["pending_restart"] is True
    assert payload["ok"] is False
    assert {step["status"] for step in payload["steps"] if step["step"] != "enable"} >= {
        "skipped",
        "pending-restart",
    }
    assert "无法启动子进程续跑" in stderr


@pytest.mark.django_db
def test_installed_app_runs_real_migrate_seed_and_doctor(tmp_path, monkeypatch):
    """app 已在当前进程 INSTALLED_APPS 时三步真实执行（不整体打桩 call_command）。"""

    import importlib

    from django.apps import AppConfig
    from django.apps import apps as django_apps
    from django.conf import settings

    package = "real_probe_plugin"
    app_dir = tmp_path / package
    app_dir.mkdir()
    (app_dir / "__init__.py").write_text("", encoding="utf-8")
    (app_dir / "models.py").write_text(
        "from django.db import models\n\n\n"
        "class Probe(models.Model):\n"
        "    class Meta:\n"
        '        app_label = "real_probe_plugin"\n',
        encoding="utf-8",
    )
    migrations = app_dir / "migrations"
    migrations.mkdir()
    (migrations / "__init__.py").write_text("", encoding="utf-8")
    (migrations / "0001_initial.py").write_text(
        "from django.db import migrations, models\n\n\n"
        "class Migration(migrations.Migration):\n"
        "    initial = True\n"
        "    dependencies = []\n"
        "    operations = [\n"
        "        migrations.CreateModel(\n"
        '            name="Probe",\n'
        "            fields=[\n"
        '                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),\n'
        "            ],\n"
        "        ),\n"
        "    ]\n",
        encoding="utf-8",
    )
    (app_dir / "xadmin.json").write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "id": package,
                "name": "Real Probe",
                "version": "0.1.0",
                "kind": "third-party",
                "host": ">=6.0,<7",
                "backend": {"apps": [package]},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    config = tmp_path / "config.yml"
    config.write_text(f"XADMIN_APPS: [{package}]\n", encoding="utf-8")
    monkeypatch.setattr(install_module, "find_config", lambda: config)
    monkeypatch.setattr(settings, "XADMIN_APPS", [package])

    app_config = AppConfig(package, importlib.import_module(package))
    monkeypatch.setitem(django_apps.app_configs, package, app_config)
    app_config.apps = django_apps
    app_config.import_models()
    django_apps.clear_cache()
    try:
        code, stdout, stderr = _run("package", "install", str(tmp_path), "--no-install", "--json")
    finally:
        django_apps.all_models.pop(package, None)
        django_apps.clear_cache()

    assert code == 0, stderr
    payload = json.loads(stdout)
    statuses = {step["step"]: step["status"] for step in payload["steps"]}
    assert statuses["install"] == "skipped"
    assert statuses["enable"] == "skipped"
    assert statuses["migrate"] == "done"
    assert statuses["seeds"] == "done"
    assert statuses["selfcheck"] == "done", payload["steps"]
    assert payload["pending_restart"] is False


# ---------------------------------------------------------------- 模块级别提示（PM-28）


def test_install_warns_optional_modules_disabled_by_preset(package_dir, config_file, monkeypatch):
    import common.core.modules as modules_api

    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "missing_installed_apps", lambda apps: [])
    monkeypatch.setattr(install_module, "call_command", lambda *a, **k: None)
    monkeypatch.setattr(modules_api, "deployment_config", lambda: ("standard", (), ()))

    code, stdout, stderr = _run(
        "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds", "--json"
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    notice = payload["modules_notice"]
    assert notice["preset"] == "standard"
    assert notice["disabled"] == [{"id": "my_package", "level": "optional"}]
    assert notice["all_disabled"] is True
    assert payload["disabled_modules"] == ["my_package"]
    assert "xadmin module enable my_package" in notice["enable_command"]
    assert "模块提示" in stderr
    assert "standard / core 预设下默认关闭" in stderr or "预设 standard 下默认关闭" in stderr


def test_install_module_notice_none_under_full_preset(package_dir, config_file, monkeypatch):
    import common.core.modules as modules_api

    monkeypatch.setattr(install_module, "find_config", lambda: config_file)
    monkeypatch.setattr(install_module, "missing_installed_apps", lambda apps: [])
    monkeypatch.setattr(install_module, "call_command", lambda *a, **k: None)
    monkeypatch.setattr(modules_api, "deployment_config", lambda: ("full", (), ()))

    code, stdout, _stderr = _run(
        "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds", "--json"
    )

    assert code == 0
    payload = json.loads(stdout)
    assert payload["modules_notice"] is None
    assert payload["disabled_modules"] == []


def test_self_command_rebuilds_manage_py_command_from_options(tmp_path, monkeypatch):
    import sys

    from django.conf import settings

    from devtools.services.xadmin_cli import package_install_rerun as rerun_module

    (tmp_path / "manage.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))
    cmd = rerun_module.self_command(
        options={
            "target": "plugins/my-plugin",
            "json_output": True,
            "no_install": True,
            "no_enable": True,
            "skip_migrate": True,
            "skip_seeds": True,
        }
    )
    assert cmd == [
        sys.executable,
        str(tmp_path / "manage.py"),
        "xadmin",
        "package",
        "install",
        "plugins/my-plugin",
        "--json",
        "--no-install",
        "--no-enable",
        "--skip-migrate",
        "--skip-seeds",
    ]
    assert rerun_module.child_env({"PATH": "/bin"})["XADMIN_PACKAGE_INSTALL_RERUN"] == "1"


def test_install_json_failure_emits_json_payload(package_dir, patched):
    (package_dir / "xadmin.json").write_text("{not json", encoding="utf-8")
    code, stdout, stderr = _run("package", "install", str(package_dir), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["error"]
    assert payload["problems"][0]["code"] == "XADM-PKG-101"
    assert "XADM-PKG-101" in stderr
    assert payload["steps"] == []


def test_install_json_install_failure_emits_json_payload(package_dir, patched, monkeypatch):
    monkeypatch.setattr(install_module, "_run_install", lambda cmd: (2, "boom"))
    code, stdout, stderr = _run("package", "install", str(package_dir), "--json", "--skip-migrate", "--skip-seeds")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert "安装失败" in payload["error"]
    assert payload["problems"][0]["message"] == payload["error"]
    assert "安装失败" in stderr


def test_install_restart_hint_is_deployment_agnostic_and_env_overridable(
    package_dir, config_file, patched, monkeypatch
):
    code, stdout, _stderr = _run(
        "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds"
    )
    assert code == 0
    assert "重启 web / celery worker / celery beat 进程" in stdout
    assert "XADMIN_PLUGIN_RESTART_HINT" in stdout

    monkeypatch.setenv("XADMIN_PLUGIN_RESTART_HINT", "systemctl restart xadmin-web")
    code, stdout, _stderr = _run(
        "package", "install", str(package_dir), "--no-install", "--skip-migrate", "--skip-seeds"
    )
    assert code == 0
    assert "systemctl restart xadmin-web" in stdout


def test_find_config_alias_reuses_package_config_implementation():
    from devtools.services.xadmin_cli.package_config import find_default_config

    assert install_module.find_config is find_default_config
