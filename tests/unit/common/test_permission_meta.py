# -*- coding: utf-8 -*-
"""packages/xadmin-common/common/core/permission_meta.py 单元测试（子 action 权限口径注册表）。

覆盖：两档语义登记、正则编译与缓存、装饰器默认命名（与 DRF 同规则）、
二开扩展场景（自注册后缀不改权限核心类）。
"""

import pytest

from common.core import permission_meta


@pytest.fixture(autouse=True)
def _isolate_registry():
    """注册表是「导入期状态」：装饰器随视图模块导入执行一次，清空后不可通过
    重新触发 URLconf 恢复（模块已缓存于 sys.modules）。因此用例隔离只移除
    本用例新增的后缀与声明，绝不整体清空。"""
    before_shared = set(permission_meta.SHARED_LIST_SUFFIXES)
    before_fallback = set(permission_meta.PARENT_FALLBACK_SUFFIXES)
    before_shared_permissions = dict(permission_meta.SHARED_PERMISSION_REGISTRY)
    yield
    permission_meta.SHARED_LIST_SUFFIXES -= before_shared
    permission_meta.SHARED_LIST_SUFFIXES |= before_shared
    permission_meta.PARENT_FALLBACK_SUFFIXES -= before_fallback
    permission_meta.PARENT_FALLBACK_SUFFIXES |= before_fallback
    permission_meta.SHARED_PERMISSION_REGISTRY.clear()
    permission_meta.SHARED_PERMISSION_REGISTRY.update(before_shared_permissions)


def test_framework_default_suffixes_registered():
    """框架默认口径随 URLconf 装载注册（demo 视图/表单/联想/导入导出）。"""
    from django.urls import get_resolver

    _ = get_resolver().url_patterns  # 触发视图模块导入 → 装饰器执行
    assert {"search-columns", "suggestions", "available-forms", "user-options"} <= permission_meta.SHARED_LIST_SUFFIXES
    assert {"export-data", "export-async", "import-data", "import-headers", "import-validate", "import-async"} <= (
        permission_meta.PARENT_FALLBACK_SUFFIXES
    )


def test_shared_list_pattern_strips_suffix_once():
    permission_meta.register_shared_list("search-columns")
    pattern = permission_meta.shared_list_pattern()
    assert pattern.sub("", "/api/demo/book/search-columns", count=1) == "/api/demo/book"
    # 不以后缀结尾的 URL 不剥（与历史 $ 锚定语义一致）
    assert pattern.sub("", "/api/demo/book/search-columns/1", count=1) == "/api/demo/book/search-columns/1"
    assert pattern.sub("", "/api/demo/book", count=1) == "/api/demo/book"


def test_parent_fallback_pattern():
    permission_meta.register_parent_fallback("import-data")
    pattern = permission_meta.parent_fallback_pattern()
    m = pattern.search("/api/demo/book/import-data")
    assert m
    assert "/api/demo/book/import-data"[: m.start()] == "/api/demo/book"


def test_decorator_registers_and_still_returns_action():
    """装饰器登记后仍返回 DRF action 包装结果（url_path 缺省与方法名同规则）。"""
    decorator = permission_meta.shared_list_action(methods=["get"], detail=False)

    @decorator
    def my_custom_action(self, request):
        return None

    # DRF 的缺省 url_path 就是方法名（不替换下划线），登记必须与路由一致
    assert "my_custom_action" in permission_meta.SHARED_LIST_SUFFIXES
    assert getattr(my_custom_action, "url_path", None) == "my_custom_action"
    assert getattr(my_custom_action, "mapping", None) is not None  # DRF action 包装结果（映射方法表）


def test_custom_suffix_extends_without_touching_core():
    """二开场景：新子 action 自行登记后，解析口径立即生效——无需改权限核心类。"""
    permission_meta.register_shared_list("region-stats")
    pattern = permission_meta.shared_list_pattern()
    assert pattern.sub("", "/api/crm/customer/region-stats", count=1) == "/api/crm/customer"


def test_shared_permissions_declares_priority_and_field_groups():
    """类装饰器：按方法登记优先级与字段面分组，路径归一后可按 $ 形式查询。"""

    class _View:
        def get_fields(self):
            return {"NAME": 1, "FRONT_END_WEB_WATERMARK_TEXT": 2}

    @permission_meta.shared_permissions(
        path="/api/demo/shared/",
        methods={"GET": ("list:Demo", "retrieve:Demo"), "PATCH": ("partialUpdate:Demo",)},
        field_groups={"PATCH": lambda view: {"partialUpdate:Demo": set(view.get_fields())}},
    )
    class DemoView:
        pass

    assert DemoView.shared_permission_path == "api/demo/shared"
    assert permission_meta.shared_priority("api/demo/shared$", "get") == ("list:Demo", "retrieve:Demo")
    assert permission_meta.shared_priority("api/demo/shared", "PATCH") == ("partialUpdate:Demo",)
    assert permission_meta.shared_priority("api/other", "GET") is None

    class _Request:
        path = "/api/demo/shared"

    view = _View()
    view.request = _Request()
    assert permission_meta.shared_field_groups(view, "PATCH") == {
        "partialUpdate:Demo": {"NAME", "FRONT_END_WEB_WATERMARK_TEXT"}
    }
    assert permission_meta.shared_field_groups(view, "GET") == {}


def test_shared_permission_method_decorator_registers_action():
    """方法装饰器：声明即登记（同一 path+method 的冲突声明 fail-fast）。"""

    @permission_meta.shared_permission(path="api/demo/item", method="GET", priority=("list:DemoItem",))
    def list_items(self, request):
        return None

    assert permission_meta.shared_priority("api/demo/item$", "GET") == ("list:DemoItem",)
    with pytest.raises(ValueError, match="duplicate shared permission declaration"):

        @permission_meta.shared_permission(path="api/demo/item", method="GET", priority=("other:DemoItem",))
        def another(self, request):
            return None
