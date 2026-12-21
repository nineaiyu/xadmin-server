# -*- coding: utf-8 -*-
"""`manage.py module remove`（物理移除计划 / 种子清理）单元测试。"""

import json
import os
import shutil
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from common.core.modules import ModuleSeedFilter, module_index


def run_module_remove(*args):
    out = StringIO()
    call_command("module", *args, stdout=out)
    return out.getvalue()


@pytest.fixture
def scratch_project(tmp_path, settings):
    """把平台层与各应用层种子复制到临时项目目录，避免测试触碰仓库种子。"""

    source_root = Path(settings.PROJECT_DIR)
    shutil.copytree(source_root / "loadjson", tmp_path / "loadjson")
    app_dirs = [path for path in sorted(source_root.iterdir()) if path.is_dir()]
    # 工作区成员包（packages/xadmin-<dist>/<app>/seeds/）按相同相对路径复制
    app_dirs.extend(path for path in sorted(source_root.glob("packages/*/*")) if path.is_dir())
    for app_dir in app_dirs:
        seeds = app_dir / "seeds"
        if (seeds / "manifest.json").is_file():
            shutil.copytree(seeds, tmp_path / app_dir.relative_to(source_root) / "seeds")
    settings.PROJECT_DIR = str(tmp_path)
    return str(tmp_path / "loadjson")


def _load(path):
    with open(path, encoding="utf-8") as fp:
        return json.load(fp)


class TestModuleRemovePlan:
    def test_prints_plan_without_touching_files(self, scratch_project):
        before = _load(os.path.join(scratch_project, "menu.json"))
        output = run_module_remove("remove", "chat")
        after = _load(os.path.join(scratch_project, "menu.json"))

        assert before == after, "预演不得修改种子文件"
        assert "物理移除模块：chat" in output
        assert "xadmin module enable/disable" in output
        assert "menu.json" in output
        assert "--apply" in output
        assert "未加 --apply" in output

    def test_plan_reports_seed_row_reduction(self, scratch_project):
        output = run_module_remove("remove", "chat")
        # 聊天室：1 个菜单 + 6 个权限点 + 1 个目录修剪，种子行数必然下降
        assert "行 →" in output

    def test_unknown_module_rejected(self, scratch_project):
        with pytest.raises(CommandError, match="未知模块"):
            run_module_remove("remove", "not-exist")

    def test_core_module_rejected(self, scratch_project):
        with pytest.raises(CommandError, match="内核模块不可移除"):
            run_module_remove("remove", "core_rbac")


class TestModuleRemoveFrontendScan:
    """前端待删文件与词条提示（用真实仓库路径，只读预演）。

    断言依赖同工作区的 xadmin-client 兄弟仓（待删清单来自其 src 目录的文件树扫描）；
    CI 为单仓检出，缺该目录时必须跳过——命令侧 `_frontend_scan` 在同一前提下同样
    返回空清单（不报错），两侧口径一致，降级行为另见
    `test_single_repo_checkout_degrades_gracefully`。
    """

    @pytest.fixture
    def frontend_src(self, settings):
        """前端兄弟仓守卫：单仓检出（CI）时跳过依赖前端文件树的断言。"""

        client_src = os.path.join(os.path.dirname(settings.PROJECT_DIR), "xadmin-client", "src")
        if not os.path.isdir(client_src):
            pytest.skip("单仓检出（缺 ../xadmin-client/src），跳过前端扫描断言")
        return client_src

    def test_lists_frontend_files_and_locale_keys(self, frontend_src):
        output = run_module_remove("remove", "chat")
        assert "src/extensions/message/chat/index.vue" in output
        assert "src/extensions/message/api/chat/index.ts" in output
        assert "menus.chat" in output

    def test_single_repo_checkout_degrades_gracefully(self, scratch_project):
        """单仓检出等价形态（种子在、前端兄弟仓缺）：文件清单降级为空，命令不报错。

        词条清单来自菜单种子（不依赖前端仓），仍需正常输出。
        """

        output = run_module_remove("remove", "chat")
        assert "物理移除模块：chat" in output
        assert "【3.1】" not in output
        assert "menus.chat" in output

    def test_backend_references_exclude_virtualenv(self):
        output = run_module_remove("remove", "chat")
        assert ".venv" not in output
        # 关键接线点必须出现在清单里（人工据此删除）
        assert "server/urls.py" in output
        assert "packages/xadmin-chat/message/urls.py" in output


class TestModuleRemoveApply:
    def test_apply_rewrites_seed_and_archives_original(self, scratch_project):
        # 聊天室菜单归属 message 应用：种子已按 app 拆分，裁剪目标在应用层
        project = Path(scratch_project).parent
        seed_dir = project / "packages" / "xadmin-chat" / "message" / "seeds"
        menu_path = seed_dir / "menu.json"
        meta_path = seed_dir / "menumeta.json"
        original_menus = _load(menu_path)
        original_metas = _load(meta_path)

        output = run_module_remove("remove", "chat", "--apply")

        filtered_menus = _load(menu_path)
        filtered_metas = _load(meta_path)
        assert len(filtered_menus) < len(original_menus)
        # 被剔除的菜单不影响其他模块
        names = {row["fields"]["name"] for row in filtered_menus}
        assert "Chat" not in names
        # 只被剔除菜单引用的 meta 一并剔除
        assert len(filtered_metas) < len(original_metas)

        # 原文件按相对路径归档到项目内安全目录：PROJECT_DIR/tmp/_delete（容器内不越出 PROJECT_DIR）
        archive_root = os.path.join(project, "tmp", "_delete")
        archives = [name for name in os.listdir(archive_root) if name.startswith("module-chat-")]
        assert archives, "缺少归档目录"
        archived = os.path.join(archive_root, archives[0], "packages", "xadmin-chat", "message", "seeds", "menu.json")
        assert _load(archived) == original_menus
        assert "已改写" in output

    def test_apply_skips_unchanged_files(self, scratch_project):
        """没有变化的种子文件不应被改写（避免无意义 diff）。"""

        untouched = os.path.join(scratch_project, "datadict.json")
        before = os.path.getmtime(untouched)
        run_module_remove("remove", "chat", "--apply")
        assert os.path.getmtime(untouched) == before

    def test_apply_keeps_filter_consistent_with_runtime(self, scratch_project):
        """种子侧剔除口径 == 运行期隐藏口径（同一纯函数）。"""

        run_module_remove("remove", "chat", "--apply")
        menus = _load(os.path.join(scratch_project, "menu.json"))
        spec = module_index()["chat"]
        seed_filter = ModuleSeedFilter([spec])
        hidden = seed_filter.compute_hidden(menus)
        assert "Chat" not in {row["fields"]["name"] for row in menus}
        assert hidden == frozenset(), "剔除后的种子不应再含待隐藏菜单"
