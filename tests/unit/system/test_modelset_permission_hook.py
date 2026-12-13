# -*- coding: utf-8 -*-
"""modelset 权限钩子宿主覆写对账守护。

``ChangeRolePermissionAction.assert_can_change_permissions`` 默认放行，宿主
ViewSet 必须按对象级策略覆写；本测试静态对账「所有混入该 mixin 的具体
ViewSet 都覆写了钩子」，防止未来新宿主静默漏覆写（漏写 = 对象级授权缺位）。
"""

import pytest
from rest_framework.exceptions import ValidationError

from system.services.modelset import ChangeRolePermissionAction


def _all_subclasses(base: type) -> list[type]:
    found: list[type] = []
    stack = list(base.__subclasses__())
    while stack:
        cls = stack.pop()
        stack.extend(cls.__subclasses__())
        found.append(cls)
    return found


class TestPermissionHookOverride:
    def test_all_hosts_override_permission_hook(self):
        # 显式导入全部已知宿主模块（单跑本文件时 URLconf 不一定全量加载，
        # __subclasses__ 只能看到已导入的类；新宿主要同步登记到这里）
        import identity.views.admin.dept  # noqa: F401
        import identity.views.admin.user  # noqa: F401

        hosts = [
            cls
            for cls in _all_subclasses(ChangeRolePermissionAction)
            # 下划线私有命名是测试桩 / 内部辅助类（如 test_search_columns_sortable
            # 的 _PrefixedOrderingViewSet），不是生产宿主
            if not cls.__name__.startswith("_")
        ]
        assert hosts, "应至少发现一个宿主 ViewSet"
        missing = [cls.__qualname__ for cls in hosts if "assert_can_change_permissions" not in cls.__dict__]
        assert not missing, f"混入 ChangeRolePermissionAction 但未覆写授权目标校验钩子: {missing}"

    def test_default_hook_is_passthrough_contract(self):
        """默认放行是 mixin 契约（宿主按对象级策略覆写），docstring 必须声明。"""
        import inspect

        doc = inspect.getdoc(ChangeRolePermissionAction.assert_can_change_permissions) or ""
        assert "覆写" in doc or "override" in doc.lower()


@pytest.mark.django_db
class TestScopedAssignments:
    """empower 赋值的主键入参归一：坏主键按越权拒绝（不是 500），大写 UUID 不误判。"""

    @staticmethod
    def _deny_message() -> str:
        from django.utils.translation import gettext as gettext_now

        return str(gettext_now("Some roles are outside your data scope"))

    def test_malformed_pk_rejected_with_readable_error(self, superuser):
        from identity.services import UserRole
        from system.services.modelset import _scoped_assignments

        with pytest.raises(ValidationError) as exc_info:
            _scoped_assignments(UserRole, ["not-a-uuid"], superuser, self._deny_message())
        assert self._deny_message() in str(exc_info.value)

    def test_uppercase_uuid_is_normalized(self, superuser):
        """大写 UUID 指向同一行：归一后按字符串比较不再误判为越权。"""
        from identity.services import UserRole
        from system.services.modelset import _scoped_assignments

        role = UserRole.objects.create(name="归一测试角色", code="normalize_test_role")
        result = _scoped_assignments(UserRole, [str(role.pk).upper()], superuser, self._deny_message())
        assert result == {role.pk}
