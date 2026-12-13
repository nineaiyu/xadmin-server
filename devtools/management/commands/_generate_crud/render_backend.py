#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""代码生成器：后端四件套（serializers / views / urls / config）模板渲染。

产物模板外部化为同包 ``templates/backend_*.tmpl``（加载 + 填充见
:mod:`devtools.management.commands._generate_crud.templating`）；RenderMixin
按域拆分（文件行数门禁）的后端部分，组合与入口见 renderers.py。
"""

import json
from typing import TYPE_CHECKING, Any

from .templating import render_template


class RenderBackendMixin:
    """后端四件套模板渲染。"""

    if TYPE_CHECKING:  # 组合使用的兄弟 mixin（MergeMixin）提供（mixin 模式）

        def _render_imports(
            self, specs: list[tuple[str, list[tuple[str, str | None]]]], existing_names: set[str]
        ) -> list[str]: ...

        def _imported_names(self, text: str) -> set[str]: ...

        def _group_imports(self, lines: list[str], extra_first_party: frozenset[str] = frozenset()) -> list[str]: ...

    # ------------------------------------------------------------ 公共片段

    @staticmethod
    def _module_header(ctx: dict[str, Any], standalone: bool, title: str, note: str) -> list[str]:
        """模块头部：独立文件带 shebang/docstring；追加进共享文件的生成块用注释头。

        头部随「独立文件 / 生成块」两种落盘形态切换（条件片段，故留在渲染侧），
        作为 ``[[header]]`` 行块填充进各产物模板。
        """
        if not standalone:
            # 生成块内不补空行：模板在 [[imports]] 之后已留两个空行；块内 imports 为空时
            # （同一应用第二个模型的常见情形）再补一行会变成 3 个空行，ruff format 不通过
            return [f"# {ctx['verbose_name']} {title}（generate_crud 生成）：{note}"]
        return [
            "#!/usr/bin/env python",
            "# -*- coding:utf-8 -*-",
            f'"""{ctx["verbose_name"]} {title}（generate_crud 生成）。',
            "",
            note,
            '"""',
            "",
        ]

    @staticmethod
    def _render_dict_declarations(ctx: dict[str, Any], dict_fields: dict[str, Any]) -> list[str]:
        """字典绑定字段的显式声明：DictChoiceField(dict_code=...)，整型值带 value_cast=int。

        显式声明放在 class 体首、Meta 之前（与 identity/serializers/user.py 的 gender 同范式）；
        空绑定返回空列表（产物与未启用字典时逐字节一致，保证幂等）。
        """
        if not dict_fields:
            return []
        model = ctx["model"]
        integer_types = {
            "IntegerField",
            "SmallIntegerField",
            "BigIntegerField",
            "PositiveIntegerField",
            "PositiveSmallIntegerField",
            "PositiveBigIntegerField",
        }
        lines: list[str] = []
        for name, code in dict_fields.items():
            field = next((item for item in model._meta.fields if item.name == name), None)
            cast = ", value_cast=int" if field is not None and field.get_internal_type() in integer_types else ""
            lines.append(f"    {name} = DictChoiceField(dict_code={RenderBackendMixin._py_str(code)}{cast})")
        lines.append("")
        return lines

    @staticmethod
    def _render_field_declarations(ctx: dict[str, Any]) -> list[str]:
        """专用字段类声明：PhoneField / ColorField / RichTextField / StepFloatField。

        显式声明放在 class 体首、Meta 之前（与字典绑定同范式）；未选择返回空列表
        （产物与未启用时逐字节一致，保证幂等）。
        """
        declarations = ctx.get("field_declarations") or {}
        if not declarations:
            return []
        lines: list[str] = []
        for name, spec in declarations.items():
            args = ", ".join(f"{key}={RenderBackendMixin._py_value(value)}" for key, value in spec["kwargs"].items())
            lines.append(f"    {name} = {spec['class']}({args})")
        lines.append("")
        return lines

    @staticmethod
    def _render_kwargs(name: str, kwargs: dict[str, Any]) -> str:
        """extra_kwargs 条目：逐键展开 + magic trailing comma（ruff format 幂等）。"""
        lines = [f'            "{name}": {{']
        for key, value in kwargs.items():
            lines.append(f'                "{key}": {RenderBackendMixin._py_value(value)},')
        lines.append("            },")
        return "\n".join(lines)

    @staticmethod
    def _py_str(value: Any) -> str:
        """Python 字符串字面量：转义引号 / 反斜杠 / 控制字符，且选转义更少的引号。

        引号口径与 black / ruff format 一致（改用另一种引号能少转义时切换），否则含引号的
        入参会让生成物「能跑但过不了 ruff format --check」。
        """
        text = str(value)
        escaped = json.dumps(text, ensure_ascii=False)[1:-1]
        if text.count("'") < text.count('"'):
            return "'" + escaped.replace('\\"', '"').replace("'", "\\'") + "'"
        return f'"{escaped}"'

    @staticmethod
    def _py_value(value: Any) -> str:
        if isinstance(value, list):
            return "[" + ", ".join(RenderBackendMixin._py_str(item) for item in value) + "]"
        if isinstance(value, bool):
            return "True" if value else "False"
        if isinstance(value, (int, float)):
            return str(value)
        if value is None:
            return "None"
        return RenderBackendMixin._py_str(value)

    # ------------------------------------------------------------ 产物模板

    def _render_serializer_module(self, ctx: dict[str, Any], existing: str, standalone: bool) -> Any:
        dict_fields = ctx.get("dict_fields") or {}
        field_declarations = ctx.get("field_declarations") or {}
        specs: list[tuple[str, list[tuple[str, str | None]]]] = [
            ("common.core.serializers", [("BaseModelSerializer", None)]),
            (ctx["app_label"], [("models", None)]),
        ]
        if dict_fields:
            specs.append(("common.core.fields_dict", [("DictChoiceField", None)]))
        if field_declarations:
            specs.append(("common.core.fields", [(spec["class"], None) for spec in field_declarations.values()]))
        imports = self._render_imports(specs, self._imported_names(existing))
        return render_template(
            "backend_serializer.tmpl",
            {
                "header": self._module_header(
                    ctx,
                    standalone=standalone,
                    title="序列化器",
                    note="字段声明同时驱动 search-columns 元数据与前端渲染：增删字段先想清楚三层影响"
                    "（元数据 / 权限码关联模型 / 前端列），参考 docs/architecture/framework-cookbook.md。",
                ),
                "imports": self._group_imports(imports, frozenset({ctx["app_label"]})),
                "model_name": ctx["model_name"],
                "dict_declarations": self._render_dict_declarations(ctx, dict_fields),
                "field_declarations": self._render_field_declarations(ctx),
                "serializer_fields": [f'            "{name}",' for name in ctx["serializer_fields"]],
                "table_fields": [f'            "{name}",' for name in ctx["table_fields"]],
                "extra_kwargs": [self._render_kwargs(name, kwargs) for name, kwargs in ctx["extra_kwargs"].items()],
            },
        )

    def _render_views_module(self, ctx: dict[str, Any], existing: str, standalone: bool) -> Any:
        specs: list[tuple[str, list[tuple[str, str | None]]]] = [
            ("django_filters", [("rest_framework", "filters")]),
            ("common.core.filter", [("BaseFilterSet", None)]),
            ("common.core.modelset", [("BaseModelSet", None)]),
        ]
        if ctx["with_import_export"]:
            specs.append(("common.core.modelset", [("ImportExportDataAction", None)]))
        specs.extend(
            [
                (f"{ctx['app_label']}.models", [(ctx["model_name"], None)]),
                (ctx["serializer_import"], [(f"{ctx['model_name']}Serializer", None)]),
            ]
        )
        imports = self._render_imports(specs, self._imported_names(existing))
        mixins = "BaseModelSet, ImportExportDataAction" if ctx["with_import_export"] else "BaseModelSet"
        ordering = ctx.get("default_ordering")
        return render_template(
            "backend_views.tmpl",
            {
                "header": self._module_header(
                    ctx,
                    standalone=standalone,
                    title="视图",
                    note="数据权限由 BaseViewSet.get_queryset/filter_queryset 全局挂载，勿绕过；"
                    "自定义 action 的 docstring 必写（菜单与访问日志显示名取自它）。",
                ),
                "imports": self._group_imports(imports, frozenset({ctx["app_label"]})),
                "model_name": ctx["model_name"],
                "mixins": mixins,
                "verbose_name": ctx["verbose_name"],
                "filter_custom_fields": [
                    f'    {name} = filters.CharFilter(field_name="{name}", lookup_expr="icontains")'
                    for name in ctx["filter_custom_fields"]
                ],
                "filter_meta_fields": [f'            "{name}",' for name in ctx["filter_meta_fields"]],
                "default_ordering": [f'    ordering = ["{ordering}"]'] if ordering else [],
            },
        )

    def _render_urls_module(self, ctx: dict[str, Any]) -> Any:
        return render_template(
            "backend_urls.tmpl",
            {
                "verbose_name": ctx["verbose_name"],
                "view_module": ctx["view_module"],
                "model_name": ctx["model_name"],
                "app_label": ctx["app_label"],
                "router_path": ctx["router_path"],
                "basename": ctx["basename"],
            },
        )

    def _render_config(self, ctx: dict[str, Any]) -> Any:
        return render_template("backend_config.tmpl", {"app_label": ctx["app_label"]})
