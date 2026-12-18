# -*- coding: utf-8 -*-
"""``xadmin package create`` 单测：v2 ``xadmin.json`` 脚手架、自检、JSON 协议与静态门禁。

样本落在 tmp_path，不触碰仓库工作区。
"""

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

from common.core.package import load_package_manifest, validate_package_manifest
from common.plugin_sdk import PLUGIN_SDK_VERSION
from devtools.services.plugins.request import DEFAULT_HOST
from devtools.services.plugins.scaffold import parse_names


@pytest.fixture
def workspace(tmp_path):
    """隔离的后端输出根 + 前端仓根。"""

    package_root = tmp_path / "server" / "plugins" / "my-plugin"
    client = tmp_path / "client"
    client.mkdir()
    return package_root, client


def _run(*args: str):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _create_args(workspace, *extra: str) -> tuple[str, ...]:
    package_root, client = workspace
    return (
        "package",
        "create",
        "my-plugin",
        *extra,
        "--path",
        str(package_root),
        "--frontend-root",
        str(client),
    )


def _create(workspace, *extra: str) -> str:
    out, err = io.StringIO(), io.StringIO()
    call_command("xadmin", *_create_args(workspace, *extra), stdout=out, stderr=err)
    return out.getvalue()


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _ruff() -> str:
    candidates = [
        shutil.which("ruff"),
        str(Path(settings.PROJECT_DIR) / ".venv" / "bin" / "ruff"),
        str(Path(settings.PROJECT_DIR) / ".venv" / "Scripts" / "ruff.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    pytest.fail("未找到 ruff：生成物必须过 ruff check / ruff format 门禁")


def _assert_ruff_clean(target: Path) -> None:
    config = str(Path(settings.PROJECT_DIR) / "ruff.toml")
    for args in (["check", "--no-cache"], ["format", "--check"]):
        result = subprocess.run([_ruff(), *args, "--config", config, str(target)], capture_output=True, text=True)
        assert result.returncode == 0, f"ruff {' '.join(args)} 未通过：\n{result.stdout}\n{result.stderr}"


def _assert_python_compiles(target: Path) -> None:
    result = subprocess.run([sys.executable, "-m", "compileall", "-q", str(target)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_names_shared_with_scaffold():
    names = parse_names("my-plugin")
    assert names.package == "my_plugin"
    assert names.component == "MyPlugin"
    assert names.frontend_dir == "my-plugin"
    assert names.locale_name == "myPlugin"


def test_dry_run_prints_plan_without_writing(workspace):
    package_root, client = workspace
    code, stdout, _stderr = _run(*_create_args(workspace, "--dry-run"))

    assert code == 0
    assert "预览模式" in stdout
    assert "xadmin package install" in stdout
    assert "load_init_json" in stdout
    assert "pnpm dev" in stdout
    assert str(package_root / "pyproject.toml") in stdout
    assert str(package_root / "my_plugin" / "xadmin.json") in stdout
    assert not package_root.exists()
    assert not (client / "src").exists()


def test_default_layout_uses_v2_manifest(workspace):
    package_root, client = workspace
    output = _create(workspace)
    package = package_root / "my_plugin"

    for name in ("pyproject.toml", "README.md"):
        assert (package_root / name).is_file(), name
    for name in (
        "__init__.py",
        "xadmin.json",
        "apps.py",
        "config.py",
        "modules.py",
        "models.py",
        "serializers.py",
        "views.py",
        "urls.py",
    ):
        assert (package / name).is_file(), name
    assert (package / "migrations" / "__init__.py").is_file()
    for name in ("manifest.json", "menu.json", "menumeta.json"):
        assert (package / "seeds" / name).is_file(), name
    assert (package / "tests" / "test_plugin_smoke.py").is_file()
    # v2 产物不再生成 v1 plugin.json
    assert not list(package_root.rglob("plugin.json"))
    # 无示例模型：不生成 0001_initial，models.py 是空骨架说明
    assert not (package / "migrations" / "0001_initial.py").exists()
    assert "PluginNote" not in (package / "models.py").read_text(encoding="utf-8")
    assert "xadmin package create" in (package_root / "README.md").read_text(encoding="utf-8")
    assert "plugin.json" not in (package_root / "README.md").read_text(encoding="utf-8")
    assert "xadmin package install" in output
    assert "已写入" in output

    manifest = _load_json(package / "xadmin.json")
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "my_plugin"
    assert manifest["name"] == "My Plugin"
    assert manifest["version"] == "0.1.0"
    assert manifest["kind"] == "third-party"
    assert manifest["host"] == DEFAULT_HOST
    assert manifest["sdk"] == {"backend": ">=1,<2", "frontend": "^1"}
    assert manifest["requires"] == []
    assert manifest["contracts"] == {"provides": [], "requires": []}
    module = manifest["modules"][0]
    assert module["id"] == "my_plugin"
    assert module["name"] == "My Plugin"
    assert module["level"] == "optional"
    assert module["owner"] == "my_plugin"
    assert module["menus"] == ["MyPlugin"]
    assert module["routes"] == ["^/api/my_plugin/"]
    assert manifest["backend"] == {
        "apps": ["my_plugin"],
        "settingsSchema": "",
        "appConfigs": [],
        "assembly": "manual",
        "order": 0,
    }
    assert manifest["frontend"] == {
        "package": "",
        "mode": "bundled",
        "i18n": "myPlugin",
        "contributions": "",
        "extensions": "my-plugin",
    }
    assert manifest["seeds"] == ["seeds"]
    assert manifest["data"] == {"retention": "keep-on-disable", "purge": "explicit"}
    # 只生成页面菜单（没有接口就没有可登记的权限点）
    assert [item["fields"]["name"] for item in _load_json(package / "seeds" / "menu.json")] == ["MyPlugin"]

    loaded = load_package_manifest(package_root)
    assert loaded.id == "my_plugin"
    assert loaded.backend.apps == ("my_plugin",)
    problems = validate_package_manifest(
        loaded,
        host_version=str(settings.VERSION),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    assert problems == []


def test_with_demo_model_generates_crud_and_permission_points(workspace):
    package_root, client = workspace
    _create(workspace, "--with-demo-model")
    package = package_root / "my_plugin"

    assert "class PluginNote(DbAuditModel):" in (package / "models.py").read_text(encoding="utf-8")
    assert (package / "migrations" / "0001_initial.py").is_file()
    assert "PluginNoteViewSet" in (package / "views.py").read_text(encoding="utf-8")
    assert "/api/my_plugin/note" in (client / "src" / "extensions" / "my-plugin" / "utils" / "api.ts").read_text(
        encoding="utf-8"
    )

    menus = _load_json(package / "seeds" / "menu.json")
    assert [item["fields"]["name"] for item in menus] == [
        "MyPlugin",
        "list:MyPlugin",
        "create:MyPlugin",
        "retrieve:MyPlugin",
        "update:MyPlugin",
        "destroy:MyPlugin",
    ]
    assert [item["fields"]["path"] for item in menus[1:]] == [
        "api/my_plugin/note$",
        "api/my_plugin/note$",
        "api/my_plugin/note/(?P<pk>[^/.]+)$",
        "api/my_plugin/note/(?P<pk>[^/.]+)$",
        "api/my_plugin/note/(?P<pk>[^/.]+)$",
    ]
    assert len(_load_json(package / "seeds" / "menumeta.json")) == len(menus)
    assert menus[0]["fields"]["component"] == "extensions/my-plugin/index"


def test_no_frontend_skips_page_and_locales(workspace):
    package_root, client = workspace
    _create(workspace, "--no-frontend")

    assert not (client / "src" / "extensions" / "my-plugin").exists()
    manifest = _load_json(package_root / "my_plugin" / "xadmin.json")
    assert manifest["frontend"]["extensions"] == ""
    assert "--no-frontend" in (package_root / "README.md").read_text(encoding="utf-8")


def test_frontend_page_and_locales_symmetric(workspace):
    package_root, client = workspace
    _create(workspace, "--with-demo-model")
    page_dir = client / "src" / "extensions" / "my-plugin"

    index_vue = (page_dir / "index.vue").read_text(encoding="utf-8")
    assert 'name: "MyPlugin"' in index_vue
    assert "useMyPlugin" in index_vue
    assert 'locale-name="myPlugin"' in index_vue
    assert 'from "@/sdk/plugin"' in index_vue

    zh_path = page_dir / "locales" / "zh-CN.yaml"
    en_path = page_dir / "locales" / "en.yaml"
    assert zh_path.is_file() and en_path.is_file()
    zh_text = zh_path.read_text(encoding="utf-8")
    assert "myPlugin:" in zh_text
    zh_data = yaml.safe_load(zh_text)
    en_data = yaml.safe_load(en_path.read_text(encoding="utf-8"))
    assert zh_data == en_data
    assert set(zh_data) == {"myPlugin"}
    assert zh_data["myPlugin"]["title"] == "My Plugin"


def test_missing_frontend_root_degrades_to_backend_only(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    out, err = io.StringIO(), io.StringIO()
    call_command(
        "xadmin",
        "package",
        "create",
        "my-plugin",
        "--path",
        str(package_root),
        "--frontend-root",
        str(tmp_path / "absent-client"),
        stdout=out,
        stderr=err,
    )
    assert "未找到前端仓库根" in out.getvalue()
    assert (package_root / "pyproject.toml").is_file()
    manifest = _load_json(package_root / "my_plugin" / "xadmin.json")
    assert manifest["frontend"]["extensions"] == ""
    assert not (package_root / "my_plugin" / "plugin.json").exists()


def test_missing_frontend_root_json_keeps_stdout_pure(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, stdout, stderr = _run(
        "package",
        "create",
        "my-plugin",
        "--path",
        str(package_root),
        "--frontend-root",
        str(tmp_path / "absent-client"),
        "--json",
    )
    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["manifest"]["frontend"]["extensions"] == ""
    assert "未找到前端仓库根" in stderr


def test_existing_target_rejected_until_force(workspace):
    package_root, client = workspace
    _create(workspace)
    readme = package_root / "README.md"
    readme.write_text("改坏的内容\n", encoding="utf-8")

    with pytest.raises(CommandError, match="已存在"):
        _create(workspace)
    assert readme.read_text(encoding="utf-8") == "改坏的内容\n"

    _create(workspace, "--force")
    assert "# My Plugin" in readme.read_text(encoding="utf-8")


def test_existing_target_json_returns_problem_and_exit_one(workspace):
    _create(workspace)
    code, stdout, stderr = _run(*_create_args(workspace, "--json"))

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert "XADM-PKG-301" in stderr


def test_json_output_shape_and_values(workspace):
    package_root, _client = workspace
    code, stdout, stderr = _run(*_create_args(workspace, "--with-demo-model", "--json"))

    assert code == 0
    assert stderr == ""
    payload = json.loads(stdout)
    assert set(payload) == {"ok", "package_id", "files", "manifest", "problems"}
    assert payload["ok"] is True
    assert payload["package_id"] == "my_plugin"
    assert payload["problems"] == []
    assert payload["manifest"]["schemaVersion"] == 2
    assert payload["manifest"]["id"] == "my_plugin"
    files = payload["files"]
    assert files
    assert all(Path(item).is_absolute() for item in files)
    assert all(Path(item).is_file() for item in files)
    manifest_file = str(package_root / "my_plugin" / "xadmin.json")
    assert manifest_file in files
    assert json.loads((package_root / "my_plugin" / "xadmin.json").read_text(encoding="utf-8")) == payload["manifest"]


def test_json_dry_run_lists_planned_files_without_writing(workspace):
    package_root, client = workspace
    code, stdout, _stderr = _run(*_create_args(workspace, "--dry-run", "--json"))

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["files"]
    assert all(Path(item).is_absolute() for item in payload["files"])
    assert not package_root.exists()
    assert not (client / "src").exists()


def test_invalid_host_fails_self_check_code_103(workspace):
    code, stdout, stderr = _run(*_create_args(workspace, "--host", "bad", "--dry-run", "--json"))

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"]
    assert any(problem["code"] == "XADM-PKG-103" for problem in payload["problems"])
    assert "XADM-PKG-103" in stderr


def test_incompatible_host_fails_self_check_code_206(workspace):
    package_root, _client = workspace
    code, stdout, stderr = _run(*_create_args(workspace, "--host", ">=9,<10", "--json"))

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert any(problem["code"] == "XADM-PKG-206" for problem in payload["problems"])
    assert "XADM-PKG-206" in stderr
    # 写盘后自检失败：已写文件保留并在输出中列出
    assert payload["files"]
    assert (package_root / "my_plugin" / "xadmin.json").is_file()


def test_generated_files_pass_static_gates(workspace):
    package_root, _client = workspace
    _create(workspace, "--with-demo-model")

    _assert_python_compiles(package_root)
    _assert_ruff_clean(package_root)
    for path in package_root.rglob("*.json"):
        assert isinstance(_load_json(path), (dict, list)), path


def test_generated_plugin_uses_stable_sdk_surface(workspace):
    package_root, _client = workspace
    _create(workspace, "--with-demo-model")
    package = package_root / "my_plugin"

    for name in ("models.py", "serializers.py", "views.py", "modules.py"):
        content = (package / name).read_text(encoding="utf-8")
        assert "from common.plugin_sdk import" in content, name
        assert "from common.core" not in content, name


# ---------------------------------------------------------------- 模板（fullstack / backend / adapter / widget）

DEFAULT_SANDBOX = {"mode": "subprocess", "timeoutMs": 5000, "maxConcurrency": 4}
INPROCESS_SANDBOX = {"mode": "inprocess", "timeoutMs": 5000, "maxConcurrency": 4}
RUNTIME_PERMISSIONS = ["service.register", "extension.register", "event.subscribe"]
ADAPTER_PERMISSIONS = ["capability.register", "extension.register"]


def _assert_valid_manifest(package_root: Path):
    loaded = load_package_manifest(package_root)
    problems = validate_package_manifest(
        loaded,
        host_version=str(settings.VERSION),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    assert problems == []
    return loaded


def test_default_template_keeps_legacy_manifest_without_runtime_fields(workspace):
    package_root, _client = workspace
    _create(workspace)
    package = package_root / "my_plugin"
    manifest = _load_json(package / "xadmin.json")
    assert "permissions" not in manifest
    assert "sandbox" not in manifest
    assert not (package / "plugin.py").exists()


def test_template_backend_generates_runtime_entry_and_manifest_security(workspace):
    package_root, client = workspace
    _create(workspace, "--template", "backend")
    package = package_root / "my_plugin"

    assert (package / "plugin.py").is_file()
    source = (package / "plugin.py").read_text(encoding="utf-8")
    for name in (
        "import xadmin_host",
        "def on_load(",
        "def on_enable(",
        "def on_disable(",
        "def on_unload(",
        "core.search.provider",
        "xadmin_host.register_extension(",
    ):
        assert name in source, name
    assert "def register(ctx: Any)" not in source
    manifest = _load_json(package / "xadmin.json")
    assert manifest["permissions"] == RUNTIME_PERMISSIONS
    assert manifest["sandbox"] == DEFAULT_SANDBOX
    assert manifest["frontend"]["extensions"] == ""
    assert manifest["sdk"]["frontend"] == ""
    assert not (client / "src" / "extensions" / "my-plugin").exists()
    assert not (package / "migrations" / "0001_initial.py").exists()
    _assert_valid_manifest(package_root)
    _assert_python_compiles(package_root)
    _assert_ruff_clean(package_root)


def test_template_backend_trusted_inprocess_generates_ctx_contract(workspace, monkeypatch):
    package_root, _client = workspace
    monkeypatch.setenv("XADMIN_PACKAGE_TRUSTED_INPROCESS", "true")
    _create(workspace, "--template", "backend")
    package = package_root / "my_plugin"

    source = (package / "plugin.py").read_text(encoding="utf-8")
    assert "def register(ctx: Any)" in source
    assert "provide_service" in source
    assert "import xadmin_host" not in source
    manifest = _load_json(package / "xadmin.json")
    assert manifest["sandbox"] == INPROCESS_SANDBOX
    _assert_valid_manifest(package_root)
    _assert_ruff_clean(package_root)


def test_template_backend_missing_frontend_root_does_not_warn(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, stdout, stderr = _run(
        "package",
        "create",
        "my-plugin",
        "--template",
        "backend",
        "--path",
        str(package_root),
        "--frontend-root",
        str(tmp_path / "absent-client"),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert "未找到前端仓库根" not in stderr
    assert (package_root / "my_plugin" / "plugin.py").is_file()
    _assert_valid_manifest(package_root)


def test_template_fullstack_generates_frontend_runtime_and_demo_model(workspace):
    package_root, client = workspace
    _create(workspace, "--template", "fullstack", "--with-demo-model")
    package = package_root / "my_plugin"
    page_dir = client / "src" / "extensions" / "my-plugin"

    assert (page_dir / "index.vue").is_file()
    assert (page_dir / "locales" / "zh-CN.yaml").is_file()
    assert (page_dir / "locales" / "en.yaml").is_file()
    assert (package / "plugin.py").is_file()
    assert (package / "migrations" / "0001_initial.py").is_file()
    manifest = _load_json(package / "xadmin.json")
    assert manifest["permissions"] == RUNTIME_PERMISSIONS
    assert manifest["sandbox"] == DEFAULT_SANDBOX
    assert "import xadmin_host" in (package / "plugin.py").read_text(encoding="utf-8")
    assert manifest["frontend"]["extensions"] == "my-plugin"
    assert manifest["sdk"]["frontend"] == "^1"
    menus = _load_json(package / "seeds" / "menu.json")
    assert [item["fields"]["name"] for item in menus][0] == "MyPlugin"
    assert "list:MyPlugin" in [item["fields"]["name"] for item in menus]
    _assert_valid_manifest(package_root)
    _assert_python_compiles(package_root)
    _assert_ruff_clean(package_root)


def test_template_fullstack_missing_frontend_degrades_with_warning(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    code, stdout, stderr = _run(
        "package",
        "create",
        "my-plugin",
        "--template",
        "fullstack",
        "--path",
        str(package_root),
        "--frontend-root",
        str(tmp_path / "absent-client"),
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["manifest"]["frontend"]["extensions"] == ""
    assert payload["manifest"]["sandbox"] == DEFAULT_SANDBOX
    assert "未找到前端仓库根" in stderr
    assert (package_root / "my_plugin" / "plugin.py").is_file()


def test_template_adapter_generates_adapter_without_router_or_model(workspace):
    package_root, client = workspace
    _create(workspace, "--template", "adapter")
    package = package_root / "my_plugin"

    assert (package / "adapter.py").is_file()
    assert (package / "apps.py").is_file()
    assert not (package / "plugin.py").exists()
    assert not (package / "models.py").exists()
    assert not (package / "views.py").exists()
    assert not (package / "urls.py").exists()
    assert not (client / "src" / "extensions" / "my-plugin").exists()
    adapter = (package / "adapter.py").read_text(encoding="utf-8")
    assert "register_capability" in adapter
    assert "def register_adapter() -> Any" in adapter
    assert "register_adapter()" in (package / "apps.py").read_text(encoding="utf-8")
    manifest = _load_json(package / "xadmin.json")
    assert manifest["permissions"] == ADAPTER_PERMISSIONS
    assert manifest["sandbox"] == DEFAULT_SANDBOX
    assert manifest["frontend"]["extensions"] == ""
    assert manifest["modules"] == []
    assert manifest["seeds"] == []
    _assert_valid_manifest(package_root)
    _assert_python_compiles(package_root)
    _assert_ruff_clean(package_root)


def test_template_widget_generates_frontend_extension_and_manifest_package(workspace):
    package_root, client = workspace
    _create(workspace, "--template", "widget")
    package = package_root / "my_plugin"
    page_dir = client / "src" / "extensions" / "my-plugin"

    for name in ("index.ts", "Widget.vue", "style.css", "README.md"):
        assert (page_dir / name).is_file(), name
    index_ts = (page_dir / "index.ts").read_text(encoding="utf-8")
    assert "defineExtension" in index_ts and 'id: "my-plugin"' in index_ts
    assert "registerExtension" in index_ts and "shellSlots" in index_ts
    component = (page_dir / "Widget.vue").read_text(encoding="utf-8")
    assert 'name: "MyPluginWidget"' in component
    assert 'transformI18n("myPlugin.title")' in component
    zh_data = yaml.safe_load((page_dir / "locales" / "zh-CN.yaml").read_text(encoding="utf-8"))
    en_data = yaml.safe_load((page_dir / "locales" / "en.yaml").read_text(encoding="utf-8"))
    assert zh_data == en_data == {"myPlugin": {"title": "My Plugin"}}
    assert (package / "__init__.py").is_file()
    assert not (package / "apps.py").exists()
    manifest = _load_json(package / "xadmin.json")
    assert manifest["permissions"] == ["extension.register"]
    assert manifest["sandbox"] == DEFAULT_SANDBOX
    assert manifest["frontend"]["extensions"] == "my-plugin"
    assert manifest["backend"]["apps"] == []
    assert manifest["modules"] == []
    assert manifest["seeds"] == []
    _assert_valid_manifest(package_root)
    _assert_python_compiles(package_root)
    _assert_ruff_clean(package_root)


def test_template_widget_requires_frontend_root_json_and_human(tmp_path):
    package_root = tmp_path / "plugins" / "my-widget"
    args = (
        "package",
        "create",
        "my-widget",
        "--template",
        "widget",
        "--path",
        str(package_root),
        "--frontend-root",
        str(tmp_path / "absent-client"),
    )
    code, stdout, stderr = _run(*args, "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "widget 模板需要前端仓库根" in payload["problems"][0]["message"]
    assert "XADM-PKG-001" in stderr
    assert not package_root.exists()

    with pytest.raises(CommandError, match="widget 模板需要前端仓库根"):
        call_command("xadmin", *args, stdout=io.StringIO(), stderr=io.StringIO())


def test_template_widget_rejects_no_frontend_with_existing_root(workspace):
    package_root, _client = workspace
    code, stdout, stderr = _run(
        "package",
        "create",
        "my-plugin",
        "--template",
        "widget",
        "--no-frontend",
        "--path",
        str(package_root),
        "--json",
    )
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "XADM-PKG-001" in stderr
    assert not package_root.exists()
