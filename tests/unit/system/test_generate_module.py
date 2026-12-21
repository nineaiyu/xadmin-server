# -*- coding: utf-8 -*-
"""`manage.py generate_module` 与「app 侧模块声明」扩展点测试。"""

import json
import types
from io import StringIO

import pytest
from django.apps import apps as django_apps
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError

from common.core import modules
from common.core.modules import all_module_specs, module_index
from common.core.package import Problem, load_package_manifest, validate_package_manifest


@pytest.fixture
def demo_app(tmp_path, monkeypatch):
    """把已安装的 demo app 指向临时目录，避免脚手架测试写进仓库。"""

    stub = types.SimpleNamespace(name="demo", label="demo", verbose_name="演示应用", path=str(tmp_path))
    real_get_app_config = django_apps.get_app_config
    monkeypatch.setitem(django_apps.app_configs, "demo", stub)
    # 其他 app 回退真实注册表（--check 等全库校验会查任意 app）
    monkeypatch.setattr(
        django_apps, "get_app_config", lambda label: stub if label == "demo" else real_get_app_config(label)
    )
    return tmp_path


def run_generate(*args):
    out = StringIO()
    call_command("generate_module", *args, stdout=out)
    return out.getvalue()


class TestGenerateModuleCommand:
    def test_generates_valid_manifest(self, demo_app):
        output = run_generate(
            "my_biz", "--app", "demo", "--label", "自有业务", "--menu", "Chat", "--route", "^/api/demo/"
        )
        target = demo_app / "xadmin.json"
        assert target.exists()
        assert not (demo_app / "modules.py").exists()  # 默认不再写 legacy modules.py
        payload = json.loads(target.read_text(encoding="utf-8"))
        assert payload["schemaVersion"] == 2
        assert payload["id"] == "demo"
        assert payload["name"] == "演示应用"
        assert payload["version"] == "0.1.0"
        assert payload["kind"] == "third-party"
        assert payload["modules"] == [
            {
                "id": "my_biz",
                "name": "自有业务",
                "level": "optional",
                "routes": ["^/api/demo/"],
                "menus": ["Chat"],
            }
        ]
        # 生成物必须能被统一清单解析器加载并通过字段校验
        manifest = load_package_manifest(target)
        assert [item.id for item in manifest.modules] == ["my_biz"]
        assert validate_package_manifest(manifest) == []
        assert "management.py modules" not in output  # 提示文案不含拼写错误
        assert "python manage.py xadmin module list" in output
        assert "xadmin module enable/disable" in output

    def test_invalid_written_manifest_fails_command(self, demo_app, monkeypatch):
        """写完清单后立即做与 xadmin package validate 同源的校验，有问题非零退出。"""

        monkeypatch.setattr(
            "system.management.commands.generate_module.validate_package_manifest",
            lambda manifest: [Problem(code="XADM-PKG-103", message="bad module")],
        )
        with pytest.raises(CommandError, match="清单校验失败.*bad module"):
            run_generate("my_biz", "--app", "demo")

    def test_multi_menu_and_permission_options(self, demo_app):
        run_generate(
            "my_biz",
            "--app",
            "demo",
            "--menu",
            "Chat",
            "--menu",
            "AiAssistant",
            "--permission",
            "api/ai/",
        )
        module = json.loads((demo_app / "xadmin.json").read_text(encoding="utf-8"))["modules"][0]
        assert module["menus"] == ["Chat", "AiAssistant"]
        assert module["permissions"] == ["api/ai/"]

    def test_unknown_menu_warns(self, demo_app):
        output = run_generate("my_biz", "--app", "demo", "--menu", "NotExistMenu")
        assert "不在内置模块清单中" in output

    def test_duplicate_module_id_rejected(self, demo_app):
        with pytest.raises(CommandError, match="模块 id 已存在"):
            run_generate("chat", "--app", "demo")

    def test_unknown_app_rejected(self, demo_app):
        with pytest.raises(CommandError, match="未安装的 app"):
            run_generate("my_biz", "--app", "not_installed")

    def test_existing_manifest_requires_force_for_same_module(self, demo_app):
        run_generate("my_biz", "--app", "demo")
        with pytest.raises(CommandError, match="已存在"):
            run_generate("my_biz", "--app", "demo")
        run_generate("my_biz", "--app", "demo", "--force")  # 覆盖同名模块成功
        modules = json.loads((demo_app / "xadmin.json").read_text(encoding="utf-8"))["modules"]
        assert [item["id"] for item in modules] == ["my_biz"]

    def test_merges_into_existing_manifest_without_losing_fields(self, demo_app):
        existing = {
            "schemaVersion": 2,
            "id": "demo",
            "name": "演示应用",
            "version": "1.2.3",
            "kind": "third-party",
            "description": "手写字段",
            "modules": [{"id": "existing_biz", "name": "已有模块", "level": "standard"}],
        }
        (demo_app / "xadmin.json").write_text(json.dumps(existing, ensure_ascii=False), encoding="utf-8")

        output = run_generate("my_biz", "--app", "demo", "--menu", "Chat")
        payload = json.loads((demo_app / "xadmin.json").read_text(encoding="utf-8"))
        assert payload["version"] == "1.2.3"
        assert payload["description"] == "手写字段"
        assert [item["id"] for item in payload["modules"]] == ["existing_biz", "my_biz"]
        assert "已更新" in output

        # --force 只覆盖同名条目，其他模块与清单字段保留
        run_generate("my_biz", "--app", "demo", "--label", "改名", "--force")
        payload = json.loads((demo_app / "xadmin.json").read_text(encoding="utf-8"))
        modules = {item["id"]: item for item in payload["modules"]}
        assert set(modules) == {"existing_biz", "my_biz"}
        assert modules["my_biz"]["name"] == "改名"
        assert payload["version"] == "1.2.3"

    def test_invalid_existing_manifest_rejected(self, demo_app):
        (demo_app / "xadmin.json").write_text("{broken", encoding="utf-8")
        with pytest.raises(CommandError, match="无法解析"):
            run_generate("my_biz", "--app", "demo")


class TestSeedSkeleton:
    """--with-seeds：种子四件套 + ai_declarations 骨架与回写串联。"""

    SEED_FILES = (
        "seeds/manifest.json",
        "seeds/menumeta.json",
        "seeds/menu.json",
        "seeds/fieldpermission.json",
        "seeds/modellabelfield.json",
        "ai_declarations.py",
    )

    def test_with_seeds_generates_containers(self, demo_app):
        output = run_generate(
            "my_biz",
            "--app",
            "demo",
            "--label",
            "自有业务",
            "--menu",
            "MyBizPage",
            "--route",
            "^/api/demo/",
            "--with-seeds",
        )
        for rel in self.SEED_FILES:
            assert (demo_app / rel).exists(), rel
        manifest = json.loads((demo_app / "seeds/manifest.json").read_text(encoding="utf-8"))
        assert manifest["app"] == "demo"
        assert manifest["url_prefixes"] == ["api/demo/"]
        assert {item["name"] for item in manifest["files"]} == {
            "menumeta.json",
            "menu.json",
            "fieldpermission.json",
            "modellabelfield.json",
        }
        menu = json.loads((demo_app / "seeds/menu.json").read_text(encoding="utf-8"))
        assert [row["fields"]["name"] for row in menu] == ["MyBizPage"]
        row = menu[0]["fields"]
        assert row["parent"] is None and row["menu_type"] == 1
        meta = json.loads((demo_app / "seeds/menumeta.json").read_text(encoding="utf-8"))
        assert row["meta"] == meta[0]["pk"]  # 页面根 → meta 跨文件引用可解析
        assert meta[0]["fields"]["title"] == "自有业务"
        # 回写指引随骨架一并输出
        assert "sync_menu_permissions --update-seed --default-parent MyBizPage" in output

    def test_seed_pk_is_deterministic(self, demo_app):
        from system.services.module_scaffold import seed_pk

        # 与 xadmin-client/scripts/gen-module.mjs 同算法 / 同命名空间向量
        assert seed_pk("system.menu", "crm", "CrmCustomer") == "ef08df14-8aed-59f0-899b-8c20c34e907b"
        assert seed_pk("system.menumeta", "crm", "CrmCustomer") == "bb406507-cd93-5153-9593-17415e53586e"
        run_generate("my_biz", "--app", "demo", "--menu", "MyBizPage", "--with-seeds")
        menu = json.loads((demo_app / "seeds/menu.json").read_text(encoding="utf-8"))
        assert menu[0]["pk"] == seed_pk("system.menu", "demo", "MyBizPage")
        run_generate("my_biz", "--app", "demo", "--menu", "MyBizPage", "--with-seeds", "--force")
        again = json.loads((demo_app / "seeds/menu.json").read_text(encoding="utf-8"))
        assert again[0]["pk"] == menu[0]["pk"]  # 重复生成幂等，无主键漂移

    def test_existing_seed_files_not_overwritten(self, demo_app):
        run_generate("my_biz", "--app", "demo", "--menu", "MyBizPage", "--with-seeds")
        hand_written = '[\n {"model": "system.menu", "pk": "hand-written"}\n]\n'
        (demo_app / "seeds/menu.json").write_text(hand_written, encoding="utf-8")
        output = run_generate("my_biz", "--app", "demo", "--menu", "MyBizPage", "--with-seeds", "--force")
        assert "跳过（已存在）：demo/seeds/menu.json" in output
        assert (demo_app / "seeds/menu.json").read_text(encoding="utf-8") == hand_written

    def test_with_seeds_requires_menu(self, demo_app):
        with pytest.raises(CommandError, match="需要至少一个 --menu"):
            run_generate("my_biz", "--app", "demo", "--with-seeds")
        assert not (demo_app / "seeds").exists()  # 校验先于任何文件写入

    def test_sync_chains_seed_commands(self, demo_app, monkeypatch):
        calls = []

        def fake_call_command(name, *args, **kwargs):
            calls.append((name, args))

        monkeypatch.setattr("system.management.commands.generate_module.call_command", fake_call_command)
        run_generate("my_biz", "--app", "demo", "--menu", "MyBizPage", "--with-seeds", "--sync")
        assert calls[0][0] == "load_init_json"
        assert calls[1] == ("sync_menu_permissions", ("--update-seed", "--default-parent", "MyBizPage"))

    def test_seed_skeleton_passes_check(self, demo_app):
        """生成的骨架必须过种子结构校验（--check 无库运行：行结构 + 跨文件引用 + 归属）。"""
        run_generate(
            "my_biz",
            "--app",
            "demo",
            "--label",
            "自有业务",
            "--menu",
            "MyBizPage",
            "--route",
            "^/api/demo/",
            "--with-seeds",
        )
        out = StringIO()
        call_command("load_init_json", "--check", stdout=out)
        report = out.getvalue()
        # demo app 指向临时目录：仓库内既有种子应零错误，骨架行也不产生新问题
        assert "error" not in report.lower() or "0 error" in report.lower() or "错误 0" in report


class TestAppModuleDiscovery:
    """第三方模块声明随 app 安装自动纳入清单（唯一声明源：``xadmin.json`` 的 ``modules``）。"""

    def _register_manifest(self, monkeypatch, tmp_path, module_entries=None, *, raw=None):
        payload = {
            "schemaVersion": 2,
            "id": "demo",
            "name": "演示应用",
            "version": "0.1.0",
            "kind": "third-party",
            "modules": list(module_entries or ()),
        }
        (tmp_path / "xadmin.json").write_text(
            raw if raw is not None else json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

        class _AppConfig:
            name = "demo"
            path = str(tmp_path)

        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [_AppConfig()])

    def test_declared_module_is_discovered(self, monkeypatch, tmp_path, module_config):
        self._register_manifest(
            monkeypatch,
            tmp_path,
            [{"id": "my_biz", "name": "自有业务", "level": "optional", "routes": ["^/api/demo/"]}],
        )
        module_config()  # 清缓存并保证测试后复位

        assert "my_biz" in {item.id for item in all_module_specs()}
        assert "my_biz" in module_index()
        # 声明为 optional：默认 full 预设下自动启用
        assert modules.is_module_enabled("my_biz") is True

    def test_modules_py_is_no_longer_read(self, monkeypatch, tmp_path, module_config):
        """旧 ``{app}/modules.py`` 不再读取：仅有该文件的 app 不产生模块声明。"""
        (tmp_path / "modules.py").write_text(
            "raise AssertionError('legacy modules.py must not be imported')\n", encoding="utf-8"
        )

        class _AppConfig:
            name = "demo"
            path = str(tmp_path)

        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [_AppConfig()])
        module_config()
        assert modules.discovered_modules() == ()

    def test_duplicate_id_rejected(self, monkeypatch, tmp_path, module_config):
        self._register_manifest(monkeypatch, tmp_path, [{"id": "chat", "name": "冲突模块", "level": "optional"}])
        module_config()
        with pytest.raises(ImproperlyConfigured, match="模块 id 重复"):
            module_index()

    def test_broken_declaration_is_skipped(self, monkeypatch, tmp_path, module_config):
        self._register_manifest(monkeypatch, tmp_path, raw="{broken")
        module_config()
        assert "core_rbac" in module_index()
        assert "my_biz" not in module_index()

    def test_missing_declaration_is_ignored(self, module_config, monkeypatch):
        # 无 xadmin.json 的 app 不产生模块声明（真实 demo app 已声明示例模块，
        # 故把发现范围限定为一个无声明内置 app，断言其被忽略）
        class _AppConfig:
            name = "system"

        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [_AppConfig()])
        module_config()
        assert modules.discovered_modules() == ()

    def test_generated_manifest_is_discoverable(self, demo_app, monkeypatch, module_config):
        """生成 → 真实加载 → 发现机制纳入清单：脚手架产物可直接被扩展点消费。"""

        run_generate("my_biz", "--app", "demo", "--label", "自有业务", "--menu", "Chat", "--route", "^/api/demo/")

        target = demo_app / "xadmin.json"
        manifest = load_package_manifest(target)
        assert [item.id for item in manifest.modules] == ["my_biz"]
        assert manifest.modules[0].menus == ("Chat",)
        assert manifest.modules[0].routes == ("^/api/demo/",)

        class _AppConfig:
            name = "demo"
            path = str(demo_app)

        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [_AppConfig()])
        module_config()  # 清缓存触发重新发现
        assert "my_biz" in {item.id for item in modules.discovered_modules()}
        assert "my_biz" in module_index()
        assert modules.is_module_enabled("my_biz") is True  # optional 随 full 预设默认开启
