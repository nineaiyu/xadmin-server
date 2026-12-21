# -*- coding: utf-8 -*-
"""``xadmin package validate --deep`` / ``package check`` / ``package why`` 单测。

覆盖导入边界（AST）、种子/权限点对账、前端贡献与词条对称，以及 check/why 的
JSON 协议、退出码与人类可读输出。
"""

import io
import json

import pytest
from django.core.management import call_command

from common.core.package import BackendDeclaration, PackageManifest, PackageRecord
from devtools.services.package_deep_check import (
    FRONTEND_CODE,
    IMPORT_BOUNDARY_CODE,
    RECONCILE_CODE,
    SEED_CODE,
    check_backend_locales,
    check_frontend,
    check_frontend_boundaries,
    check_import_boundaries,
    check_package_deep,
    check_reconciliation,
    check_seeds,
)
from devtools.services.xadmin_cli import package as cli_package

BASE_MANIFEST = {
    "schemaVersion": 2,
    "id": "acme-deep",
    "name": "Acme Deep",
    "version": "0.1.0",
    "kind": "third-party",
    "backend": {"apps": ["acme_deep"]},
}


def _run(*args):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _make_package(tmp_path, *, manifest=None, files=None):
    """在 tmp_path/pkg 写入最小包（xadmin.json + 指定文件），返回包根。"""

    root = tmp_path / "pkg"
    root.mkdir(parents=True, exist_ok=True)
    payload = dict(BASE_MANIFEST if manifest is None else manifest)
    _write_json(root / "xadmin.json", payload)
    for relative, content in (files or {}).items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            target.write_text(content, encoding="utf-8")
        else:
            target.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    return root


def _load_manifest(root):
    from common.core.package import load_package_manifest

    return load_package_manifest(root)


def _valid_seed_files():
    return {
        "seeds/manifest.json": {
            "version": 1,
            "app": "acme_deep",
            "config_keys": [],
            "files": [{"name": "menu.json", "model": "system.menu", "kind": "contract", "order": 10}],
        },
        "seeds/menu.json": [
            {"model": "system.menu", "fields": {"menu_type": 1, "name": "DeepMenu", "path": "/deep/index"}},
            {
                "model": "system.menu",
                "fields": {"menu_type": 2, "name": "list:DeepMenu", "path": "api/deep/note$", "method": "GET"},
            },
        ],
        "seeds/menumeta.json": [{"model": "system.menumeta", "fields": {"title": "Deep"}}],
    }


# ---------------------------------------------------------------- 导入边界


def test_import_boundary_reports_host_and_common_core_internal(tmp_path):
    root = _make_package(
        tmp_path,
        files={
            "acme_deep/bad.py": (
                "import system.models\n"
                "from common.core.permission import get_user_permission\n"
                "from common.core.models import DbAuditModel\n"
            ),
            "acme_deep/syntax_error.py": "def broken(:\n",
        },
    )
    problems = check_import_boundaries(_load_manifest(root))
    assert problems
    assert all(problem.code == IMPORT_BOUNDARY_CODE for problem in problems)
    assert all(problem.package == "acme-deep" for problem in problems)
    messages = " ".join(problem.message for problem in problems)
    assert "system.models" in messages
    assert "common.core.permission" in messages
    assert "common.core.models" in messages
    assert "源码语法错误" in messages
    assert all(problem.path for problem in problems)


def test_import_boundary_allows_public_surface_relative_and_lazy(tmp_path):
    root = _make_package(
        tmp_path,
        files={
            "acme_deep/good.py": (
                "import xadmin.sdk\n"
                "from common.plugin_sdk import BaseModelSet\n"
                "from common.core.modules import ModuleSpec\n"
                "from common.core import modules\n"
                "from . import helper\n"
                "\n"
                "def lazy():\n"
                "    from system.models import User\n"
                "    return User\n"
            ),
            "acme_deep/tests/test_skip.py": "import system.models\n",
            "acme_deep/migrations/0001_initial.py": "import system.models\n",
        },
    )
    assert check_import_boundaries(_load_manifest(root)) == []


def test_import_boundary_strict_reports_lazy_imports_without_duplicates(tmp_path):
    lazy_root = _make_package(
        tmp_path / "lazy",
        files={
            "acme_deep/lazy.py": (
                "def lazy():\n    class Inner:\n        from system.models import User\n    return Inner\n"
            )
        },
    )
    lazy_manifest = _load_manifest(lazy_root)
    assert check_import_boundaries(lazy_manifest) == []
    strict_problems = check_import_boundaries(lazy_manifest, strict=True)
    assert [problem.code for problem in strict_problems] == [IMPORT_BOUNDARY_CODE]
    assert "函数/类内延迟导入" in strict_problems[0].message
    assert "system.models" in strict_problems[0].message
    assert "第 3 行" in strict_problems[0].message

    mixed_root = _make_package(
        tmp_path / "mixed",
        files={"acme_deep/mixed.py": ("import system.models\ndef lazy():\n    from identity.models import User\n")},
    )
    mixed_manifest = _load_manifest(mixed_root)
    default_problems = check_import_boundaries(mixed_manifest)
    assert len(default_problems) == 1
    assert "禁止导入宿主内部模块 system.models" in default_problems[0].message
    strict_mixed = check_import_boundaries(mixed_manifest, strict=True)
    assert len(strict_mixed) == 2
    targets = sorted(problem.message for problem in strict_mixed)
    assert any("禁止导入宿主内部模块 system.models" in message for message in targets)
    assert any("函数/类内延迟导入" in message and "identity.models" in message for message in targets)


def test_package_deep_forwards_strict_flag(tmp_path):
    root = _make_package(
        tmp_path,
        files={"acme_deep/lazy.py": "def lazy():\n    from system.models import User\n    return User\n"},
    )
    manifest = _load_manifest(root)
    assert check_package_deep(manifest, platform_menus=set()) == []
    problems = check_package_deep(manifest, platform_menus=set(), strict=True)
    assert [problem.code for problem in problems] == [IMPORT_BOUNDARY_CODE]


# ---------------------------------------------------------------- 种子对账


def test_seeds_valid_package_passes(tmp_path):
    root = _make_package(
        tmp_path,
        manifest={**BASE_MANIFEST, "seeds": ["seeds"], "modules": [{"id": "deep_mod", "menus": ["DeepMenu"]}]},
        files=_valid_seed_files(),
    )
    assert check_seeds(_load_manifest(root)) == []


def test_seeds_invalid_json_duplicate_name_and_missing_path(tmp_path):
    files = {
        "seeds/manifest.json": {"version": 1, "app": "acme_deep", "config_keys": "NOT_A_LIST"},
        "seeds/menu.json": [
            {"model": "system.menu", "fields": {"menu_type": 1, "name": "Dup", "path": "/dup"}},
            {"model": "system.menu", "fields": {"menu_type": 1, "name": "Dup", "path": "/dup2"}},
            {"model": "system.menu", "fields": {"menu_type": 2, "name": "list:Dup", "path": ""}},
            {"model": "system.menu", "fields": {"menu_type": 1}},
        ],
        "seeds/menumeta.json": "{not json",
    }
    root = _make_package(tmp_path, manifest={**BASE_MANIFEST, "seeds": ["seeds"]}, files=files)
    problems = check_seeds(_load_manifest(root))
    assert problems
    assert all(problem.code == SEED_CODE for problem in problems)
    messages = " ".join(problem.message for problem in problems)
    assert "config_keys" in messages
    assert "重复" in messages
    assert "path 不能为空" in messages
    assert "缺少 name" in messages
    assert "无法解析" in messages


def test_seeds_missing_declared_dir_and_unknown_module_menu(tmp_path):
    manifest = {
        **BASE_MANIFEST,
        "seeds": ["seeds"],
        "modules": [{"id": "deep_mod", "menus": ["GhostMenu"]}],
    }
    root = _make_package(tmp_path, manifest=manifest, files=_valid_seed_files())
    loaded = _load_manifest(root)

    problems = check_seeds(loaded, platform_menus=set())
    assert [problem.code for problem in problems] == [SEED_CODE]
    assert "GhostMenu" in problems[0].message

    assert check_seeds(loaded, platform_menus={"GhostMenu"}) == []

    missing_root = _make_package(tmp_path / "other", manifest={**BASE_MANIFEST, "seeds": ["seeds"]})
    missing = check_seeds(_load_manifest(missing_root))
    assert any("种子目录不存在" in problem.message for problem in missing)


# ---------------------------------------------------------------- 前端贡献与词条


def test_frontend_locales_asymmetric_reports_and_symmetric_passes(tmp_path):
    asymmetric = _make_package(
        tmp_path / "asym",
        files={
            "frontend/xadmin-client/src/extensions/deep-ext/locales/zh-CN.yaml": "deep:\n  title: 标题\n  only_zh: 中文\n",
            "frontend/xadmin-client/src/extensions/deep-ext/locales/en.yaml": "deep:\n  title: Title\n  only_en: en\n",
        },
    )
    problems = check_frontend(_load_manifest(asymmetric))
    assert [problem.code for problem in problems] == [FRONTEND_CODE]
    assert "only_zh" in problems[0].message
    assert "only_en" in problems[0].message

    symmetric = _make_package(
        tmp_path / "sym",
        files={
            "frontend/xadmin-client/src/extensions/deep-ext/locales/zh-CN.yaml": "deep:\n  title: 标题\n",
            "frontend/xadmin-client/src/extensions/deep-ext/locales/en.yaml": "deep:\n  title: Title\n",
        },
    )
    assert check_frontend(_load_manifest(symmetric)) == []


def test_frontend_unpaired_locale_and_invalid_yaml(tmp_path):
    unpaired = _make_package(
        tmp_path / "unpaired",
        files={"src/extensions/deep-ext/locales/zh-CN.yaml": "deep:\n  title: 标题\n"},
    )
    problems = check_frontend(_load_manifest(unpaired))
    assert [problem.code for problem in problems] == [FRONTEND_CODE]
    assert "缺少配对" in problems[0].message

    broken = _make_package(
        tmp_path / "broken",
        files={
            "src/extensions/deep-ext/locales/zh-CN.yaml": "deep: [unclosed\n",
            "src/extensions/deep-ext/locales/en.yaml": "deep:\n  title: Title\n",
        },
    )
    problems = check_frontend(_load_manifest(broken))
    assert [problem.code for problem in problems] == [FRONTEND_CODE]
    assert "无法解析" in problems[0].message


def test_frontend_extensions_code_presence_and_pure_backend_package(tmp_path):
    manifest = {**BASE_MANIFEST, "frontend": {"mode": "bundled", "extensions": "deep-ext"}}
    empty = _make_package(
        tmp_path / "empty",
        manifest=manifest,
        files={"frontend/xadmin-client/src/extensions/deep-ext/README.md": "# 空"},
    )
    problems = check_frontend(_load_manifest(empty))
    assert [problem.code for problem in problems] == [FRONTEND_CODE]
    assert "缺少页面/组件源码" in problems[0].message

    filled = _make_package(
        tmp_path / "filled",
        manifest=manifest,
        files={"frontend/xadmin-client/src/extensions/deep-ext/index.vue": "<template><div /></template>\n"},
    )
    assert check_frontend(_load_manifest(filled)) == []

    pure_backend = _make_package(tmp_path / "backend", files={"acme_deep/models.py": "x = 1\n"})
    assert check_frontend(_load_manifest(pure_backend)) == []


def test_backend_locales_symmetric_passes_and_asymmetric_reports(tmp_path):
    symmetric = _make_package(
        tmp_path / "sym",
        files={
            "locales/zh-CN.json": {"acme": {"title": "标题", "nested": {"ok": "好"}}},
            "locales/en.json": {"acme": {"title": "Title", "nested": {"ok": "OK"}}},
        },
    )
    assert check_backend_locales(_load_manifest(symmetric)) == []
    assert check_package_deep(_load_manifest(symmetric), platform_menus=set()) == []

    asymmetric = _make_package(
        tmp_path / "asym",
        files={
            "locales/zh_CN.json": {"acme": {"title": "标题", "zh_only": "仅中文"}},
            "locales/en.json": {"acme": {"title": "Title", "en_only": "en only"}},
        },
    )
    problems = check_backend_locales(_load_manifest(asymmetric))
    assert [problem.code for problem in problems] == [FRONTEND_CODE]
    assert "zh_only" in problems[0].message
    assert "en_only" in problems[0].message
    assert "后端词条键集合不对称" in problems[0].message


def test_backend_locales_single_language_and_invalid_json(tmp_path):
    single = _make_package(tmp_path / "single", files={"locales/en.json": {"acme": {"title": "Title"}}})
    assert check_backend_locales(_load_manifest(single)) == []

    broken = _make_package(
        tmp_path / "broken",
        files={
            "locales/zh.json": "{not json",
            "locales/en.json": "[1, 2]",
        },
    )
    problems = check_backend_locales(_load_manifest(broken))
    assert len(problems) == 2
    assert all(problem.code == FRONTEND_CODE for problem in problems)
    messages = " ".join(problem.message for problem in problems)
    assert "无法解析" in messages
    assert "顶层必须是键值对象" in messages

    skipped = _make_package(
        tmp_path / "skipped",
        files={
            "tests/locales/zh.json": "{not json",
            "locales/zh.json": {"acme": {"title": "标题"}},
        },
    )
    assert check_backend_locales(_load_manifest(skipped)) == []


def test_deep_check_clean_package_has_no_problems(tmp_path):
    manifest = {
        **BASE_MANIFEST,
        "seeds": ["seeds"],
        "modules": [{"id": "deep_mod", "menus": ["DeepMenu"]}],
        "frontend": {"mode": "bundled", "extensions": "deep-ext"},
    }
    files = {
        **_valid_seed_files(),
        "acme_deep/views.py": "from common.plugin_sdk import BaseModelSet\n",
        "frontend/xadmin-client/src/extensions/deep-ext/index.vue": "<template><div /></template>\n",
        "frontend/xadmin-client/src/extensions/deep-ext/locales/zh-CN.yaml": "deepExt:\n  title: 扩展\n",
        "frontend/xadmin-client/src/extensions/deep-ext/locales/en.yaml": "deepExt:\n  title: Extension\n",
    }
    root = _make_package(tmp_path, manifest=manifest, files=files)
    assert check_package_deep(_load_manifest(root), platform_menus=set()) == []


# ---------------------------------------------------------------- 前端导入边界与四向对账


def test_frontend_boundaries_allow_public_and_report_host_imports(tmp_path):
    root = _make_package(
        tmp_path,
        files={
            "frontend/entry.ts": (
                'import { defineComponent, h } from "vue";\n'
                'import { defineExtension } from "@xadmin-io/sdk";\n'
                'import { BaseApi } from "@/sdk/plugin";\n'
                'import "./style.css";\n'
            ),
            "frontend/bad.ts": (
                'import { foo } from "@/views/demo";\n'
                'import { bar } from "@build/internal";\n'
                'import { baz } from "common/core/permission";\n'
                'import { escape } from "../../../../host";\n'
            ),
        },
    )
    problems = check_frontend_boundaries(_load_manifest(root))
    assert problems
    assert all(problem.code == FRONTEND_CODE for problem in problems)
    assert all(problem.package == "acme-deep" for problem in problems)
    messages = " ".join(problem.message for problem in problems)
    assert "@/views/demo" in messages or "宿主内部路径 @/" in messages
    assert "@build/" in messages
    assert "common/core/permission" in messages
    assert "相对路径越界" in messages
    assert all("第 " in problem.message for problem in problems)
    assert all(problem.path.endswith("bad.ts") for problem in problems)


def test_reconciliation_clean_fullstack_runtime_layout_passes(tmp_path):
    manifest = {
        **BASE_MANIFEST,
        "seeds": ["seeds"],
        "modules": [{"id": "acme_deep", "menus": ["AcmeDeep"]}],
        "frontend": {"mode": "runtime", "extensions": "acme-deep"},
    }
    files = {
        "seeds/menu.json": [
            {
                "model": "system.menu",
                "pk": "menu-1",
                "fields": {
                    "menu_type": 1,
                    "name": "AcmeDeep",
                    "path": "/acme-deep/index",
                    "component": "extensions/acme-deep/index",
                },
            },
            {
                "model": "system.menu",
                "pk": "perm-1",
                "fields": {
                    "menu_type": 2,
                    "name": "list:AcmeDeep",
                    "path": "api/acme_deep/note$",
                    "method": "GET",
                    "parent": "menu-1",
                },
            },
        ],
        "frontend/xadmin.extension.json": {
            "schemaVersion": 1,
            "id": "acme-deep",
            "name": "Acme Deep",
            "version": "0.1.0",
            "entry": "entry.ts",
        },
        "frontend/entry.ts": (
            'import { defineExtension } from "@xadmin-io/sdk";\n'
            "export default defineExtension({\n"
            '  id: "acme-deep",\n'
            "  pages: {\n"
            '    "extensions/acme-deep/index": {}\n'
            "  }\n"
            "});\n"
        ),
    }
    root = _make_package(tmp_path, manifest=manifest, files=files)
    loaded = _load_manifest(root)
    assert check_reconciliation(loaded) == []
    assert check_package_deep(loaded, platform_menus=set()) == []


def test_reconciliation_reports_menu_component_outside_declared_extension(tmp_path):
    manifest = {
        **BASE_MANIFEST,
        "seeds": ["seeds"],
        "modules": [{"id": "acme_deep", "menus": ["AcmeDeep"]}],
        "frontend": {"mode": "bundled", "extensions": "deep-ext"},
    }
    files = {
        "seeds/menu.json": [
            {
                "model": "system.menu",
                "pk": "menu-1",
                "fields": {
                    "menu_type": 1,
                    "name": "AcmeDeep",
                    "path": "/acme-deep/index",
                    "component": "system/legacy/index",
                },
            },
            {
                "model": "system.menu",
                "pk": "perm-1",
                "fields": {
                    "menu_type": 2,
                    "name": "list:AcmeDeep",
                    "path": "api/acme_deep/note$",
                    "method": "GET",
                    "parent": "menu-1",
                },
            },
        ],
        "frontend/index.vue": "<template><div /></template>\n",
    }
    root = _make_package(tmp_path, manifest=manifest, files=files)
    problems = check_reconciliation(_load_manifest(root))
    messages = " ".join(problem.message for problem in problems)
    assert any(problem.code == RECONCILE_CODE for problem in problems)
    assert "未使用清单声明的扩展前缀 extensions/deep-ext/" in messages
    assert "system/legacy/index" in messages


def test_reconciliation_reports_menu_pages_permission_and_manifest_mismatch(tmp_path):
    manifest = {
        **BASE_MANIFEST,
        "seeds": ["seeds"],
        "modules": [{"id": "acme_deep", "menus": ["AcmeDeep"]}],
        "frontend": {"mode": "runtime", "extensions": "acme-deep"},
    }
    files = {
        "seeds/menu.json": [
            {
                "model": "system.menu",
                "pk": "menu-1",
                "fields": {
                    "menu_type": 1,
                    "name": "AcmeDeep",
                    "path": "/acme-deep/index",
                    "component": "extensions/acme-deep/missing",
                },
            },
            {
                "model": "system.menu",
                "pk": "perm-1",
                "fields": {
                    "menu_type": 2,
                    "name": "list:Other",
                    "path": "api/acme_deep/note$",
                    "method": "GET",
                    "parent": "menu-1",
                },
            },
            {
                "model": "system.menu",
                "pk": "perm-2",
                "fields": {"menu_type": 2, "name": "BadName", "path": "api/x$", "method": "GET"},
            },
        ],
        "frontend/xadmin.extension.json": {
            "schemaVersion": 1,
            "id": "other-ext",
            "name": "Other",
            "version": "0.1.0",
            "entry": "entry.ts",
        },
        "frontend/entry.ts": (
            'import { defineExtension } from "@xadmin-io/sdk";\n'
            "export default defineExtension({\n"
            '  id: "other-ext",\n'
            "  pages: {\n"
            '    "extensions/other-ext/index": {}\n'
            "  }\n"
            "});\n"
        ),
    }
    root = _make_package(tmp_path, manifest=manifest, files=files)
    problems = check_reconciliation(_load_manifest(root))
    assert problems
    assert all(problem.code == RECONCILE_CODE for problem in problems)
    messages = " ".join(problem.message for problem in problems)
    assert "找不到对应的前端扩展" in messages
    assert "组件后缀" in messages
    assert "必须形如 <action>:<Component>" in messages
    assert "frontend.extensions" in messages
    assert "没有对应的菜单 component" in messages


def test_reconciliation_flags_undeclared_seeds_dir_and_missing_parent(tmp_path):
    manifest = {**BASE_MANIFEST, "modules": [{"id": "acme_deep", "menus": ["AcmeDeep"]}]}
    files = {
        "seeds/menu.json": [
            {"model": "system.menu", "fields": {"menu_type": 1, "name": "AcmeDeep", "path": "/acme/index"}},
            {
                "model": "system.menu",
                "fields": {
                    "menu_type": 2,
                    "name": "list:AcmeDeep",
                    "path": "api/acme/note$",
                    "method": "GET",
                    "parent": "ghost-pk",
                },
            },
        ]
    }
    root = _make_package(tmp_path, manifest=manifest, files=files)
    problems = check_reconciliation(_load_manifest(root))
    messages = " ".join(problem.message for problem in problems)
    assert all(problem.code == RECONCILE_CODE for problem in problems)
    assert "seeds 未声明" in messages
    assert "父菜单 ghost-pk 不存在" in messages


# ---------------------------------------------------------------- CLI validate --deep


def test_cli_validate_deep_defaults_to_strict_for_lazy_imports(tmp_path):
    lazy = _make_package(
        tmp_path / "lazy",
        files={"acme_deep/lazy.py": "def lazy():\n    from system.models import User\n    return User\n"},
    )
    code, stdout, stderr = _run("package", "validate", str(lazy), "--host", "5.1.0", "--deep", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert [problem["code"] for problem in payload["problems"]] == [IMPORT_BOUNDARY_CODE]
    assert "函数/类内延迟导入" in payload["problems"][0]["message"]
    assert IMPORT_BOUNDARY_CODE in stderr


def test_cli_validate_deep_clean_and_problem_payload(tmp_path):
    clean = _make_package(tmp_path / "clean", files={"acme_deep/views.py": "import xadmin.sdk\n"})
    code, stdout, _stderr = _run("package", "validate", str(clean), "--host", "5.1.0", "--deep", "--json")
    assert code == 0
    assert json.loads(stdout) == {"ok": True, "checked": 1, "problems": [], "deep": True}

    broken = _make_package(tmp_path / "broken", files={"acme_deep/views.py": "from system.models import User\n"})
    code, stdout, stderr = _run("package", "validate", str(broken), "--host", "5.1.0", "--deep", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["deep"] is True
    assert [problem["code"] for problem in payload["problems"]] == [IMPORT_BOUNDARY_CODE]
    assert IMPORT_BOUNDARY_CODE in stderr

    code, stdout, _stderr = _run("package", "validate", str(broken), "--host", "5.1.0", "--deep")
    assert code == 1
    assert "深度校验" in stdout
    assert "失败" in stdout


def test_cli_validate_deep_registry_mode_skips_deep(monkeypatch):
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: [])
    code, stdout, _stderr = _run("package", "validate", "--deep", "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["checked"] == 0
    assert payload["problems"] == []
    assert payload["deep"] is False
    assert payload["notice"] == "注册表模式不支持深度校验；请用 `xadmin package validate <路径> --deep`"

    code, human_stdout, _stderr = _run("package", "validate", "--deep")
    assert code == 0
    assert "注册表模式不支持深度校验" in human_stdout


# ---------------------------------------------------------------- CLI package check


def _record(package_id, *, host="", registered=True):
    manifest = PackageManifest(
        id=package_id,
        name=f"{package_id} 名称",
        version="0.1.0",
        kind="official",
        host=host,
        backend=BackendDeclaration(apps=(package_id,)),
    )
    return PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry=package_id,
        manifest_path=f"/tmp/{package_id}/xadmin.json",
        registered=registered,
    )


def test_cli_package_check_host_compatibility(monkeypatch):
    records = [_record("good_pkg", host=">=5,<10"), _record("bad_pkg", host=">=9,<10", registered=False)]
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: list(records))

    code, stdout, stderr = _run("package", "check", "--host", "5.1.0", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["host"] == "5.1.0"
    assert payload["checked"] == 2
    assert payload["registered"] == 1
    assert [problem["code"] for problem in payload["problems"]] == ["XADM-PKG-206"]
    assert "XADM-PKG-206" in stderr

    code, stdout, _stderr = _run("package", "check", "--host", "9.5.0", "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["problems"] == []

    code, stdout, _stderr = _run("package", "check", "--host", "9.5.0")
    assert code == 0
    assert "[xadmin package check]" in stdout
    assert "通过" in stdout


# ---------------------------------------------------------------- CLI package why


def test_cli_package_why_real_discovery_hits():
    code, stdout, _stderr = _run("package", "why", "identity", "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["query"] == "identity"
    assert payload["count"] == len(payload["matches"]) >= 2
    kinds = {item["kind"] for item in payload["matches"]}
    assert {"package", "app"} <= kinds
    sample = payload["matches"][0]
    assert set(sample) == {"package", "version", "kind", "id", "detail"}

    code, stdout, _stderr = _run("package", "why", "chat", "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert any(
        item["kind"] == "module" and item["id"] == "chat" and item["package"] == "message"
        for item in payload["matches"]
    )

    code, stdout, _stderr = _run("package", "why", "guarded_models", "--json")
    assert code == 0
    assert any(item["kind"] == "contract" for item in json.loads(stdout)["matches"])


def test_cli_package_why_not_found_and_human_output(monkeypatch):
    code, stdout, stderr = _run("package", "why", "no-such-capability-xyz", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["query"] == "no-such-capability-xyz"
    assert payload["count"] == 0
    assert payload["matches"] == []
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert "XADM-PKG-301" in stderr

    code, stdout, _stderr = _run("package", "why", "no-such-capability-xyz")
    assert code == 1
    assert "未找到匹配" in stdout

    code, stdout, _stderr = _run("package", "why", "chat")
    assert code == 0
    assert "[xadmin package why]" in stdout
    assert "命中" in stdout


@pytest.mark.parametrize("action", ["check", "why"])
def test_cli_check_and_why_are_registered(action):
    assert action in cli_package._HANDLERS


def test_host_import_boundary_is_shared_single_source(tmp_path):
    from common.core.plugin.host_import_boundary import BLOCKED_HOST_MODULES
    from devtools.services import package_locale_check
    from devtools.services.package_deep_check import FORBIDDEN_HOST_MODULES

    assert FORBIDDEN_HOST_MODULES == BLOCKED_HOST_MODULES
    assert package_locale_check._HOST_MODULE_ROOTS == BLOCKED_HOST_MODULES

    root = _make_package(
        tmp_path,
        files={
            "acme_deep/bad.py": (
                "import server.settings\n"
                "import demo\n"
                "import demo_seed\n"
                "import settings\n"
                "from common.utils import get_logger\n"
                "from common.core.permission import get_user_permission\n"
            ),
            "acme_deep/good.py": (
                "import xadmin.sdk\n"
                "from common.plugin_sdk import AsyncJsonWebsocket\n"
                "from common.core.modules import ModuleSpec\n"
            ),
        },
    )
    problems = check_import_boundaries(_load_manifest(root))
    messages = " ".join(problem.message for problem in problems)
    for target in ("server.settings", "demo", "demo_seed", "settings", "common.utils", "common.core.permission"):
        assert target in messages
    assert "good.py" not in messages


def test_frontend_host_client_extension_dir_included_and_missing_warns(tmp_path, monkeypatch):
    client = tmp_path / "client"
    host_ext = client / "src" / "extensions" / "host-ext"
    (host_ext / "locales").mkdir(parents=True)
    (host_ext / "index.vue").write_text("<template><div /></template>\n", encoding="utf-8")
    (host_ext / "locales" / "zh-CN.yaml").write_text("hostExt:\n  title: 标题\n  extra: 中文\n", encoding="utf-8")
    (host_ext / "locales" / "en.yaml").write_text("hostExt:\n  title: Title\n", encoding="utf-8")
    monkeypatch.setenv("XADMIN_CLIENT_DIR", str(client))

    manifest = {**BASE_MANIFEST, "frontend": {"mode": "bundled", "extensions": "host-ext"}}
    root = _make_package(tmp_path / "host", manifest=manifest, files={})
    problems = check_frontend(_load_manifest(root))
    assert any(problem.code == FRONTEND_CODE and "extra" in problem.message for problem in problems)

    (host_ext / "locales" / "en.yaml").write_text("hostExt:\n  title: Title\n  extra: en\n", encoding="utf-8")
    assert check_frontend(_load_manifest(root)) == []

    missing_manifest = {**BASE_MANIFEST, "frontend": {"mode": "bundled", "extensions": "absent-ext"}}
    missing_root = _make_package(tmp_path / "missing", manifest=missing_manifest, files={})
    warnings = check_frontend(_load_manifest(missing_root))
    assert any(
        problem.code == FRONTEND_CODE and problem.severity == "warning" and "未找到前端目录" in problem.message
        for problem in warnings
    )
    deep = check_package_deep(_load_manifest(missing_root), platform_menus=set())
    assert any(problem.severity == "warning" and "未找到前端目录" in problem.message for problem in deep)


def test_pages_keys_parse_nested_objects_and_json_manifest():
    from devtools.services.package_frontend_pages import pages_keys

    source = (
        "export default defineExtension({\n"
        "  pages: {\n"
        '    "extensions/a/index": { meta: { title: "A", config: { dense: true } } },\n'
        '    "extensions/a/second": PageComponent,\n'
        "  },\n"
        "});\n"
    )
    assert pages_keys(source) == {"extensions/a/index", "extensions/a/second"}
    manifest_json = '{"pages": {"extensions/b/index": {"nested": {"x": 1}}, "extensions/b/other": {}}}'
    assert pages_keys(manifest_json) == {"extensions/b/index", "extensions/b/other"}
