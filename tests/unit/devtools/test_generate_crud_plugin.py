# -*- coding: utf-8 -*-
"""代码生成器插件模式单测（``--plugin`` / ``--plugin-path``）。

覆盖：插件根与产物路径规划（--dry-run 只打印不落盘）、实际生成到插件包 + 前端
``src/extensions/``、种子按主键合并进插件 ``seeds/``、``--register-app`` 互斥、
未知插件 id 的明确报错。样本仍用 ``demo.Book``（demo 仅在测试 settings 启用）。
"""

import json
from pathlib import Path

import pytest
from django.core.management import call_command

pytestmark = pytest.mark.django_db

MANIFEST = {
    "schemaVersion": 2,
    "id": "xadmin_demo_plugin",
    "name": "Xadmin Demo Plugin",
    "version": "0.1.0",
    "frontend": {"extensions": "demo-plugin"},
}


@pytest.fixture
def workspace(tmp_path):
    """隔离的宿主输出根 + 前端根 + 插件根（插件包名与 app label 同名：demo）。"""
    backend = tmp_path / "server"
    client = tmp_path / "client"
    root = tmp_path / "xadmin-demo-plugin"
    (root / "demo").mkdir(parents=True)
    backend.mkdir()
    client.mkdir()
    (root / "demo" / "__init__.py").write_text("", encoding="utf-8")
    (root / "demo" / "models.py").write_text(
        "#!/usr/bin/env python\n# -*- coding:utf-8 -*-\nfrom common.core.models import DbAuditModel\n",
        encoding="utf-8",
    )
    (root / "demo" / "xadmin.json").write_text(json.dumps(MANIFEST, ensure_ascii=False), encoding="utf-8")
    return backend, client, root


def _generate(workspace, *extra, **kwargs):
    backend, client, root = workspace
    call_command(
        "generate_crud",
        "demo.Book",
        *extra,
        output=str(backend),
        frontend_root=str(client),
        **kwargs,
    )


def _seed_rows(root: Path, name: str) -> list[dict]:
    return json.loads((root / "demo" / "seeds" / name).read_text(encoding="utf-8"))


def _compiles(app_dir: Path) -> None:
    for path in app_dir.rglob("*.py"):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


class TestDryRun:
    def test_plugin_path_prints_targets_without_writing(self, workspace, capsys):
        backend, client, root = workspace
        _generate(workspace, "--plugin-path", str(root), "--dry-run")
        output = capsys.readouterr().out

        assert "dry-run" in output
        # 后端产物指向插件包，而不是宿主 <output>/demo
        assert str(root / "demo" / "views.py") in output
        assert str(root / "demo" / "serializers.py") in output
        # 前端产物指向 src/extensions/<frontend>/<model>
        assert str(client / "src" / "extensions" / "demo-plugin" / "book" / "index.vue") in output
        # 种子进插件包
        assert str(root / "demo" / "seeds" / "menu.json") in output

        assert not (root / "demo" / "views.py").exists()
        assert not (root / "demo" / "seeds").exists()
        assert not (client / "src").exists()
        assert not (backend / "demo").exists()


class TestGenerateIntoPlugin:
    def test_backend_artifacts_land_in_plugin_package(self, workspace):
        backend, _client, root = workspace
        _generate(workspace, "--plugin-path", str(root))

        for name in ("serializers.py", "views.py", "urls.py", "config.py", "ai_declarations.py"):
            assert (root / "demo" / name).is_file(), f"缺少插件产物：{name}"
        views = (root / "demo" / "views.py").read_text(encoding="utf-8")
        assert "class BookViewSet(BaseModelSet):" in views
        # 宿主目录不被写入
        assert not (backend / "demo").exists()
        _compiles(root / "demo")

    def test_frontend_artifacts_land_in_extensions(self, workspace):
        _backend, client, root = workspace
        _generate(workspace, "--plugin-path", str(root))

        page_dir = client / "src" / "extensions" / "demo-plugin" / "book"
        for name in ("index.vue", "utils/api.ts", "utils/hook.tsx"):
            assert (page_dir / name).is_file(), f"缺少前端产物：{name}"
        assert not (client / "src" / "views").exists()

    def test_seed_uses_extensions_component(self, workspace):
        _backend, _client, root = workspace
        _generate(workspace, "--plugin-path", str(root))

        menu_rows = _seed_rows(root, "menu.json")
        page_menu = next(row for row in menu_rows if row["fields"]["menu_type"] == 1)
        assert page_menu["fields"]["component"] == "extensions/demo-plugin/book/index"
        assert page_menu["fields"]["path"] == "/extensions/demo-plugin/book/index"
        permissions = [row for row in menu_rows if row["fields"]["menu_type"] == 2]
        assert {row["fields"]["parent"] for row in permissions} == {page_menu["pk"]}
        assert [row["fields"]["name"] for row in permissions][0] == "list:DemoBook"
        # menumeta 与清单同时生成，清单登记两个种子文件
        assert _seed_rows(root, "menumeta.json")
        manifest = json.loads((root / "demo" / "seeds" / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["app"] == "demo"
        assert {entry["model"] for entry in manifest["files"]} == {"system.menu", "system.menumeta"}

    def test_seed_merge_keeps_existing_entries(self, workspace):
        """插件已有种子（如手写菜单）时按主键合并：既有条目保留，JSON 仍有效。"""
        _backend, _client, root = workspace
        seed_dir = root / "demo" / "seeds"
        seed_dir.mkdir(parents=True)
        existing = [
            {"model": "system.menu", "pk": "keep-me", "fields": {"name": "PluginNote", "menu_type": 1}},
        ]
        (seed_dir / "menu.json").write_text(json.dumps(existing, ensure_ascii=False), encoding="utf-8")
        (seed_dir / "menumeta.json").write_text("[]\n", encoding="utf-8")
        (seed_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "app": "demo",
                    "depends": ["system", "identity"],
                    "url_prefixes": [],
                    "files": [{"name": "menu.json", "model": "system.menu", "kind": "contract", "order": 40}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        _generate(workspace, "--plugin-path", str(root))

        rows = _seed_rows(root, "menu.json")
        assert any(row["pk"] == "keep-me" for row in rows)
        assert any(row["fields"].get("name") == "list:DemoBook" for row in rows)
        assert any(row["fields"].get("menu_type") == 1 for row in rows)
        manifest = json.loads((seed_dir / "manifest.json").read_text(encoding="utf-8"))
        assert {entry["name"] for entry in manifest["files"]} == {"menu.json", "menumeta.json"}

    def test_manifest_frontend_absent_uses_kebab_case(self, workspace):
        _backend, client, root = workspace
        (root / "demo" / "xadmin.json").write_text(
            json.dumps({"schemaVersion": 2, "id": "xadmin_demo_plugin", "name": "Demo", "version": "0.1.0"}),
            encoding="utf-8",
        )
        _generate(workspace, "--plugin-path", str(root))
        assert (client / "src" / "extensions" / "xadmin-demo-plugin" / "book" / "index.vue").is_file()

    def test_manifest_inside_package_dir(self, workspace):
        """清单与 apps.py 同级（插件包内）时产物仍落进该包目录，不再套一层 app 目录。"""
        _backend, client, root = workspace
        package = root / "demo"
        _generate(workspace, "--plugin-path", str(package))
        assert (package / "views.py").is_file()
        assert (package / "seeds" / "menu.json").is_file()
        assert not (package / "demo").exists()
        assert (client / "src" / "extensions" / "demo-plugin" / "book" / "index.vue").is_file()

    def test_next_steps_mention_plugin_assembly(self, workspace, capsys):
        _generate(workspace, "--plugin-path", str(workspace[2]))
        steps = capsys.readouterr().out.split("后续步骤", 1)[1]
        assert "插件装配" in steps
        assert "无需 --register-app" in steps
        assert "src/extensions/demo-plugin/book" in steps


class TestGuards:
    def test_register_app_is_mutually_exclusive(self, workspace):
        from django.core.management.base import CommandError

        backend, _client, root = workspace
        with pytest.raises(CommandError, match="互斥"):
            _generate(workspace, "--plugin-path", str(root), "--register-app")
        assert not (backend / "config.yml").exists()
        assert not (root / "demo" / "views.py").exists()

    def test_missing_plugin_path_rejected(self, workspace, tmp_path):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match="plugin-path"):
            _generate(workspace, "--plugin-path", str(tmp_path / "no-such-plugin"))

    def test_unknown_plugin_id_rejected(self, workspace):
        from django.core.management.base import CommandError

        backend, _client, _root = workspace
        with pytest.raises(CommandError, match="xadmin.json"):
            _generate(workspace, "--plugin", "no_such_plugin")
        assert not (backend / "demo").exists()
