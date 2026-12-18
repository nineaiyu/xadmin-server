# -*- coding: utf-8 -*-
"""packages/xadmin-common/common/core/permission.py 菜单/接口权限 与 数据权限范围（HTTP 级）单元测试。

创建菜单权限 + 数据权限规则 + 字段权限，验证普通用户访问受保护接口的行为。
注意：权限结果按用户以 24h 缓存（MagicCacheData），因此"无权限->403"和
"有权限->200"必须在不同的测试方法中验证，以免同方法内缓存污染。
"""

import pytest

from demo.models import Book
from system.models import DataPermission, FieldPermission, ModelLabelField

pytestmark = pytest.mark.django_db

BOOK_LIST_URL = "/api/demo/book"


@pytest.fixture
def upload_file(superuser):
    from file.models import UploadFile

    return UploadFile.objects.create(
        filename="cover.png", filesize=100, mime_type="image/png", md5sum="a" * 32, creator=superuser
    )


def grant_list_permission(role, menu_factory):
    menu = menu_factory("p-list", path="api/demo/book$", method="GET")
    role.menu.add(menu)
    return menu


class TestMenuPermissionHttp:
    def test_unauthenticated_returns_401(self, api_client):
        resp = api_client.get(BOOK_LIST_URL)
        assert resp.status_code == 401
        assert resp.data["code"] == 401

    def test_with_menu_permission_returns_200(self, api_client, normal_user, role, menu_factory):
        """普通用户绑定菜单权限后可访问接口（未配置数据权限时结果为空但仍 200）。"""
        grant_list_permission(role, menu_factory)
        api_client.force_authenticate(user=normal_user)
        resp = api_client.get(BOOK_LIST_URL)
        assert resp.status_code == 200
        assert resp.data["code"] == 1000
        assert resp.data["data"]["total"] == 0

    def test_without_menu_permission_returns_403(self, api_client, normal_user):
        api_client.force_authenticate(user=normal_user)
        resp = api_client.get(BOOK_LIST_URL)
        assert resp.status_code == 403
        assert resp.data["code"] == 403

    def test_method_mismatch_denied(self, api_client, normal_user, role, menu_factory):
        """仅授予 GET 菜单权限，POST 请求应被拒绝。"""
        grant_list_permission(role, menu_factory)
        api_client.force_authenticate(user=normal_user)
        resp = api_client.post(BOOK_LIST_URL, {}, format="json")
        assert resp.status_code == 403
        assert resp.data["code"] == 403


class TestDataPermissionHttpScope:
    def test_user_sees_only_own_records(self, api_client, normal_user, role, menu_factory, superuser, upload_file):
        """接口权限 + 数据权限 + 字段权限联动：普通用户只能看到自己名下的书籍。"""
        menu = grant_list_permission(role, menu_factory)

        dp = DataPermission.objects.create(
            name="own",
            rules=[{"table": "demo.book", "field": "admin", "type": "value.user.id", "value": "*", "match": "exact"}],
        )
        normal_user.rules.add(dp)

        model_field = ModelLabelField.objects.create(
            name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
        )
        children = [
            ModelLabelField.objects.create(
                name=n, label=n, parent=model_field, field_type=ModelLabelField.FieldChoices.ROLE
            )
            for n in ["pk", "name", "isbn"]
        ]
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(*children)

        Book.objects.create(name="别人的书", isbn="i1", author="a", admin=superuser, admin2=superuser, file=upload_file)
        my_book = Book.objects.create(
            name="我的书", isbn="i2", author="a", admin=normal_user, admin2=normal_user, file=upload_file
        )

        api_client.force_authenticate(user=normal_user)
        resp = api_client.get(BOOK_LIST_URL)
        assert resp.status_code == 200
        assert resp.data["data"]["total"] == 1
        results = resp.data["data"]["results"]
        assert results[0]["pk"] == my_book.pk
        # 字段权限裁剪：仅暴露授权的 pk/name/isbn
        assert set(results[0].keys()) == {"pk", "name", "isbn"}


class TestSharedPathPermissionSelection:
    """同一 path+method 多权限码：主权限点确定、字段权限取并集。"""

    @staticmethod
    def _grant(role, *menus):
        from django.core.cache import cache as django_cache

        role.menu.add(*menus)
        django_cache.clear()

    def test_primary_code_uses_explicit_priority(self, normal_user, role, menu_factory):
        from common.core.permission import get_user_permission

        lower = menu_factory("retrieve:SettingWatermark", path="api/settings/basic$", method="GET")
        higher = menu_factory("retrieve:SettingBasic", path="api/settings/basic$", method="GET")
        # 故意先加低优先级码：主权限点选择不得依赖创建/查询顺序
        self._grant(role, lower, higher)

        data = get_user_permission(normal_user, "GET")
        assert data["api/settings/basic$"][0] == higher.pk

    def test_menus_returns_every_held_code(self, normal_user, role, menu_factory):
        from common.core.permission import get_user_permission_menus

        menus = [
            menu_factory(name, path="api/audit/logs/operation$", method="GET")
            for name in ("list:SystemOperationLog", "changeHistory:SystemUser", "changeHistory:SystemDept")
        ]
        self._grant(role, *menus)

        entries = get_user_permission_menus(normal_user, "GET")["api/audit/logs/operation$"]
        assert {name for _pk, name, _model in entries} == {
            "list:SystemOperationLog",
            "changeHistory:SystemUser",
            "changeHistory:SystemDept",
        }

    def test_field_permissions_are_union_of_shared_codes(self, normal_user, role, menu_factory):
        from common.core.permission import get_user_field_queryset_for_menus
        from system.models import FieldPermission, ModelLabelField

        basic = menu_factory("retrieve:SettingBasic", path="api/settings/basic$", method="GET")
        watermark = menu_factory("retrieve:SettingWatermark", path="api/settings/basic$", method="GET")
        self._grant(role, basic, watermark)

        parent = ModelLabelField.objects.create(
            name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
        )
        name_field = ModelLabelField.objects.create(
            name="name", label="名称", parent=parent, field_type=ModelLabelField.FieldChoices.ROLE
        )
        isbn_field = ModelLabelField.objects.create(
            name="isbn", label="ISBN", parent=parent, field_type=ModelLabelField.FieldChoices.ROLE
        )
        FieldPermission.objects.create(role=role, menu=basic).field.add(name_field)
        FieldPermission.objects.create(role=role, menu=watermark).field.add(isbn_field)

        merged = get_user_field_queryset_for_menus(normal_user, [basic.pk, watermark.pk])
        assert merged["demo.book"] == {"name", "isbn"}


class TestSharedMethodFallback:
    """单 action 绑定多方法时的权限点回退：仅 app 声明的「读写同权」端点放行。

    未声明端点（grants / thresholds / rules 的 GET+PUT）读权限码不得经兄弟方法
    回退提权为写权限码（fail-closed）；已声明端点（im-binding / members / command）
    保持「一个权限码管读写」的语义。
    """

    @staticmethod
    def _grant(role, *menus):
        from django.core.cache import cache as django_cache

        role.menu.add(*menus)
        django_cache.clear()

    def test_undeclared_endpoint_does_not_fall_back(self, api_client, normal_user, role, menu_factory):
        """grants：仅授予 GET 码的用户 PUT 必须拒绝（全量替换授权规则是写操作）。"""
        from identity.models import ApiApplication

        application = ApiApplication.objects.create(
            name="sec-app",
            client_id="sec-client-id",
            client_secret_hash="x" * 64,
            client_secret_prefix="sec",
            creator=normal_user,
        )
        menu = menu_factory(
            "listGrants:IntegrationApiApp",
            path="api/identity/api-applications/(?P<pk>[^/.]+)/grants$",
            method="GET",
        )
        self._grant(role, menu)
        api_client.force_authenticate(user=normal_user)
        resp = api_client.put(f"/api/identity/api-applications/{application.pk}/grants", {}, format="json")
        assert resp.status_code == 403

    def test_undeclared_thresholds_put_requires_own_code(self, api_client, normal_user, role, menu_factory):
        """thresholds：仅 GET 码的 PUT 拒绝（改告警阈值可静默关闭告警）。"""
        menu = menu_factory("thresholds:SystemMonitor", path="api/system/monitor/thresholds$", method="GET")
        self._grant(role, menu)
        api_client.force_authenticate(user=normal_user)
        resp = api_client.put("/api/system/monitor/thresholds", {}, format="json")
        assert resp.status_code == 403

    def test_rules_put_with_independent_code_passes(self, api_client, normal_user, role, menu_factory):
        """rules：写权限点拆分后，持 updateRules 码的 PUT 通过权限层（空载荷落业务校验）。"""
        get_menu = menu_factory("rules:SecurityCaptchaRisk", path="api/settings/captcha/risk/rules$", method="GET")
        put_menu = menu_factory(
            "updateRules:SecurityCaptchaRisk", path="api/settings/captcha/risk/rules$", method="PUT"
        )
        self._grant(role, get_menu, put_menu)
        api_client.force_authenticate(user=normal_user)
        resp = api_client.put("/api/settings/captcha/risk/rules", {}, format="json")
        assert resp.status_code != 403

    def test_rules_put_with_read_code_only_denied(self, api_client, normal_user, role, menu_factory):
        """rules：仅持 GET 码的 PUT 拒绝（此前经回退放行，属读写共码）。"""
        menu = menu_factory("rules:SecurityCaptchaRisk", path="api/settings/captcha/risk/rules$", method="GET")
        self._grant(role, menu)
        api_client.force_authenticate(user=normal_user)
        resp = api_client.put("/api/settings/captcha/risk/rules", {}, format="json")
        assert resp.status_code == 403

    def test_declared_rw_shared_endpoint_still_falls_back(self, api_client, normal_user, role, menu_factory):
        """im-binding：声明过「读写同权」的端点保留回退——仅 GET 码也能 POST 代录。"""
        menu = menu_factory("imBinding:SystemUser", path="api/identity/user/(?P<pk>[^/.]+)/im-binding$", method="GET")
        self._grant(role, menu)
        api_client.force_authenticate(user=normal_user)
        resp = api_client.post(
            f"/api/identity/user/{normal_user.pk}/im-binding",
            {"provider": "dingtalk", "subject": "sec-union-1"},
            format="json",
        )
        assert resp.status_code != 403


def test_every_duplicate_seed_permission_is_registered():
    """所有 seeds 中重复的 (path, method) 必须在视图声明处登记（注册表为唯一事实源）。

    运行时按 path 建字典只能保留一个权限点；未登记的共享端点会退化为按码名排序，
    字段权限上下文与数据权限菜单上下文都不可预期。新增共享权限点必须在视图上用
    ``@shared_permissions`` 声明（含该端点下的全部权限码）；兼容期兜底表
    ``SHARED_PERMISSION_PRIORITY`` 只服务「URLconf 尚未装载」的离线扫描，
    允许注册表有而表无，重叠项的主权限点顺序必须一致。
    """
    import json
    from collections import defaultdict
    from pathlib import Path

    from django.conf import settings

    # 注册表由视图模块导入时填充：显式导入四组声明方，避免依赖测试执行顺序
    from audit.views.admin.operationlog import OperationLogViewSet  # noqa: F401
    from common.core.permission import SHARED_PERMISSION_PRIORITY
    from common.core.permission_meta import SHARED_PERMISSION_REGISTRY, normalize_shared_path
    from settings.views.basic import BasicSettingViewSet  # noqa: F401
    from task.views.task import TaskExecutionViewSet  # noqa: F401

    root = Path(settings.PROJECT_DIR)
    ignored_parts = {".venv", "node_modules", "_delete", "dist"}
    seed_files = [path for path in root.rglob("seeds/menu.json") if not ignored_parts & set(path.parts)]
    seed_files.append(root / "loadjson/menu.json")

    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for path in seed_files:
        if not path.exists():
            continue
        for row in json.loads(path.read_text(encoding="utf-8")):
            fields = row.get("fields", {})
            if fields.get("menu_type") == 2 and fields.get("is_active", True):
                groups[(str(fields.get("path")), str(fields.get("method")))].append(str(fields.get("name")))
    duplicates = {key: names for key, names in groups.items() if len(names) > 1}

    stale = set(SHARED_PERMISSION_PRIORITY) - set(duplicates)
    assert not stale, f"SHARED_PERMISSION_PRIORITY 存在失效登记（seeds 已无重复码）: {sorted(stale)}"

    declared = {
        (normalize_shared_path(path), method.upper()): spec
        for (path, method), spec in SHARED_PERMISSION_REGISTRY.items()
    }
    missing_views = {(normalize_shared_path(path), method.upper()) for path, method in duplicates} - set(declared)
    assert not missing_views, f"共享权限点未在视图声明处登记: {sorted(missing_views)}"
    for key, names in duplicates.items():
        normalized = (normalize_shared_path(key[0]), key[1].upper())
        spec = declared[normalized]
        # 允许声明面包含演示/二开应用的共享码（只要求种子内全部码均被登记）
        assert set(names) <= set(spec.priority), (
            f"{key} 的视图声明未覆盖全部权限码：seeds={sorted(names)} declared={sorted(spec.priority)}"
        )
    # 兜底表只约束重叠项：允许注册表新增而表未跟进（离线扫描按码名排序兜底）
    for key, priority in SHARED_PERMISSION_PRIORITY.items():
        normalized = (normalize_shared_path(key[0]), key[1].upper())
        spec = declared.get(normalized)
        assert spec is not None, f"兜底表登记项在视图声明注册表中缺失: {key}"
        # 兜底表只覆盖存量码；声明注册表可在末尾追加演示/二开码
        assert spec.priority[: len(priority)] == priority, (
            f"{key} 的视图声明与兜底表顺序不一致：declared={spec.priority} table={priority}"
        )


class TestAuthPolicyExtension:
    """标准扩展点 core.auth.policy 的宿主消费点（IsAuthenticated 授权策略评估）。"""

    @pytest.fixture(autouse=True)
    def _reset_extensions(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    @staticmethod
    def _register(cid, provider, **kwargs):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import AUTH_POLICY_POINT

        return get_extension_hub().register(AUTH_POLICY_POINT, cid, provider, **kwargs)

    def test_explicit_false_denies_even_superuser(self, api_client, superuser):
        seen = {}

        def deny(subject, action, resource, context=None):
            seen.update(subject=subject, action=action, resource=resource, context=context)
            return False

        self._register("unit.policy_deny", deny)
        api_client.force_authenticate(user=superuser)
        response = api_client.get(BOOK_LIST_URL)
        assert response.status_code == 403
        assert seen["subject"] == superuser
        assert seen["action"] == "GET"
        assert seen["resource"] == BOOK_LIST_URL
        assert seen["context"]["request"] is not None
        assert "view" in seen["context"]

    def test_deny_string_also_denies(self, api_client, superuser):
        self._register("unit.policy_deny_str", lambda subject, action, resource, context=None: "deny")
        api_client.force_authenticate(user=superuser)
        assert api_client.get(BOOK_LIST_URL).status_code == 403

    @pytest.mark.parametrize("decision", [True, "allow", None, "abstain"])
    def test_allow_none_abstain_do_not_deny(self, api_client, superuser, decision):
        self._register("unit.policy_allow", lambda subject, action, resource, context=None, _d=decision: _d)
        api_client.force_authenticate(user=superuser)
        assert api_client.get(BOOK_LIST_URL).status_code == 200

    def test_provider_exception_fails_closed(self, api_client, superuser):
        def broken(subject, action, resource, context=None):
            raise RuntimeError("policy boom")

        self._register("unit.policy_broken", broken)
        api_client.force_authenticate(user=superuser)
        assert api_client.get(BOOK_LIST_URL).status_code == 403

    def test_unregister_restores_access(self, api_client, superuser):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import AUTH_POLICY_POINT

        self._register("unit.policy_toggle", lambda subject, action, resource, context=None: False)
        api_client.force_authenticate(user=superuser)
        assert api_client.get(BOOK_LIST_URL).status_code == 403
        get_extension_hub().unregister(AUTH_POLICY_POINT, "unit.policy_toggle")
        assert api_client.get(BOOK_LIST_URL).status_code == 200

    def test_no_contribution_keeps_builtin_behavior(self, api_client, normal_user):
        """无贡献时不引入额外拒绝（普通用户无权限仍按原口径 403，超管 200）。"""
        api_client.force_authenticate(user=normal_user)
        assert api_client.get(BOOK_LIST_URL).status_code == 403
