#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""代码生成器：落盘与共享文件幂等合并。"""

import ast
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from django.core.management.base import CommandError

from .constants import BLOCK_END, BLOCK_START, FIRST_PARTY_TOP_LEVEL, _import_name_sort_key
from .locale_yaml import merge_locale_yaml


class MergeMixin:
    """生成产物写入：新建 / 生成块合并 / urls 注册行插入。"""

    if TYPE_CHECKING:  # 宿主 Command 提供的接口（mixin 模式）
        stdout: Any

    @staticmethod
    def _existing_text(path: Path | None) -> str:
        return path.read_text(encoding="utf-8") if path and path.exists() else ""

    @staticmethod
    def _strip_block(text: str, key: str) -> str:
        """去掉目标文件中本 key 的旧生成块：块内 import 不算「文件已导入」，--force 替换后不丢 import。"""
        if not text:
            return text
        start = BLOCK_START.format(key=key)
        end = BLOCK_END.format(key=key)
        if start not in text or end not in text:
            return text
        head, _, rest = text.partition(start)
        _, _, tail = rest.partition(end)
        return head.rstrip("\n") + tail

    # ------------------------------------------------------------------ 落盘

    def _emit(self, artifacts: list[dict[str, Any]], options: dict[str, Any]) -> None:
        dry_run = options["dry_run"]
        lines: list[str] = []
        for item in artifacts:
            if item["mode"] == "notice":
                lines.append(f"[提示] {item['label']}：{item['notice']}")
                if dry_run:
                    lines.append(item["content"])
                continue
            if dry_run:
                lines.append(f"----- {item['label']} → {item['path']} (dry-run) -----")
                lines.append(item["content"])
                continue
            item["path"].parent.mkdir(parents=True, exist_ok=True)
            action = self._write(item, force=options["force"])
            lines.append(f"[{action}] {item['label']} → {item['path']}")
        self.stdout.write("\n".join(lines))

    def _write(self, item: dict[str, Any], force: bool) -> str:
        path = item["path"]
        if item["mode"] == "create":
            if path.exists() and not force:
                return "跳过（已存在，--force 覆盖）"
            path.write_text(item["content"], encoding="utf-8")
            return "写入"
        if item["mode"] == "block":
            return self._merge_block(path, item["key"], item["content"], force)
        if item["mode"] == "ai_actions":
            return self._merge_ai_actions(path, item["key"], item["content"], force)
        if item["mode"] == "seed_rows":
            return self._merge_seed_rows(path, item["content"])
        if item["mode"] == "seed_manifest":
            return self._merge_seed_manifest(path, item)
        if item["mode"] == "locale_yaml":
            return self._merge_locale_yaml(path, item["locale"])
        if item["mode"] == "urls":
            if not path.exists():
                path.write_text(item["content"], encoding="utf-8")
                return "写入"
            return self._merge_urls(path, item)
        raise CommandError(f"未知产物模式：{item['mode']}")

    def _merge_block(self, path: Path, key: str, content: str, force: bool) -> str:
        """共享文件（views.py / serializers.py）的生成块合并：按标记整块替换，幂等。"""
        start = BLOCK_START.format(key=key)
        end = BLOCK_END.format(key=key)
        # 模块级类之后紧跟注释需两个空行（ruff format 口径），故块尾补足空行
        body = content.rstrip("\n")
        block = f"{start}\n{body}\n\n\n{end}\n"
        if not path.exists():
            # 新建的共享文件同样带标记：后续执行据此识别生成块（幂等前提）
            path.write_text(block, encoding="utf-8")
            return "写入"
        text = path.read_text(encoding="utf-8")
        if start in text and end in text:
            if not force:
                return "跳过（生成块已存在，--force 替换）"
            head, _, rest = text.partition(start)
            _, _, tail = rest.partition(end)
            path.write_text(head + block + tail.lstrip("\n"), encoding="utf-8")
            return "更新生成块"
        # 文件尾部若为模块级定义，标记前需两个空行（ruff format 口径）
        path.write_text(text.rstrip("\n") + "\n\n\n" + block, encoding="utf-8")
        return "追加生成块"

    @staticmethod
    def _block_span(text: str, key: str) -> Any:
        """定位带缩进的生成块（AI 声明嵌在 dict 内，标记行前有缩进）；返回 (start, end)。"""
        start = BLOCK_START.format(key=key)
        end = BLOCK_END.format(key=key)
        first = re.search(rf"^[ \t]*{re.escape(start)}[ \t]*$", text, re.M)
        if first is None:
            return None
        second = re.search(rf"^[ \t]*{re.escape(end)}[ \t]*$", text[first.end() :], re.M)
        if second is None:
            return None
        return first.start(), first.end() + second.end()

    def _merge_ai_actions(self, path: Path, key: str, content: str, force: bool) -> str:
        """AI 声明按模型分块合并：同一应用多模型共存，重复生成幂等。

        ``ai_declarations.py`` 的 ``AI_ACTIONS`` 是一个 dict，无法用整文件生成块
        （第二个模型会覆盖第一个）；这里以 dict 内注释块为锚点，向内追加/替换。
        """
        if not path.exists():
            path.write_text(content, encoding="utf-8")
            return "写入"
        text = path.read_text(encoding="utf-8")
        new_span = self._block_span(content, key)
        if new_span is None:
            raise CommandError(f"AI 声明产物缺少生成块标记：{key}")
        new_block = content[new_span[0] : new_span[1]]
        old_span = self._block_span(text, key)
        if old_span is not None:
            if not force:
                return "跳过（AI 动作已存在，--force 替换）"
            path.write_text(text[: old_span[0]] + new_block + text[old_span[1] :], encoding="utf-8")
            return "更新 AI 动作"
        # 追加位置：最后一个 AI 生成块之后（文末还有写动作注释块，不能用 rfind("}")）；
        # 兼容旧文件（无生成块）时插到 AI_ACTIONS / AI_READ_ACTIONS 的起始行之后
        last_end = None
        for match in re.finditer(r"^[ \t]*# --- xadmin:generated:ai-actions-[^:]+:end ---[ \t]*$", text, re.M):
            last_end = match
        if last_end is not None:
            head = text[: last_end.end()].rstrip("\n")
            tail = text[last_end.end() :].lstrip("\n")
            new_text = head + "\n" + new_block.rstrip("\n") + "\n" + tail
        else:
            # 旧版生成物（无生成块）：已含本模型声明时不再追加，避免 dict 重复 key
            model_snake = key.removeprefix("ai-actions-")
            if f'"{model_snake}.list"' in text:
                return "跳过（检测到旧格式 AI 声明，未重复追加）"
            anchor = re.search(r"^AI_(?:READ_)?ACTIONS\s*=\s*\{[ \t]*$", text, re.M)
            if anchor is None:
                raise CommandError(f"AI 声明文件缺少 AI_ACTIONS 字典：{path}")
            head = text[: anchor.end()].rstrip("\n")
            tail = text[anchor.end() :].lstrip("\n")
            new_text = head + "\n" + new_block.rstrip("\n") + "\n" + tail
        path.write_text(new_text, encoding="utf-8")
        return "追加 AI 动作"

    def _merge_seed_rows(self, path: Path, content: str) -> str:
        """按主键合并种子行（同一模型的多个生成产物写进同一个规范文件，幂等）。"""

        rows = json.loads(content)
        existing: list[dict[str, Any]] = []
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                # 损坏的种子不能当空文件重置：会静默丢掉既有权限点
                raise CommandError(f"现有种子文件无法解析，请先修复：{path}（{exc}）") from exc
            if isinstance(loaded, list):
                existing = loaded
        index = {str(item.get("pk")): position for position, item in enumerate(existing)}
        added = updated = 0
        for row in rows:
            key = str(row.get("pk"))
            if key in index:
                existing[index[key]] = row
                updated += 1
            else:
                existing.append(row)
                added += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(existing, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return f"写入种子（新增 {added} / 更新 {updated}）"

    @staticmethod
    def _merge_locale_yaml(path: Path, payload: dict[str, Any]) -> str:
        """前端词条合并：按顶层块插入/替换，保留人工维护文件的注释与既有格式。"""
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        merged = merge_locale_yaml(text, **payload)
        if merged == text:
            return "跳过（词条已存在）"
        path.write_text(merged, encoding="utf-8")
        return "更新词条" if text else "写入"

    def _merge_seed_manifest(self, path: Path, item: dict[str, Any]) -> str:
        """应用种子清单：登记本次生成的种子文件（按 name 去重，幂等）。

        同一模型只保留一个文件：早期生成器写过 ``menu_<model>.json``，现在统一为
        ``menu.json``。登记新文件时把同模型的旧条目移除，并将其行迁移进新文件
        （否则旧条目继续生效会造成同层同主键两份）。
        """

        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                # 清单损坏不能当空清单重建：会丢掉既有种子登记（与种子行合并同口径）
                raise CommandError(f"现有种子清单无法解析，请先修复：{path}（{exc}）") from exc
            if not isinstance(data, dict):
                raise CommandError(f"现有种子清单不是对象形态，请先修复：{path}")
        else:
            data = {
                "version": 1,
                "app": item["app"],
                "depends": item.get("depends", ["system", "identity"]),
                "url_prefixes": item.get("url_prefixes", []),
                "files": [],
            }
        names = {entry["name"] for entry in item["files"]}
        models = {entry["model"] for entry in item["files"]}
        kept: list[dict[str, Any]] = []
        for entry in data.get("files", []):
            if entry.get("name") in names:
                continue
            if entry.get("model") in models:
                self._absorb_seed_file(path.parent, entry, item["files"])
                continue
            kept.append(entry)
        kept.extend(item["files"])
        data["files"] = sorted(kept, key=lambda entry: (entry.get("order", 900), entry.get("name", "")))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return "写入清单"

    @staticmethod
    def _absorb_seed_file(seed_dir: Path, entry: dict[str, Any], targets: list[dict[str, Any]]) -> None:
        """把旧条目文件里未出现在新规范文件中的行迁移过去，并清空旧文件。"""

        model = entry.get("model")
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            return
        target_name = next((item["name"] for item in targets if item.get("model") == model), None)
        if not target_name or target_name == name:
            return
        source = seed_dir / name
        target = seed_dir / target_name
        if not source.is_file() or not target.is_file():
            return
        try:
            source_rows = json.loads(source.read_text(encoding="utf-8"))
            target_rows = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(source_rows, list) or not isinstance(target_rows, list):
            return
        seen = {str(row.get("pk")) for row in target_rows}
        merged = target_rows + [row for row in source_rows if str(row.get("pk")) not in seen]
        target.write_text(json.dumps(merged, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        source.write_text("[]\n", encoding="utf-8")

    def _merge_urls(self, path: Path, item: dict[str, Any]) -> str:
        """urls.py：顶部补 import、urlpatterns 前插入 router.register 注册行（幂等）。"""
        ctx = item["ctx"]
        text = path.read_text(encoding="utf-8")
        register = f'router.register("{ctx["router_path"]}", {ctx["model_name"]}ViewSet, basename="{ctx["basename"]}")'
        if register in text:
            return "跳过（注册行已存在）"
        if "SimpleRouter" not in text:
            raise CommandError(f"{path} 非 SimpleRouter 形态，请手工注册：{register}")
        import_line = f"from {ctx['view_module']} import {ctx['model_name']}ViewSet"
        lines = text.splitlines()
        if import_line not in lines:
            lines = self._merge_urls_import(lines, ctx, import_line)
        insert_at = next((index for index, line in enumerate(lines) if line.startswith("urlpatterns")), len(lines))
        lines.insert(insert_at, register)
        lines.insert(insert_at + 1, "")
        path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
        return "插入注册行"

    @classmethod
    def _merge_urls_import(cls, lines: list[str], ctx: dict[str, Any], import_line: str) -> list[str]:
        """把 ViewSet import 合入第一方 import 块并整体重排（防 I001）。

        复用 `_group_imports`：同模块 from-import 合并、组内按模块排序、组间空行；
        目标块优先取已有第一方 import 的连续块，否则取最后一个 import 块。
        直 `import x` 行保持块首（isort 口径：同 section 内直 import 在 from-import 前）。

        文件已有多行括号 import 时改走「保留式合并」：整体重排会拆散多行语句，
        只在同模块语句内追加名字或在同 section 的排序位置插入一行，其余原样保留。
        """
        if cls._has_multiline_imports(lines):
            return cls._merge_urls_import_preserving(lines, ctx, import_line)
        import_indexes = [index for index, line in enumerate(lines) if line.startswith(("import ", "from "))]
        if not import_indexes:
            return [import_line, *lines]
        blocks: list[list[int]] = []
        for index in import_indexes:
            if blocks and index == blocks[-1][-1] + 1:
                blocks[-1].append(index)
            else:
                blocks.append([index])

        def is_first_party(line: str) -> bool:
            if not line.startswith("from "):
                return False
            top = line[len("from ") :].split()[0].split(".")[0]
            return top in FIRST_PARTY_TOP_LEVEL or top == ctx.get("app_label")

        target = next((block for block in blocks if any(is_first_party(lines[index]) for index in block)), blocks[-1])
        head, tail = target[0], target[-1]
        block_lines = [*lines[head : tail + 1], import_line]
        plain = [line for line in block_lines if not line.startswith("from ")]
        froms = [line for line in block_lines if line.startswith("from ")]
        # app_label 缺失时以空串入组（不会与任何模块顶层名相等，等价于不追加第一方）
        extra_first_party = frozenset({str(ctx.get("app_label") or "")})
        return [*lines[:head], *plain, *cls._group_imports(froms, extra_first_party), *lines[tail + 1 :]]

    @staticmethod
    def _import_nodes(lines: list[str]) -> list[Any]:
        """顶层 import 语句节点（解析失败按无 import 处理，调用方退回追加一行）。"""
        try:
            tree = ast.parse("\n".join(lines))
        except SyntaxError:
            return []
        return [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]

    @classmethod
    def _has_multiline_imports(cls, lines: list[str]) -> bool:
        return any(node.end_lineno and node.end_lineno > node.lineno for node in cls._import_nodes(lines))

    @classmethod
    def _merge_urls_import_preserving(cls, lines: list[str], ctx: dict[str, Any], import_line: str) -> list[str]:
        """多行 import 安全合并：同模块并入原语句，否则按 section 排序位置插一行。

        只做「加名字 / 加一行」，不改写任何既有语句的换行与分组，避免把用户维护的
        多行括号 import 打散；名字排序与 `_group_imports` 同口径（`_import_name_sort_key`）。
        """
        nodes = cls._import_nodes(lines)
        if not nodes:
            return [import_line, *lines]
        module = import_line[len("from ") :].split(" import", 1)[0].strip()
        name = import_line.rsplit(" import", 1)[-1].strip()
        same = next(
            (node for node in nodes if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == module),
            None,
        )
        if same is not None:
            if any(alias.name == name for alias in same.names):
                return lines
            names = [alias.name + (f" as {alias.asname}" if alias.asname else "") for alias in same.names]
            names = sorted(dict.fromkeys([*names, name]), key=_import_name_sort_key)
            return cls._replace_import_node(lines, same, module, names)
        return cls._insert_import_line(lines, nodes, ctx, module, name)

    @staticmethod
    def _replace_import_node(lines: list[str], node: Any, module: str, names: list[str]) -> list[str]:
        start, end = node.lineno - 1, node.end_lineno
        multiline = end - start > 1
        inline = f"from {module} import {', '.join(names)}"
        replacement = [inline] if not multiline and len(inline) <= 120 else []
        if not replacement:
            replacement = [f"from {module} import ("] + [f"    {name}," for name in names] + [")"]
        return [*lines[:start], *replacement, *lines[end:]]

    @staticmethod
    def _insert_import_line(
        lines: list[str], nodes: list[Any], ctx: dict[str, Any], module: str, name: str
    ) -> list[str]:
        def is_first_party(target: str | None) -> bool:
            if not target:
                return False
            top = target.split(".")[0]
            return top in FIRST_PARTY_TOP_LEVEL or top == ctx.get("app_label")

        target_first_party = is_first_party(module)
        candidates = [
            node
            for node in nodes
            if isinstance(node, ast.ImportFrom)
            and node.level == 0
            and is_first_party(node.module) == target_first_party
        ]
        import_line = f"from {module} import {name}"
        insert_at = next((node.lineno - 1 for node in candidates if str(node.module) > module), None)
        if insert_at is not None:
            return [*lines[:insert_at], import_line, *lines[insert_at:]]
        if candidates:
            insert_at = candidates[-1].end_lineno
            return [*lines[:insert_at], import_line, *lines[insert_at:]]
        # 该 section 尚无 from-import：追加在最后一个 import 语句之后并空一行分隔
        insert_at = max(node.end_lineno for node in nodes)
        return [*lines[:insert_at], "", import_line, *lines[insert_at:]]

    # ------------------------------------------------------------ 导入去重工具

    @staticmethod
    def _imported_names(text: str) -> set[str]:
        """目标文件顶层已导入的名字集合（含别名），用于生成块内 import 去重（防 F811）。"""
        names: set[str] = set()
        if not text:
            return names
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return names
        for node in tree.body:
            if isinstance(node, ast.Import):
                names.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.update(alias.asname or alias.name for alias in node.names)
        return names

    def _render_imports(
        self, specs: list[tuple[str, list[tuple[str, str | None]]]], existing_names: set[str]
    ) -> list[str]:
        """specs: [(module, [(name, asname), ...])]；已导入的名字跳过，避免重定义。"""
        lines: list[str] = []
        for module, items in specs:
            missing = [(name, asname) for name, asname in items if (asname or name) not in existing_names]
            if not missing:
                continue
            rendered = ", ".join(f"{name} as {asname}" if asname else name for name, asname in missing)
            lines.append(f"from {module} import {rendered}")
        return lines

    @staticmethod
    def _group_imports(lines: list[str], extra_first_party: frozenset[str] = frozenset()) -> list[str]:
        """import 行按「标准库 → 第三方 → 第一方」分组，组内按模块排序并合并同模块。

        第一方（common/system/message 与生成的 app）**同属一组、组内不留空行**——
        口径与 ruff.toml 的 [lint.isort].known-first-party 一致（否则生成物 I001）；
        同模块的多条 from-import 合并为一行（isort 默认行为），name 顺序保持调用方给定。

        `extra_first_party`：把生成目标 app 纳入第一方。新 app 名未登记在
        `FIRST_PARTY_TOP_LEVEL` 时，其 import 会被误判为第三方而与 `common.*` 分组
        （实测 I001：新 app 首次生成即失败），由调用方传入 `{ctx["app_label"]}` 修正。
        """
        extra_first_party = extra_first_party or frozenset()
        merged: dict[str, list[str]] = {}
        for line in lines:
            module, names = line[len("from ") :].split(" import", 1)
            bucket = merged.setdefault(module.strip(), [])
            for name in names.split(","):
                name = name.strip()
                if name and name not in bucket:
                    bucket.append(name)

        groups: dict[str, list[str]] = {"stdlib": [], "third": [], "app": []}
        for module in sorted(merged):
            top = module.split(".")[0]
            if top in sys.stdlib_module_names:
                key = "stdlib"
            elif top in FIRST_PARTY_TOP_LEVEL or top in extra_first_party:
                key = "app"
            else:
                key = "third"
            sorted_names = sorted(merged[module], key=_import_name_sort_key)
            groups[key].append(f"from {module} import {', '.join(sorted_names)}")

        ordered: list[str] = []
        for key in ("stdlib", "third", "app"):
            if groups[key]:
                ordered.extend(groups[key])
                ordered.append("")
        return ordered[:-1] if ordered else ordered
