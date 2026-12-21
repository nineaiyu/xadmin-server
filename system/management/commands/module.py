#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : module
# author : ly_13
# date : 2026/09/17
"""功能模块硬裁剪（物理移除前的计划与种子清理）。

软裁剪（config.yml 关模块）保留代码、只隐藏入口；本命令面向"确定不再需要某模块"的
二开场景，给出**可核对、可回滚**的物理移除路径：

    python manage.py module remove chat              # 只输出执行计划（不动任何文件）
    python manage.py module remove chat --apply       # 执行「种子裁剪」：原文件先归档再改写

`--apply` 只做一件事：把该模块的菜单/权限点/字段权限/角色菜单绑定从各层种子里剔除
（原文件先移动到项目内归档目录 `tmp/_delete/module-<id>-<时间戳>/`，可整体还原）。代码目录、
路由与 INSTALLED_APPS 的删除由人工按计划清单执行——命令不做源码改写。

本命令是**硬裁剪（物理移除计划）管理命令**；日常模块开关请用
`python manage.py xadmin module enable/disable <id>`（或 `xadmin module list --preset` 查看预设）。

裁剪语义见 docs/architecture/模块化与功能裁剪.md。
"""

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from common.core.modules import CORE, ModuleSeedFilter, config_snippet, module_index

# loadjson 中可能引用菜单主键的文件（按过滤器实际产出比较，只有变化的文件才会被改写）。
# menu 必须排在 menumeta 之前：meta 过滤依赖菜单侧记录的引用关系
SEED_MODEL_NAMES = (
    "menu",
    "menumeta",
    "fieldpermission",
    "userrole",
    "datapermission",
)
# 归档目录名（工作区级回收站，不属于任何子仓库）
ARCHIVE_ROOT_NAME = "_delete"


class Command(BaseCommand):
    # argparse 的 help 必须是 str（惰性翻译对象会抛 TypeError，详见 modules.py 注释）
    help = "Plan (and optionally apply) the physical removal of a functional module (daily on/off: xadmin module enable/disable)"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("action", choices=["remove"], help="目前仅支持 remove")
        parser.add_argument("module_id", help="模块 id，见 python manage.py xadmin module list")
        parser.add_argument("--apply", action="store_true", help="执行种子裁剪（默认只输出计划）")

    def handle(self, *args: Any, **options: Any) -> None:
        module_id = options["module_id"]
        spec = module_index().get(module_id)
        if spec is None:
            raise CommandError(f"未知模块：{module_id}；可用：{', '.join(sorted(module_index()))}")
        if spec.level == CORE:
            raise CommandError(f"内核模块不可移除：{module_id}")

        apply_changes = options["apply"]
        self.stdout.write(f"=== 物理移除模块：{spec.id}（{spec.label}，等级 {spec.level}）===")
        self.stdout.write(
            "提示：本命令用于物理移除；日常开关模块请用 `python manage.py xadmin module enable/disable <id>` "
            "（或 `xadmin module list --preset` 查看预设）。"
        )
        self.stdout.write("")

        # 1) 先软裁剪：让运行期影响面可评审（不删数据、可回滚）
        self.stdout.write("【1】先软裁剪并重启，确认业务无依赖：")
        self.stdout.write(f"    MODULE_DISABLE:\n      - {module_id}")
        self.stdout.write("    参考：python manage.py xadmin module list --disable " + module_id)
        self.stdout.write("")

        # 2) 种子清理（本命令唯一会写文件的部分）
        seed_plan = self._seed_plan(module_id)
        self.stdout.write("【2】种子清理（新增模块的菜单/权限点不再随 load_init_json 入库）：")
        if not seed_plan:
            self.stdout.write("    无需改动（该模块在种子里没有可剔除的条目）")
        for name, (before, after) in sorted(seed_plan.items()):
            self.stdout.write(f"    {name}：{before} 行 → {after} 行")
        if apply_changes and seed_plan:
            archive = self._apply_seed(module_id, seed_plan)
            self.stdout.write(f"    ✅ 已改写；原文件归档到：{archive}（可整体还原）")
        elif seed_plan:
            self.stdout.write("    （未加 --apply：以上为预演，未改动任何文件）")
        self.stdout.write("")

        # 3) 代码引用清单（人工核对后删除）
        scan = self._reference_scan(module_id)
        self.stdout.write("【3】后端代码引用（自动扫描，人工确认后删除）：")
        if scan["code"]:
            for line in scan["code"]:
                self.stdout.write(f"    {line}")
        else:
            self.stdout.write("    未扫描到生产代码引用（仍需人工核对前端与种子）")
        if scan["truncated"]:
            self.stdout.write(f"    ... 其余 {scan['truncated']} 处略")
        self.stdout.write(f"    （tests/ 中另有 {scan['tests_count']} 处引用，随对应用例一同删除）")
        self.stdout.write("")
        # 两段各自判空：单仓检出（无前端兄弟仓）时文件清单为空、词条清单仍来自种子，
        # 按内容分别输出（避免打印只有标题的空清单）
        frontend = self._frontend_scan(module_id)
        if frontend["files"]:
            self.stdout.write("【3.1】前端页面文件（组件路径来自菜单种子，建议整目录删除）：")
            for line in frontend["files"]:
                self.stdout.write(f"    {line}")
            if frontend["truncated"]:
                self.stdout.write(f"    ... 其余 {frontend['truncated']} 个文件略")
        if frontend["locale_keys"]:
            self.stdout.write("【3.2】i18n 词条（locales/zh-CN.yaml 与 en.yaml 同步删除）：")
            self.stdout.write("    " + ", ".join(frontend["locale_keys"]))
        if frontend["files"] or frontend["locale_keys"]:
            self.stdout.write("")

        # 4) 门禁
        self.stdout.write("【4】改完跑门禁：")
        self.stdout.write("    pytest -q && ruff check . && ruff format --check .")
        self.stdout.write("    前端：pnpm lint && pnpm typecheck && pnpm test:run && pnpm test:e2e:smoke")
        self.stdout.write("")
        self.stdout.write(f"当前裁剪配置（供对照）：\n{config_snippet()}")

    # ------------------------------------------------------------------ 种子

    @staticmethod
    def _seed_files() -> list[Path]:
        """所有层里可能引用菜单主键的种子文件（平台层 + 各 app 的 seeds/）。

        拆分后菜单分散在多层，只清平台层会让 app 层的行在重灌时复活。
        """

        root = Path(settings.PROJECT_DIR)
        candidates = list((root / "loadjson").glob("*.json"))
        app_dirs = [path for path in sorted(root.iterdir()) if path.is_dir()]
        # 工作区成员包（packages/xadmin-<dist>/<app>/seeds/）
        app_dirs.extend(path for path in sorted(root.glob("packages/*/*")) if path.is_dir())
        for app_dir in app_dirs:
            seed_dir = app_dir / "seeds"
            if (seed_dir / "manifest.json").is_file():
                candidates.extend(seed_dir.glob("*.json"))
        return sorted(path for path in candidates if path.name != "manifest.json" and path.stem in SEED_MODEL_NAMES)

    @staticmethod
    def _label(path: Path) -> str:
        return "identity.userrole" if path.stem == "userrole" else f"system.{path.stem}"

    def _hidden_and_metas(self, seed_filter: Any, files: list[Path]) -> set[str]:
        """用**各层合并**的菜单行计算隐藏集合，并返回需一并剔除的菜单元数据主键。"""

        menu_rows: list[Any] = []
        for path in files:
            if path.stem == "menu":
                menu_rows.extend(self._read_json(str(path)))
        seed_filter.hidden = seed_filter.compute_hidden(menu_rows)
        all_metas = {row["fields"].get("meta") for row in menu_rows if row["fields"].get("meta")}
        kept_metas = {
            row["fields"].get("meta")
            for row in menu_rows
            if row["pk"] not in seed_filter.hidden and row["fields"].get("meta")
        }
        return all_metas - kept_metas

    def _filtered_rows(self, seed_filter: Any, path: Path, rows: list[Any], dropped_metas: set[str]) -> list[Any]:
        if path.stem == "menumeta":
            return [row for row in rows if row["pk"] not in dropped_metas]
        typed_rows: list[Any] = seed_filter.filter_rows(self._label(path), rows)
        return typed_rows

    def _seed_plan(self, module_id: Any) -> Any:
        """计算种子文件的变化（不写文件）：{相对路径: (原行数, 过滤后行数)}。"""

        spec = module_index()[module_id]
        seed_filter = ModuleSeedFilter([spec])
        files = self._seed_files()
        if not files:
            return {}
        dropped_metas = self._hidden_and_metas(seed_filter, files)

        plan = {}
        for path in files:
            rows = self._read_json(str(path))
            filtered = self._filtered_rows(seed_filter, path, rows, dropped_metas)
            if len(filtered) != len(rows):
                plan[str(path.relative_to(settings.PROJECT_DIR))] = (len(rows), len(filtered))
        return plan

    def _apply_seed(self, module_id: Any, plan: Any) -> str:
        """执行种子裁剪：先按相对路径归档原文件，再就地写回过滤结果（覆盖所有层）。"""

        spec = module_index()[module_id]
        seed_filter = ModuleSeedFilter([spec])
        files = self._seed_files()
        archive = os.path.join(self._archive_root(), f"module-{module_id}-{time.strftime('%Y%m%d-%H%M%S')}")
        os.makedirs(archive, exist_ok=True)
        dropped_metas = self._hidden_and_metas(seed_filter, files)

        root = Path(settings.PROJECT_DIR)
        for relative in plan:
            source = root / relative
            target = Path(archive) / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            rows = self._read_json(str(source))
            filtered = self._filtered_rows(seed_filter, source, rows, dropped_metas)
            # 保留原文件缩进：统一 indent=1 会把 indent=2 的种子整体重排，
            # 产生与裁剪无关的整文件 diff
            indent = self._source_indent(source)
            source.write_text(json.dumps(filtered, ensure_ascii=False, indent=indent) + "\n", encoding="utf-8")
        return archive

    @staticmethod
    def _source_indent(path: Path) -> int:
        """探测种子文件的缩进宽度（无缩进或无法读取时回落 1，与项目种子规范一致）。"""
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return 1
        for line in text.splitlines():
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            if indent:
                return indent
        return 1

    @staticmethod
    def _archive_root() -> str:
        """项目内归档目录（PROJECT_DIR/tmp/_delete，容器内不越出挂载卷）。"""

        return os.path.join(settings.PROJECT_DIR, "tmp", ARCHIVE_ROOT_NAME)

    # ------------------------------------------------------------------ 引用扫描

    def _reference_scan(self, module_id: Any, limit: int = 30) -> dict[str, Any]:
        """扫描后端仓库中引用该模块的位置。

        关键词分两类，避免"Chat"命中 ChatRoom/ChatMessage 之类的噪声：
        - 路径类（路由前缀、权限点前缀）按原文匹配；
        - 标识类（模块 id、菜单 name）按带引号的字面量匹配（如 ``module="chat"``）。

        用例目录（tests/）的命中只计数不逐行列出——它们随用例删除，不构成决策信息。
        """

        spec = module_index()[module_id]
        project_dir = settings.PROJECT_DIR
        path_keywords = set(spec.routes) | set(spec.permissions)
        quoted = {f'"{module_id}"', f"'{module_id}'"}
        quoted.update(f'"{name}"' for name in spec.menus)
        quoted.update(f"'{name}'" for name in spec.menus)

        code_hits, tests_count = [], 0
        for root, dirs, files in os.walk(project_dir):
            # 跳过隐藏目录（.venv / .git / .venv.py313.bak 等备份环境）与大体量目录
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith(".") and d not in {"node_modules", "data", "tmp", "loadjson", "docs", "__pycache__"}
            ]
            for filename in files:
                if not filename.endswith(".py") or filename.startswith("."):
                    continue
                path = os.path.join(root, filename)
                rel = os.path.relpath(path, project_dir)
                for lineno, text in enumerate(self._read_lines(path), start=1):
                    if not (any(keyword in text for keyword in path_keywords) or any(k in text for k in quoted)):
                        continue
                    if rel.startswith("tests/"):
                        tests_count += 1
                    else:
                        code_hits.append(f"{rel}:{lineno}: {text.strip()[:110]}")
        return {
            "code": code_hits[:limit],
            "truncated": max(0, len(code_hits) - limit),
            "tests_count": tests_count,
        }

    def _frontend_scan(self, module_id: Any) -> dict[str, Any]:
        """前端待删文件与 i18n 词条（组件路径/词条均来自菜单种子，与前端目录无关）。

        前端组件按「菜单 component 子串」解析（与 src/router/utils.ts 的匹配口径一致），
        因此在 client 仓库里搜含该子串的文件即可列出待删页面与其 api 兄弟文件。
        扩展组件 ``extensions/<ext>/<inner>`` 同时按去掉扩展前缀的 ``<inner>`` 子串匹配，
        以命中 ``src/extensions/<ext>/<inner>`` 页面与其 api 兄弟文件。

        词条清单只依赖种子（menu/menumeta），单仓检出（无前端兄弟仓）时照常给出；
        文件清单需要前端目录树，缺失时为空（不报错）。
        """

        seed_filter = ModuleSeedFilter([module_index()[module_id]])
        seed_files = self._seed_files()
        result = {"files": [], "locale_keys": [], "truncated": 0}
        menu_rows: list[Any] = []
        metas: dict[str, Any] = {}
        for seed_path in seed_files:
            if seed_path.stem == "menu":
                menu_rows.extend(self._read_json(str(seed_path)))
            elif seed_path.stem == "menumeta":
                metas.update({row["pk"]: row["fields"] for row in self._read_json(str(seed_path))})
        if not menu_rows:
            return result

        hidden = seed_filter.compute_hidden(menu_rows)
        components, locale_keys = set(), set()
        for row in menu_rows:
            if row["pk"] not in hidden:
                continue
            fields = row["fields"]
            if fields.get("component"):
                component = str(fields["component"])
                components.add(component)
                # 扩展组件 extensions/<ext>/<inner>：前缀对匹配透明，按 <inner> 命中扩展目录
                parts = component.split("/", 2)
                if parts[0] == "extensions" and len(parts) == 3 and parts[2]:
                    components.add(parts[2])
            title = str(metas.get(fields.get("meta"), {}).get("title") or "")
            if title and title.isascii() and "." in title and " " not in title:
                locale_keys.add(title)
        result["locale_keys"] = sorted(locale_keys)

        client_src = os.path.join(os.path.dirname(settings.PROJECT_DIR), "xadmin-client", "src")
        if not os.path.isdir(client_src):
            return result

        matched = []
        for root, dirs, files in os.walk(client_src):
            dirs[:] = [d for d in dirs if d not in {"node_modules", "__pycache__"}]
            for filename in files:
                path = os.path.join(root, filename)
                rel = os.path.relpath(path, os.path.dirname(client_src))
                if rel.endswith((".vue", ".ts", ".tsx")) and any(component in rel for component in components):
                    matched.append(rel)
        result["files"] = sorted(matched)[:40]
        result["truncated"] = max(0, len(matched) - 40)
        return result

    @staticmethod
    def _read_json(path: Any) -> list[Any]:
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fp:
            typed_value: list[Any] = json.load(fp)
            return typed_value

    @staticmethod
    def _read_lines(path: Any) -> Any:
        try:
            with open(path, encoding="utf-8") as fp:
                return fp.readlines()
        except (OSError, UnicodeDecodeError):  # pragma: no cover - 二进制/无权限文件
            return []
