# -*- coding:utf-8 -*-
"""代码生成器 GUI 端点守护测试（适配层 devtools/services/codegen/gui.py）。

覆盖：模型清单过滤（仓库内 / 非抽象）、字段计划回显、字段覆盖收敛、
产物预览（不落盘）、zip 下载。
"""

import ast
import io
import zipfile

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from devtools.services.codegen import gui as codegen_gui
from system.views.admin.codegen import SystemCodeGenViewSet

pytestmark = pytest.mark.django_db

pytest.importorskip("demo", reason="demo app 未启用时跳过（模块裁剪环境）")


def _view(action):
    return SystemCodeGenViewSet.as_view({"get": action, "post": action})


def _get(user, action, params=None):
    factory = APIRequestFactory()
    request = factory.get(f"/api/system/codegen/{action}", params or {})
    force_authenticate(request, user=user)
    return _view(action)(request)


def _post(user, action, payload):
    factory = APIRequestFactory()
    request = factory.post(f"/api/system/codegen/{action}", payload, format="json")
    force_authenticate(request, user=user)
    return _view(action)(request)


class TestModels:
    def test_lists_repo_models_with_demo_book(self, superuser):
        response = _get(superuser, "models")
        assert response.status_code == 200
        labels = [row["label"] for row in response.data["data"]]
        assert "demo.Book" in labels
        # django.contrib 不在生成面
        assert not any(label.startswith("auth.") for label in labels)

    def test_model_fields_returns_plan_and_defaults(self, superuser):
        response = _get(superuser, "model_fields", {"label": "demo.Book"})
        assert response.status_code == 200
        data = response.data["data"]
        assert data["label"] == "demo.Book"
        assert data["defaults"]["component"] == "DemoBook"
        names = [field["name"] for field in data["fields"]]
        assert "pk" in names and "name" in names

    def test_model_fields_unknown_model_rejected(self, superuser):
        response = _get(superuser, "model_fields", {"label": "nope.Missing"})
        assert response.data["code"] == 1001


class TestPreview:
    def test_preview_artifacts_without_disk_write(self, superuser, tmp_path, monkeypatch):
        # 落盘探针：预览路径不得触发任何文件写入（仅允许读取既有文件做合并语义）
        watched = tmp_path / "canary.txt"
        watched.write_text("untouched", encoding="utf-8")
        monkeypatch.setattr(
            "pathlib.Path.write_text",
            lambda self, *a, **k: (_ for _ in ()).throw(AssertionError("preview must not write")),
        )
        response = _post(superuser, "preview", {"model": "demo.Book"})
        assert response.status_code == 200
        artifacts = response.data["data"]
        labels = [row["label"] for row in artifacts]
        assert "序列化器" in labels and "视图" in labels and any(label.startswith("菜单种子") for label in labels)
        assert "后续步骤" in labels  # zip 附带 NEXT_STEPS.md，预览同步可见
        # 前端按结构化 kind 识别 MD 产物（不按中文 label 匹配），契约字段缺失会回退到字符串暗耦合
        assert "next-steps" in [row.get("kind") for row in artifacts]
        paths = [row["path"] for row in artifacts]
        assert any(path.startswith("xadmin-server/packages/xadmin-demo/demo/") for path in paths)
        assert any(path.startswith("xadmin-client/src/views/demo/") for path in paths)
        assert any(path == "NEXT_STEPS.md" for path in paths)
        assert watched.read_text(encoding="utf-8") == "untouched"


def _serializer(artifacts):
    return next(row for row in artifacts if row["label"] == "序列化器")["content"]


class TestPluginMode:
    """插件包内模型：自动按插件布局生成（包内后端 + src/extensions/<frontend>）。"""

    def test_plugin_model_plan_defaults_and_marker(self, superuser):
        pytest.importorskip("plugin_market")
        response = _get(superuser, "model_fields", {"label": "plugin_market.PluginMarketSource"})
        assert response.status_code == 200
        data = response.data["data"]
        # 下划线 app_label 推导的组件名仍须满足 [A-Za-z][A-Za-z0-9]* 约定
        assert data["defaults"]["component"] == "PluginMarketPluginMarketSource"
        assert data["defaults"]["frontend_dir"] == "plugin_market/plugin_market_source"
        assert data["plugin"]["id"] == "plugin_market"
        assert data["plugin"]["frontend"] == "plugin_market"

    def test_plugin_model_preview_targets_plugin_package_and_extensions(self, superuser):
        pytest.importorskip("plugin_market")
        response = _post(superuser, "preview", {"model": "plugin_market.PluginMarketSource"})
        assert response.status_code == 200
        artifacts = response.data["data"]
        paths = [row["path"] for row in artifacts]
        assert any(path.startswith("xadmin-server/packages/xadmin-market/plugin_market/") for path in paths)
        assert any(path.startswith("xadmin-client/src/extensions/plugin_market/") for path in paths)
        assert not any(path.startswith("xadmin-server/plugin_market/") for path in paths)
        assert not any(path.startswith("xadmin-client/src/views/plugin_market/") for path in paths)
        menu = next(row for row in artifacts if row["path"].endswith("plugin_market/seeds/menu.json"))
        assert "extensions/plugin_market/plugin_market_source/index" in menu["content"]
        next_steps = next(row for row in artifacts if row["path"] == "NEXT_STEPS.md")
        assert "插件装配" in next_steps["content"]

    def test_host_model_without_plugin_marker(self, superuser):
        data = _get(superuser, "model_fields", {"label": "demo.Book"}).data["data"]
        assert data["plugin"] == {"id": "", "name": "", "frontend": ""}


class TestModelPlan:
    def test_plan_has_field_flags_and_dict_types(self, superuser):
        data = _get(superuser, "model_fields", {"label": "demo.Book"}).data["data"]
        fields = {field["name"]: field for field in data["fields"]}
        # 关联字段带默认 input_type（admin 为 User 外键 → api-search-user）
        assert fields["admin"]["is_relation"] is True
        assert fields["admin"]["default_input_type"] == "api-search-user"
        # 文本字段可 icontains 自定义过滤；choices 字段有标记
        assert fields["name"]["can_filter_custom"] is True
        assert fields["category"]["has_choices"] is True
        # 可绑定字典类型清单随计划返回（数据库可用时不为空也不断言内容）
        assert isinstance(data["dict_types"], list)


class TestFieldOverrides:
    """字段级自定义：label / required / read_only / input_type / 字典 / 开关 / 排序。"""

    def test_label_and_required_written_to_extra_kwargs(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "name", "label": "书名", "required": True}],
        }
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        assert '"name": {' in serializer
        assert '"label": "书名"' in serializer
        assert '"required": True' in serializer

    def test_read_only_clears_required(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "name", "read_only": True, "required": True}],
        }
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        block = serializer.split('"name": {', 1)[1].split("},", 1)[0]
        assert '"read_only": True' in block
        assert '"required"' not in block

    def test_include_false_excludes_and_reorders(self, superuser):
        payload = {
            "model": "demo.Book",
            # isbn 在引擎序中位于 name 之后：显式调换顺序并排除 author
            "fields": [
                {"name": "isbn"},
                {"name": "name"},
                {"name": "author", "include": False},
            ],
        }
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        assert '"author"' not in serializer
        assert serializer.index('"isbn"') < serializer.index('"name"')

    def test_in_table_override_adds_engine_excluded_field(self, superuser):
        # publisher 是短文本（默认在表格列）；isbn max_length=20 也在候选面，
        # 选用长文本不会出现 —— 这里把默认不在表格列的 admin2 置顶并保持入列
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "admin2", "in_table": True}],
        }
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        table_block = serializer.split("table_fields = [", 1)[1].split("]", 1)[0]
        assert '"admin2"' in table_block

    def test_in_table_false_removes_from_table(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "name", "in_table": False}],
        }
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        table_block = serializer.split("table_fields = [", 1)[1].split("]", 1)[0]
        assert '"name"' not in table_block
        # 但字段仍保留在序列化器字段面
        assert '"name"' in serializer

    def test_in_search_false_removes_from_filterset(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "name", "in_search": False}],
        }
        views = next(row for row in _post(superuser, "preview", payload).data["data"] if row["label"] == "视图")
        assert "name = filters.CharFilter" not in views["content"]
        assert '"name"' not in views["content"].split("fields = [", 1)[1].split("]", 1)[0]

    def test_input_type_override_on_relation(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "admin", "input_type": "object_related_field"}],
        }
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        block = serializer.split('"admin": {', 1)[1].split("},", 1)[0]
        assert '"input_type": "object_related_field"' in block

    def test_input_type_on_non_relation_rejected(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "name", "input_type": "api-search-user"}],
        }
        response = _post(superuser, "preview", payload)
        assert response.data["code"] == 1001
        assert "关联字段" in response.data["detail"]

    def test_input_type_outside_vocabulary_rejected(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "admin", "input_type": "not-a-type"}],
        }
        response = _post(superuser, "preview", payload)
        assert response.data["code"] == 1001
        assert "not-a-type" in response.data["detail"]

    def test_toggle_only_field_adds_no_empty_extra_kwargs(self, superuser):
        """只切表格列的字段不该在 extra_kwargs 留下空 dict（空 {} 渲染成多行，过不了 ruff format）。"""
        payload = {"model": "demo.Book", "fields": [{"name": "isbn", "in_table": True}]}
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        assert '"isbn"' not in serializer.split("extra_kwargs = {", 1)[1]
        ast.parse(serializer)

    def test_label_with_quote_keeps_source_parsable(self, superuser):
        """label 来自表单输入：引号必须转义，否则产物是坏语法（也可能被注入代码）。"""
        payload = {"model": "demo.Book", "fields": [{"name": "name", "label": '书名"精选'}]}
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        assert "'书名\"精选'" in serializer  # 引号转义后仍是合法字面量（ruff format 口径）
        ast.parse(serializer)

    def test_frontend_dir_traversal_rejected(self, superuser):
        """前端目录进 zip 条目名：含 .. 的路径必须拒绝（解压端 zip-slip 面）。"""
        response = _post(superuser, "preview", {"model": "demo.Book", "frontend_dir": "../../escaped"})
        assert response.data["code"] == 1001
        assert "frontend-dir" in response.data["detail"]


class TestDictBinding:
    """字典绑定：DictChoiceField 显式声明；code 存在性与字段类型硬校验。"""

    @staticmethod
    def _create_dict(code):
        from system.models.dict import DataDict

        return DataDict.objects.create(code=code, label="测试字典")

    def test_bind_dict_generates_declaration(self, superuser):
        self._create_dict("book_category")
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "category", "dict_code": "book_category"}],
        }
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        assert "from common.core.fields_dict import DictChoiceField" in serializer
        assert 'category = DictChoiceField(dict_code="book_category", value_cast=int)' in serializer

    def test_unknown_dict_code_rejected(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "name", "dict_code": "no_such_dict"}],
        }
        response = _post(superuser, "preview", payload)
        assert response.data["code"] == 1001
        assert "no_such_dict" in response.data["detail"]

    def test_dict_on_relation_rejected(self, superuser):
        self._create_dict("user_kind")
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "admin", "dict_code": "user_kind"}],
        }
        response = _post(superuser, "preview", payload)
        assert response.data["code"] == 1001
        assert "非关联字段" in response.data["detail"]

    def test_excluded_field_skips_dict_check(self, superuser):
        """排除字段的其他配置一律忽略：绑了字典也因排除而不校验、不生效。"""
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "category", "include": False, "dict_code": "no_such_dict"}],
        }
        response = _post(superuser, "preview", payload)
        assert response.status_code == 200


class TestFieldClass:
    """专用字段类：显式声明生成 + 非关联字段约束。"""

    def test_plan_exposes_field_class_options(self, superuser):
        data = _get(superuser, "model_fields", {"label": "demo.Book"}).data["data"]
        fields = {field["name"]: field for field in data["fields"]}
        assert fields["name"]["can_field_class"] is True
        assert "PhoneField" in fields["name"]["field_class_options"]
        assert fields["admin"]["can_field_class"] is False

    def test_field_class_generates_declaration(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "isbn", "field_class": "PhoneField"}],
        }
        serializer = _serializer(_post(superuser, "preview", payload).data["data"])
        assert "from common.core.fields import PhoneField" in serializer
        assert "isbn = PhoneField(" in serializer
        # 显式声明字段不能同时留在 extra_kwargs（DRF 会断言失败）
        assert '"isbn"' not in serializer.split("extra_kwargs = {", 1)[1]
        # 生成物必须是可编译的 Python（防止声明片段拼接坏语法）
        ast.parse(serializer)

    def test_field_class_on_relation_rejected(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "admin", "field_class": "PhoneField"}],
        }
        response = _post(superuser, "preview", payload)
        assert response.data["code"] == 1001
        assert "非关联字段" in response.data["detail"]

    def test_unknown_field_class_rejected(self, superuser):
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "name", "field_class": "MagicField"}],
        }
        response = _post(superuser, "preview", payload)
        assert response.data["code"] == 1001
        assert "MagicField" in response.data["detail"]


class TestWithTestsOption:
    def test_with_tests_includes_skeleton(self, superuser):
        response = _post(superuser, "preview", {"model": "demo.Book", "with_tests": True})
        labels = [row["label"] for row in response.data["data"]]
        assert "测试骨架" in labels


class TestAdvancedOptions:
    """GUI 高级选项：菜单标题 / 排序覆盖 / AI 声明与前端产物开关。"""

    def test_menu_title_overrides_seed(self, superuser):
        response = _post(superuser, "preview", {"model": "demo.Book", "menu_title": "书籍管理"})
        seed = next(row for row in response.data["data"] if row["label"].startswith("菜单种子"))
        assert '"title": "menus.DemoBook"' in seed["content"]
        assert '"title": "书籍管理-list"' in seed["content"]

    def test_ordering_override_in_views(self, superuser):
        response = _post(superuser, "preview", {"model": "demo.Book", "ordering": "isbn"})
        views = next(row for row in response.data["data"] if row["label"] == "视图")
        assert 'ordering = ["isbn"]' in views["content"]

    def test_invalid_ordering_rejected(self, superuser):
        response = _post(superuser, "preview", {"model": "demo.Book", "ordering": "bad name!"})
        assert response.data["code"] == 1001
        assert "ordering" in response.data["detail"]

    def test_skip_ai_omits_declaration(self, superuser):
        response = _post(superuser, "preview", {"model": "demo.Book", "skip_ai": True})
        labels = [row["label"] for row in response.data["data"]]
        assert "AI 动作声明" not in labels

    def test_skip_frontend_omits_client_paths(self, superuser):
        response = _post(superuser, "preview", {"model": "demo.Book", "skip_frontend": True})
        paths = [row["path"] for row in response.data["data"]]
        assert not any(path.startswith("xadmin-client/") for path in paths)

    def test_default_keeps_ai_and_frontend(self, superuser):
        """不传 skip_* 时两个产物都生成（缺省开关与页面默认勾选一致）。"""
        response = _post(superuser, "preview", {"model": "demo.Book"})
        artifacts = response.data["data"]
        labels = [row["label"] for row in artifacts]
        paths = [row["path"] for row in artifacts]
        assert "AI 动作声明" in labels
        assert any(path.startswith("xadmin-client/") for path in paths)

    def test_skip_flags_apply_to_batch_download(self, superuser):
        """批量打包路径同样消费 skip_* 契约（开关对多模型一次下载生效）。"""
        response = _post(
            superuser,
            "download",
            {"models": ["demo.Book"], "skip_frontend": True, "skip_ai": True},
        )
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
        assert not any(name.startswith("xadmin-client/") for name in names)
        assert not any(name.endswith("ai_declarations.py") for name in names)


class TestDownload:
    def test_zip_contains_artifacts_at_repo_paths(self, superuser):
        response = _post(superuser, "download", {"model": "demo.Book"})
        assert response.status_code == 200
        assert response["Content-Type"] == "application/zip"
        assert "attachment" in response["Content-Disposition"]
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
        assert any(name.startswith("xadmin-server/packages/xadmin-demo/demo/") for name in names)
        assert any(name.startswith("xadmin-client/src/views/demo/") for name in names)
        assert any(name.endswith("demo/seeds/menu.json") for name in names)

    def test_zip_skips_notice_artifacts(self, superuser, monkeypatch):
        def _fake_build(payload):
            return [
                {"label": "视图", "path": "xadmin-server/demo/views.py", "content": "x", "mode": "create", "key": "k"},
                {"label": "前端页面", "path": "", "content": "", "mode": "notice", "key": "f", "notice": "n"},
            ]

        monkeypatch.setattr(codegen_gui, "build_artifacts", _fake_build)
        response = _post(superuser, "download", {"model": "demo.Book"})
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert archive.namelist() == ["xadmin-server/demo/views.py"]

    def test_zip_contains_next_steps_markdown(self, superuser):
        response = _post(superuser, "download", {"model": "demo.Book"})
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            content = archive.read("NEXT_STEPS.md").decode("utf-8")
        assert "demo.Book（" in content
        assert "python manage.py loaddata" in content
        assert "demo/seeds/menu.json" in content
        assert "python manage.py doctor" in content
        # 下载包解压与落地指引（GUI 不落盘，zip 按工作区根的 xadmin-server / xadmin-client 相对路径放置）
        assert "解压到工作区根" in content
        assert "xadmin-server/" in content and "xadmin-client/" in content


class TestAiDraft:
    """AI 字段草案端点：服务层打桩（LLM 不真连），验门禁与透传契约。"""

    def test_missing_description_rejected(self, superuser):
        response = _post(superuser, "ai_draft", {"model": "demo.Book"})
        assert response.data["code"] == 1001

    def test_disabled_returns_readable_error(self, superuser, monkeypatch):
        from devtools.services.codegen import ai_draft as codegen_ai_draft

        def _boom(user, label, description):
            raise codegen_gui.CodegenError("AI field draft is disabled")

        monkeypatch.setattr(codegen_ai_draft, "generate_ai_draft", _boom)
        response = _post(superuser, "ai_draft", {"model": "demo.Book", "description": "书籍页"})
        assert response.data["code"] == 1001
        assert "disabled" in response.data["detail"]

    def test_draft_result_passthrough(self, superuser, monkeypatch):
        from devtools.services.codegen import ai_draft as codegen_ai_draft

        def _fake(user, label, description):
            return {
                "model": label,
                "summary": "草案就绪",
                "warnings": ["status: unknown dict code x dropped"],
                "fields": [{"name": "name", "label": "书名", "required": True}],
            }

        monkeypatch.setattr(codegen_ai_draft, "generate_ai_draft", _fake)
        response = _post(superuser, "ai_draft", {"model": "demo.Book", "description": "书籍页"})
        assert response.status_code == 200
        data = response.data["data"]
        assert data["model"] == "demo.Book"
        assert data["fields"][0]["label"] == "书名"
        assert len(data["warnings"]) == 1


class TestBatchDownload:
    """批量多模型打包：共享选项 + 逐模型默认字段计划 + 合并 NEXT_STEPS.md。"""

    def test_zip_covers_multiple_models(self, superuser):
        response = _post(superuser, "download", {"models": ["demo.Book", "system.DataDict"]})
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
            next_steps = archive.read("NEXT_STEPS.md").decode("utf-8")
        assert any("demo/" in name for name in names)
        assert any("system/" in name for name in names)
        assert names.count("NEXT_STEPS.md") == 1
        assert "demo.Book（" in next_steps and "system.DataDict（" in next_steps

    def test_duplicate_paths_keep_first_with_notice(self, superuser):
        from pathlib import Path

        artifacts = [
            {"label": "路由", "path": Path("a/urls.py"), "content": "one", "mode": "urls", "key": "u1"},
            {"label": "路由", "path": Path("a/urls.py"), "content": "two", "mode": "urls", "key": "u2"},
            {"label": "路由", "path": Path("a/urls.py"), "content": "one", "mode": "urls", "key": "u3"},
        ]
        deduped = codegen_gui._dedupe_artifacts(artifacts)
        notices = [row for row in deduped if row.get("mode") == "notice"]
        assert len(notices) == 1
        assert "a/urls.py" in notices[0]["notice"]

    def test_unknown_model_in_batch_rejected(self, superuser):
        response = _post(superuser, "download", {"models": ["demo.Book", "nope.Missing"]})
        assert response.data["code"] == 1001

    def test_batch_over_limit_rejected(self, superuser):
        """批量打包模型数超上限：同步逐模型渲染数千文件会阻塞请求，须可读拒绝（不打 zip）。"""
        models = ["demo.Book"] * (codegen_gui.MAX_BATCH_MODELS + 1)
        response = _post(superuser, "download", {"models": models})
        assert response.status_code == 400, response.data
        assert str(codegen_gui.MAX_BATCH_MODELS) in str(response.data)

    def test_batch_at_limit_allowed(self, superuser, monkeypatch):
        """边界内（=上限）正常打包。"""
        monkeypatch.setattr(codegen_gui, "MAX_BATCH_MODELS", 2)
        response = _post(superuser, "download", {"models": ["demo.Book", "system.DataDict"]})
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert "NEXT_STEPS.md" in archive.namelist()


class TestSameSourceAsCli:
    """同源守护（模板单一事实源）：GUI 预览与 CLI 引擎管线产物一致。

    口径分两层：①零覆盖基线（GUI 不带 fields / CLI 不带旗标）字段序恒等，
    全部产物逐字符断言——守护模板与 options 组装不漂移；②专用字段类推导
    同源——GUI 表单与 CLI --field-class 生成同一声明行（GUI 的表单序重排是
    其特性，不断言全文件逐字符）。
    """

    def test_baseline_artifacts_match_cli_pipeline(self, superuser):
        from pathlib import Path

        engine = codegen_gui._engine()
        _, gui_artifacts, _ = codegen_gui._prepare(engine, {"model": "demo.Book"})
        gui_by_name = {Path(row["path"]).name: row["content"] for row in gui_artifacts if row.get("content")}

        options = codegen_gui._base_options({})
        ctx = engine._build_context(engine._resolve_model("demo.Book"), options)
        cli_artifacts = engine._collect_artifacts(ctx, options)
        cli_by_name = {Path(row["path"]).name: row["content"] for row in cli_artifacts if row.get("content")}
        assert set(gui_by_name) == set(cli_by_name)
        for key in sorted(gui_by_name):
            assert gui_by_name[key] == cli_by_name[key], key

    def test_field_class_declaration_matches_cli_flag(self, superuser):
        from devtools.management.commands._generate_crud.analysis import apply_field_classes

        engine = codegen_gui._engine()
        payload = {
            "model": "demo.Book",
            "fields": [{"name": "name", "field_class": "ColorField"}],
        }
        _, gui_artifacts, _ = codegen_gui._prepare(engine, payload)
        gui_serializer = _serializer(gui_artifacts)

        options = codegen_gui._base_options({})
        ctx = engine._build_context(engine._resolve_model("demo.Book"), options)
        apply_field_classes(ctx, ["name=ColorField"])
        cli_serializer = _serializer(engine._collect_artifacts(ctx, options))

        def declaration_lines(text):
            return [line for line in text.splitlines() if "ColorField" in line and "import" not in line]

        # 同一声明行（label/required/max_length 由引擎单一推导，两侧共用）
        assert declaration_lines(gui_serializer) == declaration_lines(cli_serializer)
        assert declaration_lines(gui_serializer) == [
            '    name = ColorField(label="书籍名称", required=True, max_length=100)'
        ]
