# -*- coding: utf-8 -*-
"""``xadmin package create --template fullstack-runtime`` 单测：独立前端 + 运行时后端插件。"""

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

from common.core.package import load_package_manifest, validate_package_manifest
from common.plugin_sdk import PLUGIN_SDK_VERSION
from devtools.services.plugins.request import PLUGIN_VERSION
from devtools.services.xadmin_cli import package_create
from tests.unit.devtools._plugin_runtime_helpers import clean_runtime_globals  # noqa: F401 清理插件进程级单例


def _run(*args: str):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _create_args(package_root: Path, *extra: str) -> tuple[str, ...]:
    return (
        "package",
        "create",
        "my-plugin",
        "--template",
        "fullstack-runtime",
        *extra,
        "--path",
        str(package_root),
    )


def _create(package_root: Path, *extra: str):
    return _run(*_create_args(package_root, *extra))


def _assert_valid_manifest(package_root: Path):
    loaded = load_package_manifest(package_root)
    problems = validate_package_manifest(
        loaded,
        host_version=str(settings.VERSION),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    assert problems == []
    return loaded


def _assert_ruff_clean(target: Path) -> None:
    candidates = [
        shutil.which("ruff"),
        str(Path(settings.PROJECT_DIR) / ".venv" / "bin" / "ruff"),
    ]
    ruff = next((item for item in candidates if item and Path(item).exists()), None)
    if ruff is None:
        return
    config = str(Path(settings.PROJECT_DIR) / "ruff.toml")
    for args in (["check", "--no-cache"], ["format", "--check"]):
        result = subprocess.run([ruff, *args, "--config", config, str(target)], capture_output=True, text=True)
        assert result.returncode == 0, f"ruff {' '.join(args)} 未通过：\n{result.stdout}\n{result.stderr}"


def test_fullstack_runtime_does_not_resolve_host_frontend_root(tmp_path, monkeypatch):
    package_root = tmp_path / "plugins" / "my-plugin"

    def forbidden(_flag: str = "") -> Path | None:
        raise AssertionError("fullstack-runtime 不应解析宿主前端仓根")

    monkeypatch.setattr(package_create, "resolve_frontend_root", forbidden)

    code, stdout, stderr = _create(package_root, "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["manifest"]["frontend"]["mode"] == "runtime"
    assert payload["manifest"]["frontend"]["extensions"] == "my-plugin"


def test_fullstack_runtime_generates_backend_and_standalone_frontend(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, _stdout, stderr = _create(package_root, "--json")

    assert code == 0, stderr
    package = package_root / "my_plugin"
    frontend = package_root / "frontend"
    for name in (
        "pyproject.toml",
        "README.md",
        "my_plugin/__init__.py",
        "my_plugin/xadmin.json",
        "my_plugin/apps.py",
        "my_plugin/config.py",
        "my_plugin/models.py",
        "my_plugin/serializers.py",
        "my_plugin/views.py",
        "my_plugin/urls.py",
        "my_plugin/migrations/__init__.py",
        "my_plugin/seeds/manifest.json",
        "my_plugin/seeds/menu.json",
        "my_plugin/seeds/menumeta.json",
        "my_plugin/plugin.py",
        "my_plugin/tests/test_plugin_smoke.py",
        "frontend/xadmin.extension.json",
        "frontend/entry.ts",
        "frontend/style.css",
        "frontend/locales/zh-CN.json",
        "frontend/locales/en.json",
        "frontend/README.md",
    ):
        assert (package_root / name).is_file(), name
    # 不往宿主前端仓落位页面（本用例未创建宿主前端仓）
    assert not (tmp_path / "client").exists()
    assert package.is_dir()
    assert frontend.is_dir()


def test_fullstack_runtime_manifest_and_frontend_sources_are_consistent(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, _stdout, stderr = _create(package_root, "--json")
    assert code == 0, stderr

    manifest = _load_json(package_root / "my_plugin" / "xadmin.json")
    assert manifest["frontend"] == {
        "package": "",
        "mode": "runtime",
        "i18n": "myPlugin",
        "contributions": "",
        "extensions": "my-plugin",
    }
    assert manifest["permissions"] == ["extension.register"]
    assert manifest["sandbox"] == {"mode": "subprocess", "timeoutMs": 5000, "maxConcurrency": 4}
    assert manifest["runtime"]["capabilities"] == ["menus", "extensions", "frontend"]
    assert manifest["backend"]["apps"] == []
    assert manifest["sdk"]["frontend"] == "^1"

    loaded = _assert_valid_manifest(package_root)
    assert loaded.frontend.mode == "runtime"
    assert "extension.register" in loaded.permissions
    assert loaded.runtime.capabilities == ("menus", "extensions", "frontend")

    frontend = package_root / "frontend"
    extension = _load_json(frontend / "xadmin.extension.json")
    assert extension["schemaVersion"] == 1
    assert extension["id"] == "my-plugin"
    assert extension["name"] == "My Plugin"
    assert extension["version"] == PLUGIN_VERSION
    assert extension["entry"] == "entry.ts"
    assert extension["styles"] == ["style.css"]
    assert extension["locales"] == {"zh-CN": "locales/zh-CN.json", "en": "locales/en.json"}
    assert (frontend / extension["entry"]).is_file()
    for rel in extension["styles"]:
        assert (frontend / rel).is_file()
    for rel in extension["locales"].values():
        assert (frontend / rel).is_file()
    zh = _load_json(frontend / "locales" / "zh-CN.json")
    en = _load_json(frontend / "locales" / "en.json")
    assert zh["myPlugin"]["title"] == en["myPlugin"]["title"] == "My Plugin"
    assert (
        set(zh["myPlugin"]["permissions"])
        == set(en["myPlugin"]["permissions"])
        == {
            "list",
            "create",
            "retrieve",
            "update",
            "destroy",
        }
    )
    assert zh["myPlugin"]["permissions"]["list"] == "列表"
    assert en["myPlugin"]["permissions"]["list"] == "List"

    entry_ts = (frontend / "entry.ts").read_text(encoding="utf-8")
    assert 'from "@xadmin-io/sdk"' in entry_ts
    assert "export default defineExtension" in entry_ts
    assert 'id: "my-plugin"' in entry_ts
    assert '"extensions/my-plugin/index": Page' in entry_ts
    assert ".vue" not in entry_ts

    plugin_py = (package_root / "my_plugin" / "plugin.py").read_text(encoding="utf-8")
    assert "import xadmin_host" in plugin_py
    assert "def on_enable(" in plugin_py
    assert "xadmin_host.register_menu(menu_node())" in plugin_py
    assert "ctx.register_menu(" not in plugin_py
    assert 'MENU_PATH = "/my-plugin/index"' in plugin_py
    assert 'MENU_COMPONENT = "extensions/my-plugin/index"' in plugin_py
    assert '"component": MENU_COMPONENT' in plugin_py

    page_dir = package_root / "frontend"
    assert page_dir.is_dir()
    _assert_ruff_clean(package_root)


def test_fullstack_runtime_deep_validate_and_dev_once(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, _stdout, stderr = _create(package_root, "--json")
    assert code == 0, stderr

    validate_code, validate_stdout, validate_stderr = _run("package", "validate", str(package_root), "--deep", "--json")
    assert validate_code == 0, validate_stderr
    validate_payload = json.loads(validate_stdout)
    assert validate_payload["ok"] is True, validate_payload
    assert validate_payload["problems"] == []

    dev_code, dev_stdout, dev_stderr = _run("dev", str(package_root), "--once", "--json")
    assert dev_code == 0, dev_stderr
    dev_payload = json.loads(dev_stdout)
    assert dev_payload["ok"] is True
    assert dev_payload["package_id"] == "my_plugin"
    assert dev_payload["state"] == "enabled"
    assert dev_payload["enabled"] is True
    assert dev_payload["problems"] == []
    assert dev_payload["extensions"][0]["point_id"] == "core.menu.provider"
    assert dev_payload["extensions"][0]["contribution_id"].startswith("my_plugin.menu")


def test_fullstack_runtime_with_demo_model_installs_django_app(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, _stdout, stderr = _create(package_root, "--with-demo-model", "--json")
    assert code == 0, stderr

    manifest = _load_json(package_root / "my_plugin" / "xadmin.json")
    assert manifest["backend"]["apps"] == ["my_plugin"]
    assert (package_root / "my_plugin" / "migrations" / "0001_initial.py").is_file()
    menus = _load_json(package_root / "my_plugin" / "seeds" / "menu.json")
    assert [item["fields"]["name"] for item in menus] == [
        "MyPlugin",
        "list:MyPlugin",
        "create:MyPlugin",
        "retrieve:MyPlugin",
        "update:MyPlugin",
        "destroy:MyPlugin",
    ]
    _assert_valid_manifest(package_root)

    validate_code, validate_stdout, validate_stderr = _run("package", "validate", str(package_root), "--deep", "--json")
    assert validate_code == 0, validate_stderr
    assert json.loads(validate_stdout)["problems"] == []


def test_fullstack_runtime_trusted_inprocess_option_generates_inprocess_contract(tmp_path, monkeypatch):
    package_root = tmp_path / "plugins" / "my-plugin"
    monkeypatch.setenv("XADMIN_PACKAGE_TRUSTED_INPROCESS", "1")
    code, _stdout, stderr = _create(package_root, "--json")

    assert code == 0, stderr
    manifest = _load_json(package_root / "my_plugin" / "xadmin.json")
    assert manifest["sandbox"] == {"mode": "inprocess", "timeoutMs": 5000, "maxConcurrency": 4}
    plugin_py = (package_root / "my_plugin" / "plugin.py").read_text(encoding="utf-8")
    assert "def register(ctx: Any)" in plugin_py
    assert "ctx.register_menu(menu_node())" in plugin_py
    assert "import xadmin_host" not in plugin_py
    _assert_valid_manifest(package_root)


def test_fullstack_runtime_rejects_no_frontend(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, stdout, stderr = _create(package_root, "--no-frontend", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "自带独立前端源码" in payload["problems"][0]["message"]
    assert "XADM-PKG-001" in stderr
    assert not package_root.exists()

    with pytest.raises(CommandError, match="自带独立前端源码"):
        call_command("xadmin", *_create_args(package_root, "--no-frontend"), stdout=io.StringIO(), stderr=io.StringIO())


def test_fullstack_runtime_human_output_shows_standalone_next_steps(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, stdout, stderr = _create(package_root, "--dry-run")

    assert code == 0, stderr
    assert "独立前端源码：" in stdout
    assert "xadmin-ext frontend --out dist-ext" in stdout
    assert "xadmin package build" in stdout
    assert "xadmin runtime install" in stdout
    assert "xadmin package grant my_plugin extension.register" in stdout
    assert not package_root.exists()


def test_fullstack_runtime_readme_uses_standalone_cli_and_trust_table(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, _stdout, stderr = _create(package_root, "--json")
    assert code == 0, stderr
    readme = (package_root / "README.md").read_text(encoding="utf-8")

    assert "| 模板 | 信任模型 | 启用命令 | 是否需要重启 |" in readme
    assert "xadmin package validate <插件目录> --deep --json" in readme
    assert "python manage.py xadmin package validate ." not in readme
    assert "xadmin dev <插件目录> --once --json" in readme
    assert "dist-ext/my-plugin/0.1.0" in readme
    assert "xadmin package remove <package_id> --confirm <package_id>" in readme
