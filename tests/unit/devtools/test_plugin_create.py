# -*- coding: utf-8 -*-
"""插件脚手架命令（``plugin_create``）单测。

覆盖：命名归一、``--dry-run`` 不落盘、默认生成产物清单（页面菜单 + `plugin.json`）、
``--with-demo-model``（示例模型 / 0001_initial 迁移 / 5 个标准动作权限点）、
``--no-frontend``、前端路径与组件名一致、已存在目录拒绝与 ``--force`` 覆盖，
以及生成物的静态门禁（compileall + ruff check + ruff format --check）。

样本落在 tmp_path，不触碰仓库工作区。
"""

import json
import shutil
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

from devtools.services.plugins.scaffold import DEFAULT_HOST, ScaffoldError, parse_names


@pytest.fixture
def workspace(tmp_path):
    """隔离的后端输出根 + 前端仓根。"""

    package_root = tmp_path / "server" / "plugins" / "my-plugin"
    client = tmp_path / "client"
    client.mkdir()
    return package_root, client


def _create(workspace, *extra: str) -> str:
    package_root, client = workspace
    stdout = StringIO()
    call_command(
        "plugin_create",
        "my-plugin",
        *extra,
        path=str(package_root),
        frontend_root=str(client),
        stdout=stdout,
    )
    return stdout.getvalue()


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


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("raw", ["my-plugin", "my_plugin"])
def test_parse_names_normalizes_variants(raw):
    names = parse_names(raw)
    assert names.package == "my_plugin"
    assert names.dir_name == "my-plugin"
    assert names.component == "MyPlugin"
    assert names.frontend_dir == "my-plugin"
    assert names.config_class == "MyPluginConfig"
    assert names.locale_name == "myPlugin"


def test_parse_names_rejects_illegal_name():
    with pytest.raises(ScaffoldError, match="插件名非法"):
        parse_names("2bad")


def test_dry_run_prints_plan_without_writing(workspace):
    package_root, client = workspace
    output = _create(workspace, "--dry-run")

    assert "plugin_install" in output
    assert "load_init_json" in output
    assert "pnpm dev" in output
    assert str(package_root / "pyproject.toml") in output
    assert not package_root.exists()
    assert not (client / "src").exists()


def test_default_scaffold_layout(workspace):
    package_root, client = workspace
    output = _create(workspace)
    package = package_root / "my_plugin"

    for name in ("pyproject.toml", "README.md"):
        assert (package_root / name).is_file(), name
    for name in (
        "__init__.py",
        "plugin.json",
        "apps.py",
        "config.py",
        "modules.py",
        "models.py",
        "serializers.py",
        "views.py",
        "urls.py",
    ):
        assert (package / name).is_file(), name
    for name in ("__init__.py",):
        assert (package / "migrations" / name).is_file()
    for name in ("manifest.json", "menu.json", "menumeta.json"):
        assert (package / "seeds" / name).is_file(), name
    assert (package / "tests" / "test_plugin_smoke.py").is_file()
    # 无示例模型：不生成 0001_initial，models.py 是空骨架说明
    assert not (package / "migrations" / "0001_initial.py").exists()
    assert "PluginNote" not in (package / "models.py").read_text(encoding="utf-8")

    manifest = _load_json(package / "plugin.json")
    assert manifest["id"] == "my_plugin"
    assert manifest["apps"] == ["my_plugin"]
    assert manifest["version"] == "0.1.0"
    assert manifest["host"] == DEFAULT_HOST
    assert manifest["frontend"] == {"extensions": "my-plugin"}
    assert manifest["contracts"] == [] and manifest["modules"] == ["my_plugin"] and manifest["requires"] == []
    # 只生成页面菜单（没有接口就没有可登记的权限点）
    assert [item["fields"]["name"] for item in _load_json(package / "seeds" / "menu.json")] == ["MyPlugin"]
    assert "plugin_install" in output


def test_with_demo_model_generates_crud_and_permission_points(workspace):
    package_root, client = workspace
    _create(workspace, "--with-demo-model")
    package = package_root / "my_plugin"

    assert "class PluginNote(DbAuditModel):" in (package / "models.py").read_text(encoding="utf-8")
    assert (package / "migrations" / "0001_initial.py").is_file()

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
    metas = _load_json(package / "seeds" / "menumeta.json")
    assert len(metas) == len(menus)
    # 种子 pk 确定性：--force 重新生成得到同一批 pk（重复 loaddata 覆盖同一批行）
    _create(workspace, "--with-demo-model", "--force")
    assert [item["pk"] for item in menus] == [item["pk"] for item in _load_json(package / "seeds" / "menu.json")]


def test_no_frontend_skips_frontend_page(workspace):
    package_root, client = workspace
    _create(workspace, "--no-frontend")

    assert not (client / "src" / "extensions" / "my-plugin").exists()
    manifest = _load_json(package_root / "my_plugin" / "plugin.json")
    assert manifest["frontend"] == {"extensions": ""}
    assert "--no-frontend" in (package_root / "README.md").read_text(encoding="utf-8")


def test_frontend_page_matches_component_and_menu(workspace):
    package_root, client = workspace
    _create(workspace, "--with-demo-model")
    page_dir = client / "src" / "extensions" / "my-plugin"

    index_vue = (page_dir / "index.vue").read_text(encoding="utf-8")
    assert 'name: "MyPlugin"' in index_vue
    assert "useMyPlugin" in index_vue
    assert 'locale-name="myPlugin"' in index_vue
    assert "/api/my_plugin/note" in (page_dir / "utils" / "api.ts").read_text(encoding="utf-8")
    assert "myPluginApi" in (page_dir / "utils" / "hook.tsx").read_text(encoding="utf-8")
    # 前端产物只消费 `@/sdk/plugin` 稳定面，不依赖会随宿主重构移动的内部实现路径
    for path in (page_dir / "index.vue", page_dir / "utils" / "api.ts", page_dir / "utils" / "hook.tsx"):
        content = path.read_text(encoding="utf-8")
        assert 'from "@/sdk/plugin"' in content, path
        assert "@/components/RePlusPage" not in content, path
        assert "@/api/base" not in content, path

    page_menu = _load_json(package_root / "my_plugin" / "seeds" / "menu.json")[0]["fields"]
    assert page_menu["name"] == "MyPlugin"
    assert page_menu["component"] == "extensions/my-plugin/index"


def test_missing_frontend_root_degrades_to_backend_only(tmp_path):
    package_root = tmp_path / "plugins" / "my-plugin"
    stdout = StringIO()
    call_command(
        "plugin_create",
        "my-plugin",
        path=str(package_root),
        frontend_root=str(tmp_path / "absent-client"),
        stdout=stdout,
    )
    assert "未找到前端仓库根" in stdout.getvalue()
    assert (package_root / "pyproject.toml").is_file()
    assert _load_json(package_root / "my_plugin" / "plugin.json")["frontend"] == {"extensions": ""}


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


def test_deprecation_notice_goes_to_stderr_only(workspace):
    package_root, client = workspace
    stdout, stderr = StringIO(), StringIO()

    call_command(
        "plugin_create",
        "my-plugin",
        "--dry-run",
        path=str(package_root),
        frontend_root=str(client),
        stdout=stdout,
        stderr=stderr,
    )

    notice = "[deprecated] 请改用 python manage.py xadmin <group> <action>（本命令为兼容别名，后续版本移除）"
    assert stderr.getvalue().splitlines() == [notice]
    assert "[deprecated]" not in stdout.getvalue()
    assert "plugin_install" in stdout.getvalue()


def test_generated_files_pass_static_gates(workspace):
    package_root, client = workspace
    _create(workspace, "--with-demo-model")

    _assert_python_compiles(package_root)
    _assert_ruff_clean(package_root)
    for path in package_root.rglob("*.json"):
        assert isinstance(_load_json(path), (dict, list)), path


def test_generated_plugin_uses_stable_sdk_surface(workspace):
    """后端模板从 ``common.plugin_sdk`` 导入稳定面，不直接依赖内核内部实现路径。"""

    package_root, _client = workspace
    _create(workspace, "--with-demo-model")
    package = package_root / "my_plugin"

    for name in ("models.py", "serializers.py", "views.py", "modules.py"):
        content = (package / name).read_text(encoding="utf-8")
        assert "from common.plugin_sdk import" in content, name
        assert "from common.core" not in content, name


def test_plugin_manifest_is_loadable(workspace):
    """清单加载器（``common.core.plugin_manifest``）就绪后校验 plugin.json 可解析。"""

    try:
        from common.core.plugin_manifest import load_manifest, validate_manifest
    except ImportError:  # pragma: no cover - 加载器尚未落地时跳过该断言
        pytest.skip("common.core.plugin_manifest 暂不存在：plugin.json 结构断言由本文件其余用例覆盖")

    package_root, client = workspace
    _create(workspace)
    manifest = load_manifest(package_root / "my_plugin" / "plugin.json")
    assert manifest.id == "my_plugin"
    assert manifest.frontend["extensions"] == "my-plugin"
    # 清单按内核校验口径（app label 形态 / PEP 440 / 前端扩展相对路径）零问题
    assert validate_manifest(manifest, getattr(settings, "VERSION", "")) == []
