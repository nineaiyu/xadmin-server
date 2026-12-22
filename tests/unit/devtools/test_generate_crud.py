# -*- coding: utf-8 -*-
"""代码生成器单测。

覆盖：产物清单与关键结构、生成即过门禁（ruff check + ruff format --check）、
幂等（重复执行不改内容 / 生成块不重复）、共享文件合并（import 去重、urls 注册行插入）、
菜单种子结构（权限码 / 路径正则 / uuid5 确定性）、--dry-run 不落盘。

样本用 `demo.Book`（demo 仅在测试 settings 启用，见 tests/settings_real.py 的 XADMIN_APPS 注入）。
"""

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from django.conf import settings
from django.core.management import call_command

from devtools.management.commands.generate_crud import (
    BLOCK_END,
    BLOCK_START,
    PERMISSION_ACTIONS,
    Command,
)

pytestmark = pytest.mark.django_db


def _ruff():
    candidates = [
        shutil.which("ruff"),
        str(Path(settings.PROJECT_DIR) / ".venv" / "bin" / "ruff"),
        str(Path(settings.PROJECT_DIR) / ".venv" / "Scripts" / "ruff.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    pytest.fail("未找到 ruff：生成物必须过 ruff check / ruff format 门禁（pip install -r requirements-dev.txt）")


def _assert_ruff_clean(target: Path):
    config = str(Path(settings.PROJECT_DIR) / "ruff.toml")
    for args in (["check", "--no-cache"], ["format", "--check"]):
        result = subprocess.run(
            [_ruff(), *args, "--config", config, str(target)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"ruff {' '.join(args)} 未通过：\n{result.stdout}\n{result.stderr}"


def _assert_python_compiles(target: Path):
    for path in target.rglob("*.py"):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


@pytest.fixture
def workspace(tmp_path):
    """隔离的输出根 + 前端根。"""
    backend = tmp_path / "server"
    client = tmp_path / "client"
    backend.mkdir()
    client.mkdir()
    return backend, client


def _generate(workspace, *extra):
    backend, client = workspace
    call_command(
        "generate_crud",
        "demo.Book",
        *extra,
        output=str(backend),
        frontend_root=str(client),
    )
    return backend, client


def _seed_entries(workspace) -> list[dict]:
    """生成的应用种子：menumeta 与 menu 两个文件按装载序合并（种子已按应用分层）。"""

    seed_dir = workspace[0] / "demo" / "seeds"
    entries: list[dict] = []
    for name in ("menumeta.json", "menu.json"):
        path = seed_dir / name
        if path.is_file():
            entries.extend(json.loads(path.read_text(encoding="utf-8")))
    return entries


class TestArtifacts:
    def test_backend_and_frontend_artifacts(self, workspace):
        backend, client = _generate(workspace)
        expected = [
            backend / "demo" / "serializers.py",
            backend / "demo" / "views.py",
            backend / "demo" / "urls.py",
            backend / "demo" / "config.py",
            backend / "demo" / "seeds" / "menu.json",
            client / "src" / "views" / "demo" / "book" / "index.vue",
            client / "src" / "views" / "demo" / "book" / "utils" / "api.ts",
            client / "src" / "views" / "demo" / "book" / "utils" / "hook.tsx",
            client / "locales" / "zh-CN.yaml",
            client / "locales" / "en.yaml",
        ]
        for path in expected:
            assert path.exists(), f"缺少产物：{path}"
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)

    def test_ai_declarations_artifact(self, workspace):
        """默认携带 AI 动作声明骨架（只读动作可直接注册，写动作注释给出）。"""
        backend, _ = _generate(workspace)
        path = backend / "demo" / "ai_declarations.py"
        assert path.exists(), "缺少 AI 声明产物"
        text = path.read_text(encoding="utf8")
        assert "AI_ACTIONS" in text
        assert "AI_READ_ACTIONS" not in text  # 统一使用 AI_ACTIONS 约定
        assert '"/api/demo/book"' in text
        assert "api_action(" in text
        assert "# AI_WRITE_ACTIONS" in text  # 写动作以注释给出
        assert "TAGGABLE_MODEL_KEYS" not in text  # 未加 --with-tags 时不出现标签声明
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)

    def test_ai_declarations_follow_module_trim(self, workspace):
        """--with-module 时声明自带 modules 归属（停用模块即从 AI 目录移除）。"""
        backend, _ = _generate(workspace, "--with-module", "--module-id", "crm")
        text = (backend / "demo" / "ai_declarations.py").read_text(encoding="utf8")
        assert 'modules=("crm",)' in text
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)

    def test_ai_declarations_merge_multiple_models(self, workspace):
        """同一应用多模型按生成块合并，不产生第二个 AI_ACTIONS 覆盖前者。"""
        backend, client = workspace
        for model in ("task.ExportRecord", "task.ImportRecord"):
            call_command(
                "generate_crud",
                model,
                "--skip-frontend",
                "--skip-menu-seed",
                output=str(backend),
                frontend_root=str(client),
            )
        path = backend / "task" / "ai_declarations.py"
        text = path.read_text(encoding="utf8")
        assert text.count("AI_ACTIONS = {") == 1
        assert "export_record.list" in text and "import_record.list" in text
        assert text.count("xadmin:generated:ai-actions-export_record:start") == 1
        assert text.count("xadmin:generated:ai-actions-import_record:start") == 1
        # 重复生成同一模型：跳过且不改内容（幂等）
        before = path.read_text(encoding="utf8")
        call_command(
            "generate_crud",
            "task.ImportRecord",
            "--skip-frontend",
            "--skip-menu-seed",
            output=str(backend),
            frontend_root=str(client),
        )
        assert path.read_text(encoding="utf8") == before
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)

    def test_with_tags_and_tests_flags(self, workspace):
        """--with-tags 附带白名单声明；--with-tests 生成测试骨架。"""
        backend, _ = _generate(workspace, "--with-tags", "--with-tests")
        declarations = (backend / "demo" / "ai_declarations.py").read_text(encoding="utf8")
        assert 'TAGGABLE_MODEL_KEYS = ["demo.book"]' in declarations
        skeleton = backend / "tests" / "unit" / "demo" / "test_book_api.py"
        assert skeleton.exists()
        text = skeleton.read_text(encoding="utf8")
        assert "test_list_requires_auth" in text and 'LIST_URL = "/api/demo/book"' in text
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)

    def test_ruff_clean_when_appending_to_existing_views(self, workspace):
        """共享文件合并路径同样要过门禁（E402 已全局忽略，import 去重防 F811）。"""
        backend, _ = workspace
        app_dir = backend / "demo"
        app_dir.mkdir(parents=True)
        (app_dir / "views.py").write_text(
            "#!/usr/bin/env python\n"
            "# -*- coding:utf-8 -*-\n"
            "from common.core.modelset import BaseModelSet\n"
            "\n"
            "\n"
            "class ExistingViewSet(BaseModelSet):\n"
            '    """已存在的视图"""\n',
            encoding="utf-8",
        )
        _generate(workspace)
        text = (app_dir / "views.py").read_text(encoding="utf-8")
        # 已导入的 BaseModelSet 不再重复导入（F811 守护）
        assert text.count("from common.core.modelset import BaseModelSet") == 1
        assert "class BookViewSet(BaseModelSet):" in text
        _assert_ruff_clean(backend)

    def test_serializer_excludes_audit_fields(self, workspace):
        backend, _ = _generate(workspace)
        serializer = (backend / "demo" / "serializers.py").read_text(encoding="utf-8")
        # 审计字段（creator/modifier/dept_belong）由框架维护，不入序列化器可写字段
        assert '"creator"' not in serializer
        assert '"modifier"' not in serializer
        assert '"dept_belong"' not in serializer
        assert "        model = models.Book" in serializer

    def test_views_and_urls_structure(self, workspace):
        backend, _ = _generate(workspace)
        views = (backend / "demo" / "views.py").read_text(encoding="utf-8")
        assert "class BookViewSetFilter(BaseFilterSet):" in views
        assert 'name = filters.CharFilter(field_name="name", lookup_expr="icontains")' in views
        assert '    ordering_fields = ["created_time"]' in views
        urls = (backend / "demo" / "urls.py").read_text(encoding="utf-8")
        assert 'router.register("book", BookViewSet, basename="book")' in urls
        assert "router = SimpleRouter(False)" in urls

    def test_dry_run_writes_nothing(self, workspace, capsys):
        backend, client = workspace
        call_command(
            "generate_crud",
            "demo.Book",
            output=str(backend),
            frontend_root=str(client),
            dry_run=True,
        )
        output = capsys.readouterr().out
        assert "dry-run" in output
        assert not (backend / "demo").exists()
        assert not (client / "src").exists()


class TestIdempotency:
    def test_second_run_skips_and_keeps_content(self, workspace):
        backend, client = _generate(workspace)
        serializers = (backend / "demo" / "serializers.py").read_text(encoding="utf-8")
        views = (backend / "demo" / "views.py").read_text(encoding="utf-8")
        _generate(workspace)
        assert (backend / "demo" / "serializers.py").read_text(encoding="utf-8") == serializers
        assert (backend / "demo" / "views.py").read_text(encoding="utf-8") == views
        # 生成块只出现一次（重复执行不会叠加）
        key = "views-book"
        assert views.count(BLOCK_START.format(key=key)) == 1
        assert views.count("class BookViewSet(BaseModelSet):") == 1

    def test_force_replaces_block_without_duplication(self, workspace):
        backend, _ = _generate(workspace)
        views_path = backend / "demo" / "views.py"
        _generate(workspace, "--force")
        text = views_path.read_text(encoding="utf-8")
        key = "views-book"
        assert text.count(BLOCK_START.format(key=key)) == 1
        assert text.count(BLOCK_END.format(key=key)) == 1
        assert text.count("class BookViewSet(BaseModelSet):") == 1
        _assert_ruff_clean(backend)

    def test_urls_registration_is_idempotent(self, workspace):
        backend, _ = _generate(workspace)
        urls_path = backend / "demo" / "urls.py"
        before = urls_path.read_text(encoding="utf-8")
        _generate(workspace, "--force")
        after = urls_path.read_text(encoding="utf-8")
        assert after.count('router.register("book", BookViewSet, basename="book")') == 1
        assert before == after


class TestUrlsMerge:
    def test_register_line_inserted_before_urlpatterns(self, workspace):
        backend, _ = workspace
        app_dir = backend / "demo"
        app_dir.mkdir(parents=True)
        (app_dir / "urls.py").write_text(
            "#!/usr/bin/env python\n"
            "# -*- coding:utf-8 -*-\n"
            "from rest_framework.routers import SimpleRouter\n"
            "\n"
            "from demo.views import ExistingViewSet\n"
            "\n"
            'app_name = "demo"\n'
            "\n"
            "router = SimpleRouter(False)\n"
            "\n"
            'router.register("existing", ExistingViewSet, basename="existing")\n'
            "\n"
            "urlpatterns = []\n"
            "urlpatterns += router.urls\n",
            encoding="utf-8",
        )
        _generate(workspace)
        text = (app_dir / "urls.py").read_text(encoding="utf-8")
        # 同模块 from-import 合并为一行且按字母序（ruff isort 口径，独立成行会 I001）
        assert "from demo.views import BookViewSet, ExistingViewSet" in text
        assert text.index('router.register("book"') < text.index("urlpatterns = []")
        assert 'router.register("existing"' in text
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)

    def test_multiline_import_is_preserved_and_merged(self, workspace):
        """文件已有多行括号 import 时不能被打散：同模块名字在括号内排序追加。"""
        backend, _ = workspace
        app_dir = backend / "demo"
        app_dir.mkdir(parents=True)
        (app_dir / "urls.py").write_text(
            "from rest_framework.routers import SimpleRouter\n"
            "\n"
            "from demo.views import (\n"
            "    ExistingViewSet,\n"
            ")\n"
            "\n"
            "router = SimpleRouter(False)\n"
            "\n"
            'router.register("existing", ExistingViewSet, basename="existing")\n'
            "\n"
            "urlpatterns = []\n"
            "urlpatterns += router.urls\n",
            encoding="utf-8",
        )
        _generate(workspace)
        text = (app_dir / "urls.py").read_text(encoding="utf-8")
        assert "from demo.views import (\n    BookViewSet,\n    ExistingViewSet,\n)" in text
        assert text.index('router.register("book"') < text.index("urlpatterns = []")
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)

    def test_other_multiline_import_untouched(self, workspace):
        """不同模块的多行 import 原样保留，新 import 按 section 顺序单独插入。"""
        backend, _ = workspace
        app_dir = backend / "demo"
        app_dir.mkdir(parents=True)
        (app_dir / "urls.py").write_text(
            "from rest_framework.routers import (\n    SimpleRouter,\n)\n"
            "\n"
            "from demo.views import ExistingViewSet\n"
            "\n"
            "router = SimpleRouter(False)\n"
            "\n"
            'router.register("existing", ExistingViewSet, basename="existing")\n'
            "\n"
            "urlpatterns = []\n"
            "urlpatterns += router.urls\n",
            encoding="utf-8",
        )
        _generate(workspace)
        text = (app_dir / "urls.py").read_text(encoding="utf-8")
        assert "from rest_framework.routers import (\n    SimpleRouter,\n)" in text
        assert "from demo.views import BookViewSet, ExistingViewSet" in text
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)


class TestMenuSeed:
    def test_seed_structure_and_deterministic_pk(self, workspace):
        backend, _ = _generate(workspace)
        seed_path = backend / "demo" / "seeds" / "menu.json"
        entries = json.loads(seed_path.read_text(encoding="utf-8"))
        permissions = [item for item in entries if item["model"] == "system.menu" and item["fields"]["menu_type"] == 2]
        assert [item["fields"]["name"] for item in permissions] == [
            f"{action}:DemoBook" for action, _method, _path in PERMISSION_ACTIONS
        ]
        list_permission = permissions[0]["fields"]
        assert list_permission["method"] == "GET"
        assert list_permission["path"] == "api/demo/book$"
        detail = permissions[1]["fields"]
        assert detail["path"] == "api/demo/book/(?P<pk>[^/.]+)$"
        assert detail["method"] == "GET"
        # 权限码挂到页面菜单下，页面菜单是 MENU 类型
        page_menu = next(
            item for item in entries if item["model"] == "system.menu" and item["fields"]["menu_type"] == 1
        )
        assert page_menu["fields"]["component"] == "demo/book/index"
        assert {item["fields"]["parent"] for item in permissions} == {page_menu["pk"]}
        # 重复生成：同一批 pk（uuid5 确定性，重复 loaddata 覆盖同一批行）
        before = seed_path.read_text(encoding="utf-8")
        _generate(workspace, "--force")
        assert seed_path.read_text(encoding="utf-8") == before

    def test_seed_importable_by_loaddata(self, workspace):
        """种子必须是 Django fixture 可加载形态（这里校验必需字段已齐备）。"""
        backend, _ = _generate(workspace)
        entries = _seed_entries(workspace)
        menus = [item for item in entries if item["model"] == "system.menu"]
        for menu in menus:
            for required in ("name", "path", "menu_type", "meta", "is_active"):
                assert required in menu["fields"], f"{menu['fields']['name']} 缺少 {required}"
        # 模型未同步（ModelLabelField 不存在）时留空数组，不生成悬空引用
        assert all(menu["fields"]["model"] == [] for menu in menus)


class TestBootstrap:
    """--bootstrap：sync_model_field + loaddata 一条龙幂等入库（--grant-to 显式授权）。"""

    def test_bootstrap_loads_seed_and_grants_role(self, workspace):
        from identity.models.role import UserRole
        from system.models import Menu

        role = UserRole.objects.create(name="Ops", code="ops")
        backend, _ = _generate(workspace, "--bootstrap", "--grant-to", "ops")

        seed = _seed_entries(workspace)
        menu_pks = [entry["pk"] for entry in seed if entry["model"] == "system.menu"]
        assert Menu.objects.filter(pk__in=menu_pks).count() == len(menu_pks)
        # 权限点已关联模型节点（字段权限可用）：bootstrap 内先跑 sync_model_field 并回填种子
        for menu in Menu.objects.filter(pk__in=menu_pks, menu_type=2):
            assert menu.model.count() == 1, f"权限点 {menu.name} 未关联模型节点"
        # 授权：页面菜单 + 全部权限点挂到角色
        assert role.menu.count() == len(menu_pks)

    def test_bootstrap_idempotent(self, workspace):
        """重复 --bootstrap：菜单数与授权数不变（uuid5 确定性 pk upsert + M2M 幂等）。"""
        from identity.models.role import UserRole
        from system.models import Menu

        UserRole.objects.create(name="Ops", code="ops")
        # 执行两次本身即断言对象（幂等性来自第二次 run 的 upsert 行为）
        self._run_twice(workspace)
        menu_count = Menu.objects.filter(name__contains="Book").count()
        role_menu_count = UserRole.objects.get(code="ops").menu.count()
        assert menu_count > 0 and role_menu_count > 0

        second_out = self._run_twice(workspace)
        assert Menu.objects.filter(name__contains="Book").count() == menu_count
        assert UserRole.objects.get(code="ops").menu.count() == role_menu_count
        # 二次执行的后续步骤清单不再包含入库步骤（已代办）
        assert "权限点与菜单入库" not in second_out

    @staticmethod
    def _run_twice(workspace) -> str:
        import io

        from django.core.management import call_command

        backend, client = workspace
        out = io.StringIO()
        call_command(
            "generate_crud",
            "demo.Book",
            "--bootstrap",
            "--grant-to",
            "ops",
            "--force",
            output=str(backend),
            frontend_root=str(client),
            stdout=out,
        )
        return out.getvalue()

    def test_bootstrap_without_grant_skips_authorization(self, workspace, capsys):
        from identity.models.role import UserRole
        from system.models import Menu

        UserRole.objects.create(name="Ops", code="ops")
        _generate(workspace, "--bootstrap")
        assert Menu.objects.filter(name="DemoBook").exists()
        assert UserRole.objects.get(code="ops").menu.count() == 0
        assert "跳过角色授权" in capsys.readouterr().out


class TestGenerateVerifyStrict:
    """--strict：生成后自检失败必须以非零码退出（只报告模式保持原行为）。"""

    def test_verify_reports_gap_and_drift_as_failures(self, monkeypatch):
        command = Command()
        command.stdout = io.StringIO()

        def fake_call_command(name, **kwargs):
            if name == "sync_menu_permissions":
                kwargs["stdout"].write("扫描到 10 条路由，缺口 2 条 → 计划新增 2 个（无法归属 0）\n")
                return None
            if name == "dump_openapi":
                raise RuntimeError("schema drift")
            return None

        monkeypatch.setattr("django.core.management.call_command", fake_call_command)
        failures = command._verify_generated()
        assert failures == ["权限点缺口 2 条", "OpenAPI 契约已漂移"]

    def test_verify_passes_when_checks_are_clean(self, monkeypatch):
        command = Command()
        command.stdout = io.StringIO()

        def fake_call_command(name, **kwargs):
            if name == "sync_menu_permissions":
                kwargs["stdout"].write("扫描到 10 条路由，缺口 0 条 → 计划新增 0 个（无法归属 0）\n")
            return None

        monkeypatch.setattr("django.core.management.call_command", fake_call_command)
        assert command._verify_generated() == []

    def test_strict_implies_verify_and_raises(self, workspace, monkeypatch):
        from django.core.management.base import CommandError

        called = []

        def fake_verify(self):
            called.append(True)
            return ["权限点缺口 1 条"]

        monkeypatch.setattr(Command, "_verify_generated", fake_verify)
        with pytest.raises(CommandError, match="生成后自检未通过"):
            _generate(workspace, "--strict")
        assert called == [True]


class TestModuleDeclaration:
    """--with-module：写入/合并 {app}/xadmin.json 的模块声明（模板与 generate_module 同源）。"""

    def test_with_module_writes_manifest(self, workspace):
        from common.core.package import load_package_manifest

        # 真实 app 声明（demo 示例模块）已占用 id "demo"：样板改用不冲突的 id
        backend, _ = _generate(workspace, "--with-module", "--module-id", "demo_ext")
        target = backend / "demo" / "xadmin.json"
        assert target.exists()
        assert not (backend / "demo" / "modules.py").exists()
        payload = json.loads(target.read_text(encoding="utf-8"))
        assert payload["schemaVersion"] == 2
        assert payload["id"] == "demo"
        assert payload["kind"] == "third-party"
        module = payload["modules"][0]
        assert module["id"] == "demo_ext"
        assert module["level"] == "optional"
        assert module["menus"] == ["DemoBook"]
        # demo 有 config.py::URLPATTERNS：路由前缀交由运行期推导（单一事实源），
        # 声明侧不重复书写
        assert "routes" not in module
        assert [item.id for item in load_package_manifest(target).modules] == ["demo_ext"]
        _assert_ruff_clean(backend)

    def test_with_module_keeps_routes_without_urlpatterns(self, workspace, monkeypatch):
        """无可推导来源的 app（内置 app 形态）保留显式路由前缀兜底。"""

        monkeypatch.setattr("common.core.modules.derive_route_prefixes", lambda app_label: ())
        backend, _ = _generate(workspace, "--with-module", "--module-id", "demo_ext")
        payload = json.loads((backend / "demo" / "xadmin.json").read_text(encoding="utf-8"))
        assert payload["modules"][0]["routes"] == ["^/api/demo/"]
        _assert_ruff_clean(backend)

    def test_module_id_conflict_degrades_to_notice(self, workspace, capsys):
        backend, _ = workspace
        _generate(workspace, "--with-module", "--module-id", "chat")
        assert not (backend / "demo" / "xadmin.json").exists()
        assert "模块 id 已存在" in capsys.readouterr().out

    def test_module_level_option(self, workspace):
        backend, _ = _generate(workspace, "--with-module", "--module-id", "demo_ext", "--module-level", "standard")
        payload = json.loads((backend / "demo" / "xadmin.json").read_text(encoding="utf-8"))
        assert payload["modules"][0]["level"] == "standard"

    def test_with_module_merges_existing_manifest(self, workspace):
        backend, _ = workspace
        app_dir = backend / "demo"
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "xadmin.json").write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "id": "demo",
                    "name": "演示应用",
                    "version": "2.0.0",
                    "kind": "third-party",
                    "description": "自定义清单",
                    "modules": [{"id": "existing_mod", "name": "已有", "level": "standard"}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        _generate(workspace, "--with-module", "--module-id", "demo_ext")
        payload = json.loads((app_dir / "xadmin.json").read_text(encoding="utf-8"))
        assert payload["version"] == "2.0.0"
        assert payload["description"] == "自定义清单"
        assert [item["id"] for item in payload["modules"]] == ["existing_mod", "demo_ext"]

    def test_with_module_duplicate_id_in_manifest_degrades_to_notice(self, workspace, capsys):
        backend, _ = workspace
        app_dir = backend / "demo"
        app_dir.mkdir(parents=True, exist_ok=True)
        original = json.dumps(
            {
                "schemaVersion": 2,
                "id": "demo",
                "name": "演示应用",
                "version": "2.0.0",
                "kind": "third-party",
                "modules": [{"id": "demo_ext", "name": "旧声明", "level": "optional"}],
            },
            ensure_ascii=False,
        )
        manifest_file = app_dir / "xadmin.json"
        manifest_file.write_text(original, encoding="utf-8")
        _generate(workspace, "--with-module", "--module-id", "demo_ext")
        assert "模块 id 已存在" in capsys.readouterr().out
        assert manifest_file.read_text(encoding="utf-8") == original
        # --force 只覆盖同名模块条目
        _generate(workspace, "--with-module", "--module-id", "demo_ext", "--force")
        payload = json.loads(manifest_file.read_text(encoding="utf-8"))
        assert [item["id"] for item in payload["modules"]] == ["demo_ext"]

    def test_dry_run_writes_no_module_file(self, workspace):
        backend, client = workspace
        call_command(
            "generate_crud",
            "demo.Book",
            output=str(backend),
            frontend_root=str(client),
            with_module=True,
            dry_run=True,
        )
        assert not (backend / "demo").exists()


class TestNextSteps:
    """生成后的「后续步骤」清单：把手工四件事收敛为可复制命令。"""

    def test_prints_loaddata_doctor_and_authorize(self, workspace, capsys):
        _generate(workspace)
        output = capsys.readouterr().out
        assert "后续步骤" in output
        assert "python manage.py loaddata" in output
        assert "demo/seeds/menu.json" in output
        assert "python manage.py doctor" in output
        assert "*:DemoBook" in output

    def test_skip_menu_seed_omits_loaddata(self, workspace, capsys):
        _generate(workspace, "--skip-menu-seed")
        output = capsys.readouterr().out
        assert "loaddata" not in output
        assert "后续步骤" in output

    def test_with_module_omits_module_hint(self, workspace, capsys):
        _generate(workspace, "--with-module")
        output = capsys.readouterr().out
        assert "--with-module" not in output.split("后续步骤", 1)[1]


class TestPackageMode:
    def test_writes_module_files_into_packages(self, workspace):
        """serializers / views 为包时各写独立模块，urls 的 import 指向具体模块。"""
        backend, _ = _generate(workspace)
        assert (backend / "demo" / "serializers.py").exists()  # 无包时走共享文件合并
        app_dir = backend / "demo"
        for name in ("serializers", "views"):
            (app_dir / name).mkdir()
            (app_dir / name / "__init__.py").write_text("", encoding="utf-8")
        (app_dir / "urls.py").unlink()
        _generate(workspace, "--force")
        views = app_dir / "views" / "book.py"
        assert views.exists()
        assert "from demo.serializers.book import BookSerializer" in views.read_text(encoding="utf-8")
        urls = (app_dir / "urls.py").read_text(encoding="utf-8")
        assert "from demo.views.book import BookViewSet" in urls
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)


class TestOptions:
    def test_menu_parent_option(self, workspace):
        parent = "11111111-1111-1111-1111-111111111111"
        backend, client = workspace
        call_command(
            "generate_crud",
            "demo.Book",
            output=str(backend),
            frontend_root=str(client),
            parent=parent,
        )
        entries = _seed_entries(workspace)
        page_menu = next(item for item in entries if item["fields"].get("menu_type") == 1)
        assert page_menu["fields"]["parent"] == parent

    def test_with_import_export_adds_mixins_and_permissions(self, workspace):
        backend, _ = _generate(workspace, "--with-import-export")
        views = (backend / "demo" / "views.py").read_text(encoding="utf-8")
        assert "class BookViewSet(BaseModelSet, ImportExportDataAction):" in views
        entries = _seed_entries(workspace)
        names = [item["fields"]["name"] for item in entries if item["fields"].get("menu_type") == 2]
        assert "exportData:DemoBook" in names
        assert "importData:DemoBook" in names
        _assert_ruff_clean(backend)

    def test_skip_frontend_and_menu_seed(self, workspace):
        backend, client = _generate(workspace, "--skip-frontend", "--skip-menu-seed")
        assert (backend / "demo" / "urls.py").exists()
        assert not (client / "src").exists()
        assert not (backend / "demo" / "seeds").exists()

    def test_unknown_model_rejected(self, workspace):
        from django.core.management.base import CommandError

        backend, client = workspace
        with pytest.raises(CommandError):
            call_command(
                "generate_crud",
                "demo.NotExist",
                output=str(backend),
                frontend_root=str(client),
            )

    def test_invalid_component_rejected(self, workspace):
        """--component 会内插为前端标识符 / i18n key：非法值在生成前拒绝。"""
        from django.core.management.base import CommandError

        backend, client = workspace
        for component in ("bad name", "../evil", "1Book", "Demo-Book"):
            with pytest.raises(CommandError, match="component"):
                call_command(
                    "generate_crud",
                    "demo.Book",
                    component=component,
                    output=str(backend),
                    frontend_root=str(client),
                )


class TestImportGrouping:
    """生成物 import 分组：口径与 ruff.toml 的 known-first-party 一致（否则产物 I001）。"""

    def test_unregistered_new_app_treated_as_first_party(self):
        """未登记在 FIRST_PARTY_TOP_LEVEL 的新 app 名必须按第一方归组。

        回归背景（二开走查实测）：新建 app（如 asset）首次 `generate_crud` 时，
        其 import 被当成第三方与 common.* 分组，产物 ruff check 直接 I001——
        即「生成即过门禁」对内置 demo app 成立、对新 app 不成立。
        """
        from devtools.management.commands._generate_crud.merging import MergeMixin

        lines = [
            "from brandnew.models import Thing",
            "from django_filters import rest_framework as filters",
            "from common.core.filter import BaseFilterSet",
        ]
        assert MergeMixin._group_imports(lines, {"brandnew"}) == [
            "from django_filters import rest_framework as filters",
            "",
            "from brandnew.models import Thing",
            "from common.core.filter import BaseFilterSet",
        ]

    def test_extra_app_keeps_builtin_first_party_intact(self):
        """已登记 app（demo）重复传入 extra 时分组结果不变（幂等）。"""
        from devtools.management.commands._generate_crud.merging import MergeMixin

        lines = [
            "from demo.models import Book",
            "from common.core.serializers import BaseModelSerializer",
        ]
        assert MergeMixin._group_imports(lines, {"demo"}) == MergeMixin._group_imports(lines)


class TestDictFields:
    """--dict-field：字段绑定数据字典（DictChoiceField 显式声明，GUI 同源能力）。"""

    def test_integer_field_gets_value_cast(self, workspace):
        backend, _ = _generate(workspace, "--dict-field", "category=book_category")
        serializer = (backend / "demo" / "serializers.py").read_text(encoding="utf-8")
        assert "from common.core.fields_dict import DictChoiceField" in serializer
        assert 'category = DictChoiceField(dict_code="book_category", value_cast=int)' in serializer
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)

    def test_char_field_without_cast(self, workspace):
        backend, _ = _generate(workspace, "--dict-field", "name=book_tag")
        serializer = (backend / "demo" / "serializers.py").read_text(encoding="utf-8")
        assert 'name = DictChoiceField(dict_code="book_tag")' in serializer
        assert "value_cast" not in serializer
        _assert_ruff_clean(backend)

    def test_without_dict_field_no_declaration(self, workspace):
        """未绑定时产物与历史形态逐字节一致（幂等回归保护）。"""
        backend, _ = _generate(workspace)
        serializer = (backend / "demo" / "serializers.py").read_text(encoding="utf-8")
        assert "DictChoiceField" not in serializer

    def test_unknown_field_rejected(self, workspace):
        from django.core.management.base import CommandError

        backend, client = workspace
        with pytest.raises(CommandError):
            call_command(
                "generate_crud",
                "demo.Book",
                "--dict-field",
                "not_a_field=book_tag",
                output=str(backend),
                frontend_root=str(client),
            )

    def test_malformed_pair_rejected(self, workspace):
        from django.core.management.base import CommandError

        backend, client = workspace
        with pytest.raises(CommandError):
            call_command(
                "generate_crud",
                "demo.Book",
                "--dict-field",
                "just-a-name",
                output=str(backend),
                frontend_root=str(client),
            )

    def test_idempotent_second_run(self, workspace):
        backend, _ = _generate(workspace, "--dict-field", "category=book_category")
        first = (backend / "demo" / "serializers.py").read_text(encoding="utf-8")
        _generate(workspace, "--dict-field", "category=book_category")
        assert (backend / "demo" / "serializers.py").read_text(encoding="utf-8") == first


class TestMenuIcon:
    """--menu-icon：菜单种子图标可配置（默认 ep:document）。"""

    @staticmethod
    def _page_meta_icon(workspace, *extra):
        backend, _ = _generate(workspace, *extra)
        entries = _seed_entries(workspace)
        page_meta = next(
            item for item in entries if item["model"] == "system.menumeta" and "is_show_menu" in item["fields"]
        )
        return page_meta["fields"]["icon"]

    def test_default_icon_is_ep_document(self, workspace):
        assert self._page_meta_icon(workspace) == "ep:document"

    def test_custom_icon(self, workspace):
        assert self._page_meta_icon(workspace, "--menu-icon", "ep:grid") == "ep:grid"


class TestMenuTitleAndOrdering:
    """--menu-title / --ordering：菜单标题与列表排序覆盖。"""

    def test_menu_title_overrides_seed_title(self, workspace):
        backend, _ = _generate(workspace, "--menu-title", "书籍管理")
        entries = _seed_entries(workspace)
        page_meta = next(
            item for item in entries if item["model"] == "system.menumeta" and "is_show_menu" in item["fields"]
        )
        assert page_meta["fields"]["title"] == "menus.DemoBook"
        permission_meta = next(
            item for item in entries if item["model"] == "system.menumeta" and "is_show_menu" not in item["fields"]
        )
        assert permission_meta["fields"]["title"].startswith("书籍管理-")

    def test_menu_title_defaults_to_verbose_name(self, workspace):
        backend, _ = _generate(workspace)
        entries = _seed_entries(workspace)
        page_meta = next(
            item for item in entries if item["model"] == "system.menumeta" and "is_show_menu" in item["fields"]
        )
        assert page_meta["fields"]["title"] == "menus.DemoBook"


class TestClientLocale:
    """生成产物带 zh/en 词条：菜单标题 + 表格字段 label（幂等合并）。"""

    def test_locale_files_generated(self, workspace):
        _, client = _generate(workspace)
        zh = yaml.safe_load((client / "locales" / "zh-CN.yaml").read_text(encoding="utf-8"))
        en = yaml.safe_load((client / "locales" / "en.yaml").read_text(encoding="utf-8"))
        assert zh["menus"]["DemoBook"] == "书籍名称"
        assert zh["demoBook"]["name"] == "书籍名称"
        assert zh["demoBook"]["isbn"] == "标准书号"
        assert en["menus"]["DemoBook"] == "Book"
        assert en["demoBook"]["name"] == "Name"

    def test_locale_merge_is_idempotent(self, workspace):
        _, client = _generate(workspace)
        path = client / "locales" / "zh-CN.yaml"
        _generate(workspace, "--force")
        text = path.read_text(encoding="utf-8")
        assert text.count("menus:") == 1
        assert text.count("demoBook:") == 1

    def test_skip_frontend_keeps_chinese_title(self, workspace):
        """--skip-frontend 不生成词条：菜单标题保留中文，不落无人翻译的 key。"""
        backend, client = _generate(workspace, "--skip-frontend")
        entries = _seed_entries(workspace)
        page_meta = next(
            item for item in entries if item["model"] == "system.menumeta" and "is_show_menu" in item["fields"]
        )
        assert page_meta["fields"]["title"] == "书籍名称"
        assert not (client / "locales" / "zh-CN.yaml").exists()

    def test_ordering_override_in_views(self, workspace):
        backend, _ = _generate(workspace, "--ordering", "isbn")
        views = (backend / "demo" / "views.py").read_text(encoding="utf-8")
        assert 'ordering = ["isbn"]' in views
        _assert_ruff_clean(backend)

    def test_ordering_desc_prefix(self, workspace):
        # argparse 选项式参数：负前缀值需用 = 传参
        backend, _ = _generate(workspace, "--ordering=-isbn")
        views = (backend / "demo" / "views.py").read_text(encoding="utf-8")
        assert 'ordering = ["-isbn"]' in views

    def test_invalid_ordering_rejected(self, workspace):
        from django.core.management.base import CommandError

        backend, client = workspace
        with pytest.raises(CommandError):
            call_command(
                "generate_crud",
                "demo.Book",
                "--ordering",
                'name"; import os',
                output=str(backend),
                frontend_root=str(client),
            )

    def test_skip_ai_omits_declaration(self, workspace):
        backend, _ = _generate(workspace, "--skip-ai")
        assert not (backend / "demo" / "ai_declarations.py").exists()


class TestClientHookScaffold:
    """前端 hook 产物自带自定义按钮样板（工具栏 / 行内，注释形态不参与 lint 语义）。"""

    def test_hook_contains_button_scaffold(self, workspace):
        _, client = _generate(workspace)
        hook = (client / "src" / "views" / "demo" / "book" / "utils" / "hook.tsx").read_text(encoding="utf-8")
        assert "tableBarButtonsProps" in hook
        assert "operationButtonsProps" in hook
        assert "customAction" in hook


class TestDefaultOrdering:
    """列表默认排序：模型未声明 Meta.ordering 时由生成物补声明。

    回归背景（二开走查实测）：门禁 tests/unit/system/test_viewset_ordering.py 要求
    列表 ViewSet 声明 ordering 或模型 Meta.ordering 非空——新生成的模块若两边都缺，
    分页会抛 UnorderedObjectListWarning，且新 app 会被门禁直接判失败。
    """

    class _Field:
        def __init__(self, name):
            self.name = name

    def _model(self, field_names, ordering=()):
        field_cls = self._Field

        class _Meta:
            fields = [field_cls(name) for name in field_names]

        _Meta.ordering = ordering

        class _Model:
            _meta = _Meta()

        return _Model

    def test_falls_back_to_pk_without_created_time(self):
        from devtools.management.commands._generate_crud.analysis import AnalysisMixin

        assert AnalysisMixin._default_ordering(self._model(["id", "name"])) == "-pk"

    def test_uses_created_time_when_present(self):
        from devtools.management.commands._generate_crud.analysis import AnalysisMixin

        assert AnalysisMixin._default_ordering(self._model(["created_time"])) == "-created_time"

    def test_empty_when_model_declares_ordering(self):
        from devtools.management.commands._generate_crud.analysis import AnalysisMixin

        assert AnalysisMixin._default_ordering(self._model(["pk"], ordering=("pk",))) == ""

    def test_generated_views_omit_ordering_when_model_declares_it(self, workspace):
        """demo.Book 已有 Meta.ordering → 产物不重复生成 ordering（避免双份真理）。"""
        backend, _ = _generate(workspace)
        views = (backend / "demo" / "views.py").read_text(encoding="utf-8")
        assert "ordering = [" not in views


class TestRegisterApp:
    """`--register-app`：app 自动写入 config.yml 的 XADMIN_APPS（幂等，复验后落盘）。"""

    @staticmethod
    def _write_config(workspace, content: str) -> Path:
        backend, _client = workspace
        (backend / "config.yml").write_text(content, encoding="utf-8")
        return backend / "config.yml"

    def test_inline_list_extended(self, workspace, settings):
        settings.XADMIN_APPS = []  # 测试 settings 里 demo 已注册；置空模拟未注册的新 app
        config = self._write_config(workspace, "HTTP_LISTEN_PORT: 8896\nXADMIN_APPS: []\n")
        _generate(workspace, "--register-app")
        updated = yaml.safe_load(config.read_text(encoding="utf-8"))
        assert updated["XADMIN_APPS"] == ["demo"]
        assert updated["HTTP_LISTEN_PORT"] == 8896  # 其余键不受影响

    def test_inline_list_appends_existing_items(self, workspace, settings):
        settings.XADMIN_APPS = []
        config = self._write_config(workspace, "XADMIN_APPS: [demo2]\n")
        _generate(workspace, "--register-app")
        assert yaml.safe_load(config.read_text(encoding="utf-8"))["XADMIN_APPS"] == ["demo2", "demo"]

    def test_block_list_inserts_after_key(self, workspace, settings):
        settings.XADMIN_APPS = []
        config = self._write_config(workspace, "XADMIN_APPS:\n  - demo2\n")
        _generate(workspace, "--register-app")
        text = config.read_text(encoding="utf-8")
        assert yaml.safe_load(text)["XADMIN_APPS"] == ["demo", "demo2"]
        assert "  - demo2" in text  # 原条目保留（非整块重写）

    def test_missing_key_appends_block(self, workspace, settings, capsys):
        settings.XADMIN_APPS = []
        config = self._write_config(workspace, "HTTP_LISTEN_PORT: 8896\n")
        _generate(workspace, "--register-app")
        updated = yaml.safe_load(config.read_text(encoding="utf-8"))
        assert updated["XADMIN_APPS"] == ["demo"]
        assert "--register-app: 已写入" in capsys.readouterr().out

    def test_idempotent_second_run_skips(self, workspace, settings, capsys):
        settings.XADMIN_APPS = []
        config = self._write_config(workspace, "XADMIN_APPS: []\n")
        _generate(workspace, "--register-app")
        first = config.read_text(encoding="utf-8")
        _generate(workspace, "--register-app")
        assert config.read_text(encoding="utf-8") == first
        assert "已在 config.yml 的 XADMIN_APPS 中，跳过" in capsys.readouterr().out

    def test_registered_in_settings_skips(self, workspace, capsys):
        # 测试 settings 默认 XADMIN_APPS 含 demo：不改配置文件、直接跳过
        config = self._write_config(workspace, "XADMIN_APPS: []\n")
        _generate(workspace, "--register-app")
        assert config.read_text(encoding="utf-8") == "XADMIN_APPS: []\n"
        assert "已在 XADMIN_APPS 中，跳过" in capsys.readouterr().out

    def test_without_config_prints_copy_hint(self, workspace, settings, capsys):
        settings.XADMIN_APPS = []
        backend, _client = workspace
        call_command("generate_crud", "demo.Book", output=str(backend), frontend_root=str(_client), register_app=True)
        assert "cp config_example.yml config.yml" in capsys.readouterr().out
        assert not (backend / "config.yml").exists()  # 不代建配置（避免 SECRET_KEY 语义漂移）

    def test_dry_run_prints_without_write(self, workspace, settings, capsys):
        settings.XADMIN_APPS = []
        config = self._write_config(workspace, "XADMIN_APPS: []\n")
        _generate(workspace, "--register-app", "--dry-run")
        assert config.read_text(encoding="utf-8") == "XADMIN_APPS: []\n"
        assert "(dry-run)" in capsys.readouterr().out

    def test_next_steps_mention_registered_app(self, workspace, settings, capsys):
        settings.XADMIN_APPS = []
        self._write_config(workspace, "XADMIN_APPS: []\n")
        _generate(workspace, "--register-app")
        output = capsys.readouterr().out
        steps = output.split("后续步骤", 1)[1]
        assert "已由 --register-app 写入" in steps
        assert "重启进程后生效" in steps


class TestClientRootResolution:
    """前端仓库根解析优先级：旗标 > XADMIN_CLIENT_DIR 环境变量 > 默认同级 xadmin-client
    （对齐客户端 sync-contract.mjs 的 XADMIN_SERVER_DIR 覆盖口径）。"""

    def test_env_var_used_when_flag_absent(self, workspace, monkeypatch):
        backend, client = workspace
        monkeypatch.setenv("XADMIN_CLIENT_DIR", str(client))
        call_command("generate_crud", "demo.Book", output=str(backend))
        assert (client / "src" / "views" / "demo" / "book" / "index.vue").exists()

    def test_flag_overrides_env_var(self, workspace, monkeypatch, tmp_path):
        backend, client = workspace
        env_client = tmp_path / "env-client"
        env_client.mkdir()
        monkeypatch.setenv("XADMIN_CLIENT_DIR", str(env_client))
        call_command("generate_crud", "demo.Book", output=str(backend), frontend_root=str(client))
        assert (client / "src" / "views" / "demo" / "book" / "index.vue").exists()
        assert not (env_client / "src").exists()

    def test_env_var_missing_dir_degrades_to_notice(self, workspace, monkeypatch, capsys):
        backend, client = workspace
        missing = backend / "no-such-client"
        monkeypatch.setenv("XADMIN_CLIENT_DIR", str(missing))
        call_command("generate_crud", "demo.Book", output=str(backend))
        assert not (client / "src").exists()
        assert "XADMIN_CLIENT_DIR" in capsys.readouterr().out

    def test_env_unset_falls_back_to_sibling_default(self, workspace, monkeypatch, settings):
        """未设环境变量时按同级 xadmin-client 缺省解析（此处指向临时目录，不落真实仓）。"""
        backend, client = workspace
        monkeypatch.delenv("XADMIN_CLIENT_DIR", raising=False)
        monkeypatch.setattr(settings, "PROJECT_DIR", str(backend))
        (backend.parent / "xadmin-client").mkdir()
        call_command("generate_crud", "demo.Book", output=str(backend))
        assert (backend.parent / "xadmin-client" / "src" / "views" / "demo" / "book" / "index.vue").exists()


class TestTemplates:
    """产物模板外部化：模板目录随包定位、加载即填充（防「模板路径写错但产物仍是旧实现」的假绿）。"""

    def test_templates_dir_resolves_beside_package(self):
        from devtools.management.commands._generate_crud import templating

        assert templating.TEMPLATES_DIR.is_dir(), "模板目录缺失（随包分发依赖 Path(__file__).parent/templates）"
        for name in (
            "backend_serializer.tmpl",
            "backend_views.tmpl",
            "backend_urls.tmpl",
            "backend_config.tmpl",
            "client_api.tmpl",
            "client_hook.tmpl",
            "client_page.tmpl",
            "ai_declarations.tmpl",
            "test_skeleton.tmpl",
            "seed_menu_meta.json",
        ):
            assert (templating.TEMPLATES_DIR / name).is_file(), f"缺少模板 {name}"

    def test_render_template_fills_inline_and_blocks(self):
        from devtools.management.commands._generate_crud.templating import render_template

        text = render_template("backend_config.tmpl", {"app_label": "demo"})
        assert 'path("api/demo/", include("demo.urls"))' in text
        assert "[[" not in text  # 占位符全部被填充

    def test_load_json_template_preserves_key_order(self):
        from devtools.management.commands._generate_crud.templating import load_json_template

        fields = load_json_template("seed_menu_meta.json")
        assert list(fields) == [
            "title",
            "icon",
            "r_svg_name",
            "is_show_menu",
            "is_show_parent",
            "is_keepalive",
            "frame_url",
            "frame_loading",
            "transition_enter",
            "transition_leave",
            "is_hidden_tag",
            "fixed_tag",
            "dynamic_level",
        ]


class TestFieldClasses:
    """--field-class：字段声明为专用字段类（GUI 表单同源能力对齐 CLI 旗标）。"""

    def test_color_field_declaration(self, workspace):
        backend, _ = _generate(workspace, "--field-class", "name=ColorField")
        serializer = (backend / "demo" / "serializers.py").read_text(encoding="utf-8")
        assert "from common.core.fields import ColorField" in serializer
        assert 'name = ColorField(label="书籍名称", required=True, max_length=100)' in serializer
        _assert_python_compiles(backend)
        _assert_ruff_clean(backend)

    def test_relation_field_rejected(self, workspace):
        from django.core.management.base import CommandError

        backend, client = workspace
        with pytest.raises(CommandError):
            call_command(
                "generate_crud",
                "demo.Book",
                "--field-class",
                "admin=ColorField",
                output=str(backend),
                frontend_root=str(client),
            )

    def test_unknown_class_rejected(self, workspace):
        from django.core.management.base import CommandError

        backend, client = workspace
        with pytest.raises(CommandError):
            call_command(
                "generate_crud",
                "demo.Book",
                "--field-class",
                "name=NotAField",
                output=str(backend),
                frontend_root=str(client),
            )

    def test_dict_binding_conflict_rejected(self, workspace):
        """字典绑定与专用字段类互斥（同一字段只能有一种显式声明形态）。"""
        from django.core.management.base import CommandError

        backend, client = workspace
        with pytest.raises(CommandError):
            call_command(
                "generate_crud",
                "demo.Book",
                "--dict-field",
                "name=book_tag",
                "--field-class",
                "name=ColorField",
                output=str(backend),
                frontend_root=str(client),
            )

    def test_without_field_class_no_declaration(self, workspace):
        """未声明时产物与历史形态一致（幂等回归保护）。"""
        backend, _ = _generate(workspace)
        serializer = (backend / "demo" / "serializers.py").read_text(encoding="utf-8")
        assert "ColorField" not in serializer


class TestInputGuards:
    """入参守卫：前端目录不得越出前端仓库根，url-prefix 不得含引号/空白。

    前端目录会拼成 ``<client>/src/views/<frontend_dir>`` 落盘（GUI 侧进 zip 条目名），
    含 ``..`` 能把产物写到仓库之外；url-prefix 以内插形态进入生成的 Python / TS 源码。
    """

    @pytest.mark.parametrize("bad", ["../../escaped", "/abs/path", "a/../b", "a//b"])
    def test_unsafe_frontend_dir_rejected(self, workspace, bad):
        from django.core.management.base import CommandError

        backend, client = workspace
        with pytest.raises(CommandError, match="frontend-dir"):
            call_command(
                "generate_crud",
                "demo.Book",
                "--frontend-dir",
                bad,
                "--skip-frontend",
                output=str(backend),
                frontend_root=str(client),
            )
        assert not (client / "escaped").exists()
        assert not (client / "src").exists()

    def test_nested_frontend_dir_allowed(self, workspace):
        backend, client = _generate(workspace, "--frontend-dir", "demo/deep/book")
        assert (client / "src" / "views" / "demo" / "deep" / "book" / "index.vue").exists()

    def test_unsafe_url_prefix_rejected(self, workspace):
        from django.core.management.base import CommandError

        backend, client = workspace
        with pytest.raises(CommandError, match="url-prefix"):
            call_command(
                "generate_crud",
                "demo.Book",
                "--url-prefix",
                'x"); import os; #',
                "--skip-frontend",
                "--skip-menu-seed",
                output=str(backend),
                frontend_root=str(client),
            )

    def test_dict_code_escaped_into_parsable_source(self, workspace):
        """字典 code 直接内插 Python 字符串：引号必须转义，否则产物是坏语法。"""
        backend, _ = _generate(workspace, "--dict-field", 'name=bad"code')
        serializer = (backend / "demo" / "serializers.py").read_text(encoding="utf-8")
        assert "dict_code='bad\"code'" in serializer
        compile(serializer, "serializers.py", "exec")
        _assert_ruff_clean(backend)


class TestSeedManifestGuard:
    """种子清单损坏时必须报可定位的 CommandError，而不是裸 JSONDecodeError 堆栈。"""

    def test_corrupted_manifest_reports_command_error(self, workspace):
        from django.core.management.base import CommandError

        backend, client = workspace
        seed_dir = backend / "demo" / "seeds"
        seed_dir.mkdir(parents=True)
        (seed_dir / "manifest.json").write_text("{ broken", encoding="utf-8")
        with pytest.raises(CommandError, match="种子清单"):
            call_command(
                "generate_crud",
                "demo.Book",
                "--skip-frontend",
                output=str(backend),
                frontend_root=str(client),
            )


class TestTableFieldFallback:
    """表格列兜底：数值 / 日期等标量必须能入列（否则只有主键的空表头）。"""

    @staticmethod
    def _model(*pairs):
        fields = []
        for name, field in pairs:
            field.set_attributes_from_name(name)
            fields.append(field)

        class _Meta:
            many_to_many = ()

        meta = _Meta()
        meta.fields = fields

        class _Model:
            _meta = meta

        return _Model()

    def test_numeric_and_datetime_fields_in_table(self):
        from django.db import models

        from devtools.management.commands._generate_crud.field_plan import FieldPlanMixin

        model = self._model(
            ("price", models.FloatField(verbose_name="售价")),
            ("on_shelf_time", models.DateTimeField(verbose_name="上架时间")),
        )
        assert FieldPlanMixin._table_fields(model) == ["pk", "price", "on_shelf_time"]

    def test_long_text_json_and_file_stay_out_of_table(self):
        from django.db import models

        from devtools.management.commands._generate_crud.field_plan import FieldPlanMixin

        model = self._model(
            ("introduction", models.TextField(verbose_name="简介")),
            ("extra", models.JSONField(verbose_name="扩展")),
            ("attachment", models.FileField(verbose_name="附件")),
            ("remark", models.CharField(verbose_name="备注", max_length=255)),
        )
        assert FieldPlanMixin._table_fields(model) == ["pk"]


class TestAnalysisMixinSurface:
    """mix 拆分守护：前端产物与后续提示迁到 frontend_artifacts 后，调用面不变。"""

    #: 拆分后仍须能按 ``AnalysisMixin.<name>`` 访问（CLI 入口与 GUI 侧按该路径调用）
    MOVED = ("_frontend_artifacts", "_default_client_root", "_next_steps", "_print_next_steps")

    def test_moved_methods_reachable_from_analysis_mixin(self):
        from devtools.management.commands._generate_crud.analysis import AnalysisMixin
        from devtools.management.commands._generate_crud.frontend_artifacts import FrontendArtifactsMixin

        for name in self.MOVED:
            assert getattr(AnalysisMixin, name) is getattr(FrontendArtifactsMixin, name)

    def test_analysis_mixin_keeps_field_plan_and_seed_ingest(self):
        from devtools.management.commands._generate_crud.analysis import AnalysisMixin
        from devtools.management.commands._generate_crud.field_plan import FieldPlanMixin
        from devtools.management.commands._generate_crud.seed_ingest import SeedIngestMixin

        assert issubclass(AnalysisMixin, FieldPlanMixin)
        assert issubclass(AnalysisMixin, SeedIngestMixin)

    def test_command_still_composes_all_mixins(self):
        from devtools.management.commands._generate_crud import Command
        from devtools.management.commands._generate_crud.frontend_artifacts import FrontendArtifactsMixin

        assert issubclass(Command, FrontendArtifactsMixin)
        for name in self.MOVED:
            assert callable(getattr(Command, name))


class TestDefaultLayout:
    """未显式 --output 时的默认落点：6.0 包内应用按实际 app 目录 / 插件布局生成。"""

    def test_package_app_default_backend_path(self, tmp_path, capsys):
        client = tmp_path / "client"
        client.mkdir()
        call_command("generate_crud", "demo.Book", "--dry-run", frontend_root=str(client))
        output = capsys.readouterr().out
        server_root = Path(settings.PROJECT_DIR)
        assert str(server_root / "packages/xadmin-demo/demo/serializers/book.py") in output
        assert str(client / "src/views/demo/book/index.vue") in output

    def test_underscore_app_label_and_auto_plugin_layout(self, tmp_path, capsys):
        pytest.importorskip("plugin_market")
        client = tmp_path / "client"
        client.mkdir()
        call_command("generate_crud", "plugin_market.PluginMarketSource", "--dry-run", frontend_root=str(client))
        output = capsys.readouterr().out
        server_root = Path(settings.PROJECT_DIR)
        # 下划线 app_label 默认组件名归一为 CamelCase（不再是 Plugin_Market...）
        assert "PluginMarketPluginMarketSource" in output
        assert "Plugin_Market" not in output
        # 自动识别插件布局：后端进插件包、前端进 src/extensions、菜单 component 带 extensions 前缀
        assert str(server_root / "packages/xadmin-market/plugin_market/serializers.py") in output
        assert str(client / "src/extensions/plugin_market/plugin_market_source/index.vue") in output
        assert "extensions/plugin_market/plugin_market_source/index" in output

    def test_explicit_output_keeps_legacy_host_layout(self, tmp_path, capsys):
        client = tmp_path / "client"
        client.mkdir()
        backend = tmp_path / "server"
        backend.mkdir()
        pytest.importorskip("plugin_market")
        call_command(
            "generate_crud",
            "plugin_market.PluginMarketSource",
            "--dry-run",
            output=str(backend),
            frontend_root=str(client),
        )
        output = capsys.readouterr().out
        assert str(backend / "plugin_market" / "serializers.py") in output
        assert str(client / "src/views/plugin_market/plugin_market_source/index.vue") in output
        assert not (backend / "plugin_market").exists()
        assert not (client / "src").exists()

    def test_auto_plugin_rejects_register_app(self, tmp_path):
        pytest.importorskip("plugin_market")
        client = tmp_path / "client"
        client.mkdir()
        with pytest.raises(Exception) as exc:
            call_command(
                "generate_crud",
                "plugin_market.PluginMarketSource",
                "--dry-run",
                register_app=True,
                frontend_root=str(client),
            )
        assert "--register-app" in str(exc.value) and "插件" in str(exc.value)
