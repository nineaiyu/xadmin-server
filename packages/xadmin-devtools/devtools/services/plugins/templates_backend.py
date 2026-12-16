#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件脚手架：后端包模板（``string.Template`` 文本，占位符 ``$name``）。

模板形态对齐活样本 ``examples/plugins/xadmin-demo-plugin``；与
``_generate_crud`` 的 ``[[name]]`` 行块模板不同，这里产物含大量 ``{}``（Python）
与 ``{{ }}``（Vue），故用 ``$`` 占位符、不用 ``str.format`` / Django 模板语法。

导入块由调用方按 isort 口径预先排好（``$imports``）：插件包名各不相同，
固定写死 ``from common...`` 与 ``from <包>...`` 的先后会因名字首字母而漂移。
"""

APPS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件 AppConfig：应用装配入口（INSTALLED_APPS 路径）。

装配链：宿主 ``config.yml`` 的 ``XADMIN_APPS`` 追加 ``$package`` 后，
``server/settings/apps.py::build_installed_apps`` 把它装配进 INSTALLED_APPS；
``config.py::URLPATTERNS`` 的路由随之自动注入，``modules.py`` 的模块声明自动进入清单。

需要精确控制注入时序（如内核契约注入）时写在 ``ready()`` 里：它先于
``common.apps.CommonConfig.ready()`` 执行，注入即刻生效。
"""

$imports


class $config_class(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "$package"
    verbose_name = "$display_name"

    def ready(self) -> None:
        """插件装配完成后的钩子（当前无契约注入，按需在此注册）。"""
'''

CONFIG_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""宿主接线声明（二开扩展点）：``URLPATTERNS`` 由宿主 ``server/urls.py`` 自动注入。

注入条件：本 app 出现在 ``config.yml`` 的 ``XADMIN_APPS`` 中。新增前缀还会被自动并入
``PERMISSION_SHOW_PREFIX``（权限点可见性前缀）与 ``PERMISSION_DATA_AUTH_APPS``
（数据权限候选 app），与业务 app 完全同通路。
"""

$imports

# 路由配置：app 注册进 XADMIN_APPS 后自动注入到总路由（无需改宿主 urls.py）
URLPATTERNS = [
    path("api/$package/", include("$package.urls")),
]

# 请求白名单（正则，免登录可访问）：本插件无匿名端点
PERMISSION_WHITE_REURL: list[str] = []
'''

MODULES_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""功能模块声明（二开扩展点）：包内提供 ``MODULES`` 元组即随安装自动进入模块清单。

发现路径：``common/core/modules/registry.py::discovered_modules`` 遍历已安装 app 的
``{app}.modules``，读取模块级 ``MODULES``；导入失败只告警跳过（扩展点故障不拖垮内核启动）。

声明进入清单后与内置模块同待遇：发行预设（core / standard / full）按 ``level``
决定默认开关；六层裁剪（请求 404 / WS 4404 / 菜单权限点隐藏 / 任务跳过 / 种子过滤 /
缓存失效）统一生效；``depends`` 未满足时启动期 fail-fast。
"""

$imports

MODULES = (
    ModuleSpec(
        "$module_id",
        "$display_name",
        OPTIONAL,
        # 菜单根 name（与 seeds/menu.json 的页面菜单 name 一致）：覆盖其全部后代菜单与权限点
        menus=("$component",),
        note="$display_name 插件（optional：仅 full 预设默认开启）",
    ),
)
'''

MODELS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件自有模型（示例模型：演示「插件表」的完整链路）。

二开数据面约定：

- 继承框架内核的抽象基类（``DbAuditModel`` 带 creator / created_time / updated_time），
  审计字段、软删除、回收站等能力与业务 app 同源；
- 迁移放在插件包内（``migrations/``），由插件维护者自行演进，与宿主迁移链解耦
  （宿主只执行 ``python manage.py migrate $package``）；
- 跨 app 外键请引用内核提供的抽象或经 ``<app>.services`` 契约层，避免模块级耦合。
"""

$imports


class PluginNote(DbAuditModel):
    """插件便签：示例模型（模型 → 迁移 → 序列化器 → ViewSet → 菜单权限点）。"""

    title = models.CharField(verbose_name="标题", max_length=100)
    content = models.TextField(verbose_name="内容", blank=True, default="")
    is_active = models.BooleanField(verbose_name="是否启用", default=True)

    class Meta:
        verbose_name = "插件便签"
        verbose_name_plural = verbose_name
        ordering = ("pk",)

    def __str__(self) -> str:
        return str(self.title)
'''

MODELS_PLACEHOLDER = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件自有模型（骨架为空：需要数据面时在此声明）。

生成示例模型与 CRUD：``python manage.py xadmin package create <插件名> --with-demo-model``。
手写模型时的约定：

- 继承内核抽象基类（``common.plugin_sdk.DbAuditModel`` 等）：审计字段与软删除能力同源；
- 迁移放本包 ``migrations/``，由插件自行演进（宿主只执行 ``python manage.py migrate <包名>``）；
- 建表后跑 ``python manage.py makemigrations <包名>``，并补 ``seeds/menu.json`` 的权限点
  （未入库的权限点 = 非超管恒 403）。
"""
'''

SERIALIZERS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件序列化器：与业务 app 同口径（元数据 / 字段权限 / 导入导出）。

``table_fields`` 决定前端列表列顺序与搜索区字段（不含该声明时回落 ``fields``），
``extra_kwargs`` 是关联字段（creator 等）的渲染契约——写法与业务 app 完全一致，
照抄 ``demo/serializers/book.py`` 即可。
"""

$imports


class PluginNoteSerializer(BaseModelSerializer):
    class Meta:
        model = PluginNote
        fields = ["pk", "title", "content", "is_active", "creator", "created_time", "updated_time"]
        table_fields = ["pk", "title", "is_active", "creator", "created_time"]
        extra_kwargs = {
            "pk": {"read_only": True},
            "creator": {
                "attrs": ["pk", "username"],
                "read_only": True,
                "format": "{username}({pk})",
                "input_type": "api-search-user",
            },
        }
'''

SERIALIZERS_PLACEHOLDER = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件序列化器（骨架为空：与视图一并声明）。

约定：业务模型用 ``common.plugin_sdk.BaseModelSerializer``；``Meta.table_fields``
决定前端列表列与搜索区字段（前端 RePlusPage 直接消费，页面不写列定义）。
生成示例序列化器：``python manage.py xadmin package create <插件名> --with-demo-model``。
"""
'''

VIEWS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件视图：与业务 app 同口径的 CRUD ViewSet。

要点：

- 继承 ``BaseModelSet``：一次拿到增删改查 + ``search-fields`` / ``search-columns``
  元数据端点（前端 RePlusPage 依赖它们装配搜索区与列表列）；
- 视图类 docstring 首行 = 菜单显示名（权限点同步取它做 ``MenuMeta.title``），
  详细说明下沉到空行之后、控制在 24 字以内；
- ``filterset_class`` 声明搜索字段与 ``Meta.fields``（``fields`` 第 1 项即搜索区首字段）；
- 新增 action 后同步 ``seeds/menu.json`` 权限点，否则非超管恒 403。
"""

$imports


class PluginNoteFilter(BaseFilterSet):
    title = filters.CharFilter(field_name="title", lookup_expr="icontains")

    class Meta:
        model = PluginNote
        fields = ["title", "is_active", "created_time"]


class PluginNoteViewSet(BaseModelSet):
    """插件便签"""

    queryset = PluginNote.objects.all()
    serializer_class = PluginNoteSerializer
    filterset_class = PluginNoteFilter
    ordering_fields = ["created_time", "title"]  # 表头排序声明面（未声明不下发 sortable）
    pagination_class = DynamicPageNumber(1000)
'''

VIEWS_PLACEHOLDER = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件视图（骨架为空：在此声明 ViewSet）。

约定：列表能力走 ``common.plugin_sdk.BaseModelSet``（CRUD + 元数据端点一次到手）；
视图类与 ``@action`` 方法的 docstring 首行是菜单显示名（≤24 字、不带句号）；
新增 action 必须同步 ``seeds/menu.json`` 权限点，否则非超管恒 403。
生成示例 ViewSet：``python manage.py xadmin package create <插件名> --with-demo-model``。
"""
'''

URLS_TEMPLATE = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件路由表：由 ``config.py::URLPATTERNS`` 经宿主总路由自动注入。

路径前缀 ``api/<插件 id>/`` 与内核一致，同时是模块裁剪的拦截面
（``modules.py`` 未声明 ``routes`` 时按 ``URLPATTERNS`` 前缀推导）。
"""

$imports

app_name = "$package"

router = SimpleRouter(False)  # False：去掉 URL 末尾斜线（与内核既有路由同口径）
router.register("note", PluginNoteViewSet, basename="plugin-note")

urlpatterns = [*router.urls]
'''

URLS_PLACEHOLDER = '''\
#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件路由表（骨架为空：视图就绪后在此登记）。

路由由 ``config.py::URLPATTERNS`` 经宿主总路由自动注入；路径前缀 ``api/<插件 id>/``
同时是模块裁剪的拦截面。登记写法与 ``examples/plugins/xadmin-demo-plugin`` 一致：
``router = SimpleRouter(False)`` + ``router.register("<资源>", <ViewSet>, basename="...")``。
"""

from typing import Any

urlpatterns: list[Any] = []
'''

MIGRATION_0001_TEMPLATE = """\
# Generated by `manage.py xadmin package create --with-demo-model`

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("identity", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PluginNote",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_time", models.DateTimeField(auto_now_add=True, null=True, verbose_name="Created time")),
                ("updated_time", models.DateTimeField(auto_now=True, null=True, verbose_name="Updated time")),
                ("description", models.CharField(blank=True, max_length=256, null=True, verbose_name="Description")),
                ("title", models.CharField(max_length=100, verbose_name="标题")),
                ("content", models.TextField(blank=True, default="", verbose_name="内容")),
                ("is_active", models.BooleanField(default=True, verbose_name="是否启用")),
                (
                    "creator",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        related_query_name="creator_query",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Creator",
                    ),
                ),
                (
                    "dept_belong",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        related_query_name="dept_belong_query",
                        to="identity.deptinfo",
                        verbose_name="Data ownership department",
                    ),
                ),
                (
                    "modifier",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        related_query_name="modifier_query",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Modifier",
                    ),
                ),
            ],
            options={
                "verbose_name": "插件便签",
                "verbose_name_plural": "插件便签",
                "ordering": ("pk",),
            },
        ),
    ]
"""
