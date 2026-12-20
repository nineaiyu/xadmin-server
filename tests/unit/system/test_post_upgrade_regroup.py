# -*- coding: utf-8 -*-
"""设置页重组的升级授权回填守护。

拆分「消息通知 → 通知渠道」「安全设置 → 登录安全 + 账号安全」后，自定义角色只持有
被迁移权限点时不应在升级后丢失新页面导航；无被迁移权限点的角色不应被无差别授权。
"""

import pytest

from identity.models import UserRole
from system.management.commands.post_upgrade import Command
from system.models import Menu, MenuMeta

pytestmark = pytest.mark.django_db


def _menu(name: str, menu_type: int, path: str = "", component: str = "") -> Menu:
    meta = MenuMeta.objects.create(title=name)
    return Menu.objects.create(name=name, menu_type=menu_type, path=path, component=component, meta=meta)


def _role(code: str) -> UserRole:
    return UserRole.objects.create(name=code, code=code)


def test_channel_page_backfilled_only_for_roles_with_moved_permissions():
    old_page = _menu("SettingMessage", Menu.MenuChoices.MENU, "/settings/message", "settings/message")
    new_page = _menu("SettingChannel", Menu.MenuChoices.MENU, "/settings/channel", "settings/channel")
    moved = _menu("retrieve:ImNotifySetting", Menu.MenuChoices.PERMISSION, "api/settings/notify/im$")

    role = _role("custom-channel")
    role.menu.add(old_page, moved)
    role_without_moved = _role("custom-message-only")
    role_without_moved.menu.add(old_page)
    role_without_old_page = _role("custom-permission-only")
    role_without_old_page.menu.add(moved)

    assert Command()._backfill_regrouped_page_grants() == 1
    assert role.menu.filter(pk=new_page.pk).exists()
    assert not role_without_moved.menu.filter(pk=new_page.pk).exists()
    assert not role_without_old_page.menu.filter(pk=new_page.pk).exists()
    # 幂等：再次执行不重复计数
    assert Command()._backfill_regrouped_page_grants() == 0


def test_captcha_page_backfilled_for_moved_permissions():
    """验证码页从「安全设置」独立成页：持有图片验证码权限点的角色升级后不丢入口。"""
    old_page = _menu("SettingSecurity", Menu.MenuChoices.MENU, "/settings/security/index", "settings/security/index")
    new_page = _menu("SettingCaptcha", Menu.MenuChoices.MENU, "/settings/captcha", "settings/captcha")
    moved = _menu("retrieve:SecurityCaptchaCode", Menu.MenuChoices.PERMISSION, "api/settings/captcha$")
    moved_write = _menu("partialUpdate:SecurityCaptchaCode", Menu.MenuChoices.PERMISSION, "api/settings/captcha$")

    role = _role("custom-captcha")
    role.menu.add(old_page, moved, moved_write)
    role_without_moved = _role("custom-security-only")
    role_without_moved.menu.add(old_page)
    role_without_old_page = _role("custom-captcha-permission-only")
    role_without_old_page.menu.add(moved)

    assert Command()._backfill_regrouped_page_grants() == 1
    assert role.menu.filter(pk=new_page.pk).exists()
    assert not role_without_moved.menu.filter(pk=new_page.pk).exists()
    assert not role_without_old_page.menu.filter(pk=new_page.pk).exists()
    assert Command()._backfill_regrouped_page_grants() == 0


def test_account_security_page_backfilled_for_moved_permissions():
    old_page = _menu("SettingSecurity", Menu.MenuChoices.MENU, "/settings/security/index", "settings/security/index")
    new_page = _menu(
        "SettingAccountSecurity", Menu.MenuChoices.MENU, "/settings/account-security", "settings/account-security"
    )
    moved = _menu("retrieve:SecurityRegisterAuth", Menu.MenuChoices.PERMISSION, "api/settings/register/auth$")

    role = _role("custom-account")
    role.menu.add(old_page, moved)

    assert Command()._backfill_regrouped_page_grants() == 1
    assert role.menu.filter(pk=new_page.pk).exists()


def test_plugin_page_backfilled_for_roles_with_moved_permissions():
    """运行时插件/扩展管理从「代码生成」页拆出：持有旧页面 + 被迁移权限点的角色补授新页面。"""
    old_page = _menu("SystemCodeGen", Menu.MenuChoices.MENU, "/system/codegen/index", "system/codegen/index")
    new_page = _menu("SystemPlugin", Menu.MenuChoices.MENU, "/system/plugin/index", "system/plugin/index")
    moved = _menu("list:SystemPlugin", Menu.MenuChoices.PERMISSION, "api/xadmin/plugins$")
    moved_extension = _menu(
        "install:ExtensionAdmin", Menu.MenuChoices.PERMISSION, "api/xadmin/extensions-admin/install$"
    )
    untouched_codegen = _menu("preview:SystemCodeGen", Menu.MenuChoices.PERMISSION, "api/system/codegen/preview$")

    role = _role("custom-plugin")
    role.menu.add(old_page, moved)
    role_extension = _role("custom-extension")
    role_extension.menu.add(old_page, moved_extension)
    role_codegen_only = _role("custom-codegen-only")
    role_codegen_only.menu.add(old_page, untouched_codegen)
    role_without_old_page = _role("custom-plugin-permission-only")
    role_without_old_page.menu.add(moved)

    assert Command()._backfill_regrouped_page_grants() == 2
    assert role.menu.filter(pk=new_page.pk).exists()
    assert role_extension.menu.filter(pk=new_page.pk).exists()
    assert not role_codegen_only.menu.filter(pk=new_page.pk).exists()
    assert not role_without_old_page.menu.filter(pk=new_page.pk).exists()
    # 幂等：再次执行不重复计数
    assert Command()._backfill_regrouped_page_grants() == 0


def test_dead_permission_is_cleaned_on_upgrade():
    """旧库结构对齐路径不执行本仓库数据迁移，升级流程必须兜底清理。"""
    dead = _menu("retrieve:SystemUserLoginLog", Menu.MenuChoices.PERMISSION, "api/audit/logs/login$")
    meta_pk = dead.meta_id

    Command()._remove_dead_permissions()

    assert not Menu.objects.filter(name="retrieve:SystemUserLoginLog").exists()
    assert not MenuMeta.objects.filter(pk=meta_pk).exists()
    # 幂等：再次执行不报错也不产生副作用
    Command()._remove_dead_permissions()
    assert not Menu.objects.filter(name="retrieve:SystemUserLoginLog").exists()


def test_config_cache_expiry_uses_config_wildcard(monkeypatch):
    """配置缓存键是 ``config_{px}_{CONFIG_KEY}``（px 为 system / user）：失效步骤必须
    带 ``config_*`` 通配参数命中两类命名空间（该命令参数必填，缺省会直接 CommandError）。"""
    from django.core import management

    calls: list[tuple[str, tuple]] = []
    monkeypatch.setattr(management, "call_command", lambda name, *args, **kwargs: calls.append((name, args)))

    Command().handle(skip_seed=True, skip_compile=True, skip_permissions=True, skip_field_permissions=True)

    assert ("expire_caches", ("config_*",)) in calls


def test_bind_legacy_menu_models_only_uses_role_field_tree(monkeypatch):
    """模型绑定只取 ROLE 字段树根：DATA 根绑上后会被下次同步判为陈旧删除。"""
    from types import SimpleNamespace

    import django.urls
    from django.urls import Resolver404

    from identity.models import UserInfo
    from system.models import ModelLabelField

    role_root = ModelLabelField.objects.create(
        name="identity.userinfo", label="用户", field_type=ModelLabelField.FieldChoices.ROLE
    )
    data_root = ModelLabelField.objects.create(
        name="identity.userinfo", label="用户", field_type=ModelLabelField.FieldChoices.DATA
    )
    menu = _menu("list:SystemUser", Menu.MenuChoices.PERMISSION, "api/identity/user$")

    view_class = SimpleNamespace(serializer_class=SimpleNamespace(Meta=SimpleNamespace(model=UserInfo)))
    matched = SimpleNamespace(func=SimpleNamespace(view_class=view_class))
    monkeypatch.setattr(django.urls, "resolve", lambda url: matched)
    monkeypatch.setattr(django.urls, "Resolver404", Resolver404, raising=False)

    assert Command()._bind_legacy_menu_models() == 1
    assert menu.model.filter(pk=role_root.pk).exists()
    assert not menu.model.filter(pk=data_root.pk).exists()
