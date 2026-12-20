#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""功能模块注册表：种子文件按模块裁剪。"""

from typing import Any

from .gate import _disabled_specs, compute_hidden_menu_pks, permission_prefixes_of


class ModuleSeedFilter:
    """按启用模块过滤种子文件（`load_init_json` 专用）。

    目的：新装库即为「精简形态」——不含停用模块的菜单、权限点与其字段权限绑定，
    与运行期裁剪同一口径（`compute_hidden_menu_pks`），避免"库里全量、界面上隐藏"
    的两套事实。``build()`` 在未配置停用模块时返回 ``None``，调用方走原始种子文件
    （存量部署与全量预设零行为差异）。

    过滤规则：

    - ``system.menu``：剔除隐藏子树；记录剩下菜单引用的 meta；
    - ``system.menumeta``：仅被剔除菜单引用的 meta 一并剔除（原有孤儿 meta 保留）；
    - 其他文件：标量 ``menu`` 外键指向被剔除菜单的行整行剔除（如字段权限），
      列表型 ``menu``（角色绑定、数据权限菜单）中被剔除的主键从列表中移除；其余
      业务字符串列表（如 rules / tags）不参与菜单主键剔除（避免误删业务值）。
    """

    MENU_MODEL = "system.menu"
    MENU_META_MODEL = "system.menumeta"

    def __init__(self, specs: Any = (), *, prune_empty_dirs: bool = False) -> None:
        self.specs = tuple(specs)
        #: 整包摘除时被摘包种子不进装载计划（叶子行缺席），占位目录在过滤视图里没有子行；
        #: 置 True 时空目录同样剔除（与运行期 filter_menu_queryset 同源口径）
        self.prune_empty_dirs = prune_empty_dirs
        self.hidden: frozenset[Any] = frozenset()
        self._all_meta_refs: set[Any] = set()
        self._kept_meta_refs: set[Any] = set()

    @classmethod
    def build(cls) -> Any:
        """按当前配置构造过滤器；无停用模块时返回 None（调用方走原始种子）。"""

        specs = _disabled_specs()
        if not specs:
            return None
        from .registry import resolve_modules

        return cls(specs, prune_empty_dirs=bool(resolve_modules().package_disabled))

    def compute_hidden(self, menu_rows: Any) -> frozenset[Any]:
        """按本过滤器的模块集合计算需剔除的菜单主键（口径与运行期一致）。"""

        rows = [
            (
                row["pk"],
                row["fields"].get("parent"),
                row["fields"].get("menu_type"),
                row["fields"].get("name"),
                row["fields"].get("path"),
            )
            for row in menu_rows
        ]
        return compute_hidden_menu_pks(
            rows,
            names={name for spec in self.specs for name in spec.menus},
            prefixes=permission_prefixes_of(self.specs),
            prune_empty_dirs=self.prune_empty_dirs,
        )

    def filter_rows(self, model_label: str, rows: list[Any]) -> list[Any]:
        if model_label == self.MENU_MODEL:
            # 懒计算隐藏集合：调用方（种子装配/硬裁剪命令）无需关心调用顺序
            if not self.hidden:
                self.hidden = self.compute_hidden(rows)
            kept = [row for row in rows if row["pk"] not in self.hidden]
            self._all_meta_refs = {row["fields"].get("meta") for row in rows if row["fields"].get("meta")}
            self._kept_meta_refs = {row["fields"].get("meta") for row in kept if row["fields"].get("meta")}
            return kept

        if model_label == self.MENU_META_MODEL:
            dropped = self._all_meta_refs - self._kept_meta_refs
            return [row for row in rows if row["pk"] not in dropped]

        kept = []
        for row in rows:
            fields = row["fields"]
            menu_ref = fields.get("menu")
            # 只处理名为 menu 的关联字段：标量 menu 外键（如字段权限）指向被剔除菜单 → 整行剔除；
            # 列表型 menu（角色/数据权限到 Menu 的 m2m）逐项移除被隐藏主键。其余业务字符串
            # 列表（rules/tags 等）即使值偶然等于菜单主键也不得误删。
            if isinstance(menu_ref, str) and menu_ref in self.hidden:
                continue
            if isinstance(menu_ref, list):
                remaining = [item for item in menu_ref if not (isinstance(item, str) and item in self.hidden)]
                if len(remaining) != len(menu_ref):
                    fields["menu"] = remaining
            kept.append(row)
        return kept
