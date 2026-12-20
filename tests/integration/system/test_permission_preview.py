# -*- coding: utf-8 -*-
"""权限可视化端点集成测试：GET /api/identity/user|role/{pk}/preview 与 POST preview/trial。

覆盖：认证边界（401）/ 接口权限（403 垂直越权、方法与路径精确匹配）/ 三层数据正确性 /
规则解码文案 / 数据权限分组（个人 + 部门祖先链）/ 缓存旁路（授权后立即可见）/
试算（白名单、菜单上下文校验、count+sql、样本行、授权诊断、草稿多菜单、超管旁路）/
字段权限试算（未配置=裁空、草稿并集、注册表校验、菜单可见性、超管旁路）/
角色预览（含持有用户水平越权过滤）。

约定（与越权矩阵一致）：权限结果按用户+方法缓存 24h，授权布置在首个请求前完成；
preview 取数直查 DB，故"先请求后补授权"用例用于验证缓存旁路。
"""

import json

import pytest

from demo.models import Book
from system.models import DataPermission, FieldPermission, ModelLabelField, ModeTypeAbstract

pytestmark = pytest.mark.django_db

PREVIEW_PATH = "api/identity/user/(?P<pk>[^/.]+)/preview$"
TRIAL_PATH = "api/identity/user/(?P<pk>[^/.]+)/preview/trial$"
ROLE_PREVIEW_PATH = "api/identity/role/(?P<pk>[^/.]+)/preview$"


def preview_url(user) -> str:
    return f"/api/identity/user/{user.pk}/preview"


def trial_url(user) -> str:
    return f"/api/identity/user/{user.pk}/preview/trial"


def role_preview_url(role) -> str:
    return f"/api/identity/role/{role.pk}/preview"


def grant_preview_menus(role, menu_factory, with_trial=True):
    """授予用户页 preview（GET）与 previewTrial（POST）权限码。"""
    preview_menu = menu_factory(name="preview:SystemUser", path=PREVIEW_PATH, method="GET")
    role.menu.add(preview_menu)
    if with_trial:
        trial_menu = menu_factory(name="previewTrial:SystemUser", path=TRIAL_PATH, method="POST")
        role.menu.add(trial_menu)
    return preview_menu


def make_user_self_scope(name="仅本人用户"):
    """system.user 模型「仅本人」数据权限（field=pk 精确匹配本人行）。"""
    return DataPermission.objects.create(
        name=name,
        rules=[{"table": "identity.userinfo", "field": "pk", "type": "value.user.id", "value": "*", "match": "exact"}],
    )


def make_book_registry():
    """demo.book 数据权限注册表根节点（试算白名单）。"""
    return ModelLabelField.objects.create(name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.DATA)


def make_owner_book_permission(name="仅本人书籍"):
    return DataPermission.objects.create(
        name=name,
        rules=[{"table": "demo.book", "field": "admin", "type": "value.user.id", "value": "*", "match": "exact"}],
    )


@pytest.fixture
def books(superuser, normal_user):
    """(他人的书, 自己的书)：以 admin 字段判定归属（Book.file 为必填 FK）。"""
    from file.models import UploadFile

    upload = UploadFile.objects.create(
        filename="cover.png", filesize=100, mime_type="image/png", md5sum="a" * 32, creator=superuser
    )
    other = Book.objects.create(
        name="别人的书", isbn="other-1", author="a", admin=superuser, admin2=superuser, file=upload
    )
    own = Book.objects.create(
        name="自己的书", isbn="own-1", author="a", admin=normal_user, admin2=normal_user, file=upload
    )
    return other, own


# ---------- 认证边界 / 接口权限 ----------


def test_preview_anonymous_401(api_client, normal_user):
    response = api_client.get(preview_url(normal_user))
    assert response.status_code == 401


def test_preview_without_code_403(api_client, normal_user):
    """无 preview 权限码的管理端请求 → 403（垂直越权，M03 抄法）。"""
    api_client.force_authenticate(user=normal_user)
    response = api_client.get(preview_url(normal_user))
    assert response.status_code == 403


def test_trial_requires_own_code(api_client, normal_user, role, menu_factory):
    """仅授 preview（GET）码时打 trial（POST）→ 403（路径 $ 锚定，方法精确匹配）。"""
    grant_preview_menus(role, menu_factory, with_trial=False)
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(trial_url(normal_user), {"model": "system.user"}, format="json")
    assert response.status_code == 403


# ---------- 用户预览：契约与三层数据 ----------


def test_superuser_preview_contract(auth_client, normal_user):
    response = auth_client.get(preview_url(normal_user))
    assert response.status_code == 200
    data = response.data["data"]
    assert data["user"]["username"] == "zhangsan"
    assert data["user"]["roles"][0]["code"] == "common"
    # normal_user 的角色未授权任何菜单 → 空树/空码，契约字段齐全
    assert data["menu_tree"] == []
    assert data["api_permissions"] == []
    for key in ("enabled", "has_any_grant", "personal", "dept_chain", "semantic_note"):
        assert key in data["data_permissions"]
    assert data["data_permissions"]["has_any_grant"] is False
    assert data["field_permissions"] == []
    assert set(data["summary"]) == {"menu_count", "api_code_count", "data_permission_count", "field_permission_count"}


def test_preview_self_with_code(api_client, normal_user, role, menu_factory):
    """授 preview 码 + system.user 仅本人数据权限 → 可预览自己且个人授权出现在明细中。"""
    grant_preview_menus(role, menu_factory, with_trial=False)
    normal_user.rules.add(make_user_self_scope())
    api_client.force_authenticate(user=normal_user)
    response = api_client.get(preview_url(normal_user))
    assert response.status_code == 200
    data = response.data["data"]
    assert data["user"]["pk"] == str(normal_user.pk)
    personal = data["data_permissions"]["personal"]
    assert len(personal) == 1
    assert personal[0]["rules"][0]["type_text"] == "目标用户本人"
    assert normal_user.username in personal[0]["rules"][0]["value_text"]
    assert data["api_permissions"][0]["code"] == "preview:SystemUser"
    assert data["api_permissions"][0]["method"] == "GET"


def test_preview_superuser_bypass_flag(auth_client, superuser):
    response = auth_client.get(preview_url(superuser))
    assert response.status_code == 200
    data = response.data["data"]
    assert data["user"]["is_superuser"] is True
    assert data["data_permissions"]["superuser_bypass"] is True


def test_user_preview_role_grants_endpoint(auth_client, normal_user, role):
    """用户预览：角色绑定的数据权限出现在 role_grants 并计入摘要与 has_any_grant。"""
    grant = make_owner_book_permission("角色数据规则")
    role.rules.add(grant)

    response = auth_client.get(preview_url(normal_user))
    assert response.status_code == 200, response.data
    data = response.data["data"]
    role_grants = data["data_permissions"]["role_grants"]
    assert len(role_grants) == 1
    item = role_grants[0]
    assert item["role"]["code"] == "common"
    assert item["effective"] is True
    assert len(item["permissions"]) == 1
    permission = item["permissions"][0]
    assert permission["name"] == "角色数据规则"
    assert permission["rules"][0]["value_text"] == "角色成员本人（各自）"
    assert data["data_permissions"]["has_any_grant"] is True
    assert data["summary"]["data_permission_count"] == 1


def test_user_preview_role_grants_empty_key(auth_client, normal_user):
    """无角色数据权限绑定时 role_grants 键仍存在且为空列表。"""
    response = auth_client.get(preview_url(normal_user))
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert data["data_permissions"]["role_grants"] == []
    assert data["data_permissions"]["has_any_grant"] is False
    assert data["summary"]["data_permission_count"] == 0


def test_user_preview_field_matrix_readonly_endpoint(auth_client, normal_user, role, menu_factory):
    """用户预览字段矩阵：readonly_fields 为 fields 子集，顺序跟随 fields。"""
    from system.models import Menu

    _, (name_field, author_field) = make_role_field_tree()
    menu = menu_factory("书籍菜单", menu_type=Menu.MenuChoices.MENU)
    fp = FieldPermission.objects.create(role=role, menu=menu)
    fp.field.add(name_field, author_field)
    fp.readonly_field.add(name_field)

    response = auth_client.get(preview_url(normal_user))
    assert response.status_code == 200, response.data
    row = response.data["data"]["field_permissions"][0]
    assert set(row["fields"]) == {"name", "author"}
    assert row["readonly_fields"] == ["name"]
    assert set(row["readonly_fields"]) <= set(row["fields"])


# ---------- 规则解码 ----------


def test_decode_role_ids_and_exclude(normal_user, role):
    dp = DataPermission.objects.create(
        name="指定角色",
        rules=[
            {
                "table": "demo.book",
                "field": "name",
                "type": "value.table.role.ids",
                "value": json.dumps([str(role.pk)]),
                "match": "in",
            },
            {
                "table": "demo.book",
                "field": "isbn",
                "type": "value.text",
                "value": "secret",
                "match": "exact",
                "exclude": True,
            },
        ],
    )
    from system.services.permission_preview import decode_data_permission

    decoded = decode_data_permission(dp, normal_user)
    assert decoded["rules"][0]["value_text"] == role.name
    assert decoded["rules"][0]["type_text"] == "指定角色"
    assert decoded["rules"][1]["exclude"] is True
    # 仅两条规则保留原 mode_type；单条规则强制或模式
    assert decoded["mode_type"] == dp.mode_type


def test_decode_single_rule_forced_or(normal_user):
    """单条规则的授权展示为或模式（单条规则且/或行为等价，展示口径保留）。"""
    dp = DataPermission.objects.create(
        name="且模式单规则",
        mode_type=ModeTypeAbstract.ModeChoices.AND,
        rules=[{"table": "demo.book", "field": "name", "type": "value.text", "value": "x", "match": "exact"}],
    )
    from system.services.permission_preview import decode_data_permission

    decoded = decode_data_permission(dp, normal_user)
    assert decoded["rule_text"].startswith("或模式")


def test_decode_all_ignored_in_and_mode(normal_user):
    """且模式下 value.all 被忽略（data_scope 代数：ALLOW 是 AND 单位元）；需两条规则才保持且模式。"""
    dp = DataPermission.objects.create(
        name="且模式含all",
        mode_type=ModeTypeAbstract.ModeChoices.AND,
        rules=[
            {"table": "demo.book", "field": "admin", "type": "value.all", "value": "*", "match": "all"},
            {"table": "demo.book", "field": "isbn", "type": "value.text", "value": "x-1", "match": "exact"},
        ],
    )
    from system.services.permission_preview import decode_data_permission

    decoded = decode_data_permission(dp, normal_user)
    assert decoded["rules"][0]["value_text"] == "且模式下被忽略"


# ---------- 数据权限分组与缓存旁路 ----------


def test_data_permission_dept_chain_grouping(normal_user, role, dept):
    """部门链分组：self 与 ancestor 分层展示；个人授权单独一组。"""
    parent = type(dept).objects.create(name="总公司", code="hq")
    dept.parent = parent
    dept.save()
    parent.rules.add(make_owner_book_permission("上级规则"))
    normal_user.dept = dept
    normal_user.save()
    normal_user.rules.add(make_owner_book_permission("个人规则"))

    from system.services.permission_preview import get_user_data_permissions

    result = get_user_data_permissions(normal_user)
    assert len(result["personal"]) == 1
    assert len(result["dept_chain"]) == 2
    assert result["dept_chain"][0]["relation"] == "self"
    assert result["dept_chain"][0]["dept"]["name"] == "研发部"
    assert result["dept_chain"][1]["relation"] == "ancestor"
    assert result["dept_chain"][1]["dept"]["name"] == "总公司"
    assert result["has_any_grant"] is True


def test_preview_cache_bypass(auth_client, normal_user, role, menu_factory):
    """缓存旁路核心回归：追加授权后不失效任何缓存，预览立即可见新码。"""
    grant_preview_menus(role, menu_factory, with_trial=False)
    response = auth_client.get(preview_url(normal_user))
    codes = {item["code"] for item in response.data["data"]["api_permissions"]}
    assert codes == {"preview:SystemUser"}

    # 追加一条新码（不做任何缓存失效），再次预览应立即出现
    list_menu = menu_factory(name="list:SystemUser", path="api/identity/user$", method="GET")
    role.menu.add(list_menu)
    response = auth_client.get(preview_url(normal_user))
    codes = {item["code"] for item in response.data["data"]["api_permissions"]}
    assert codes == {"preview:SystemUser", "list:SystemUser"}


# ---------- 试算 ----------


def test_trial_rejects_unregistered_model(api_client, normal_user, role, menu_factory):
    grant_preview_menus(role, menu_factory)
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(trial_url(normal_user), {"model": "demo.book"}, format="json")
    assert response.status_code == 400


def test_trial_rejects_invisible_menu(api_client, normal_user, role, menu_factory):
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    other_menu = menu_factory(name="SystemBook", path="/demo/book/index", method=None, menu_type=1)
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(
        trial_url(normal_user), {"model": "demo.book", "menu": str(other_menu.pk)}, format="json"
    )
    assert response.status_code == 400


def test_trial_count_and_sql(api_client, normal_user, role, menu_factory, books):
    """仅本人规则 + 两本书 → 命中 1 行，SQL 含 WHERE 片段。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    normal_user.rules.add(make_user_self_scope())
    normal_user.rules.add(make_owner_book_permission())
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(trial_url(normal_user), {"model": "demo.book"}, format="json")
    assert response.status_code == 200
    data = response.data["data"]
    assert data["count"] == 1
    assert "WHERE" in data["sql"].upper()
    assert data["note"] is None


def test_trial_draft_rejects_all_rules(api_client, normal_user, role, menu_factory, books):
    """草稿含「全部数据/通配」规则直接 400：试算不是授权放大器（草稿只收窄）。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    api_client.force_authenticate(user=normal_user)
    for rules in (
        [{"table": "demo.book", "field": "*", "type": "all", "value": "*", "match": "all"}],
        [{"table": "*", "field": "*", "type": "all", "value": "*", "match": "all"}],
    ):
        response = api_client.post(
            trial_url(normal_user),
            {"model": "demo.book", "draft": {"rules": rules, "mode_type": 1}},
            format="json",
        )
        assert response.status_code == 400, rules


def test_trial_draft_narrows_existing_scope(api_client, normal_user, role, menu_factory, books):
    """草稿只收窄：existing ∩ 草稿效果，不得把可见集放大到草稿自身口径。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    # 现有授权 = 仅本人书籍（2 本中可见 1 本）；草稿把归属改为「他人的书」这类
    # 现有授权之外的约束——若草稿走 OR 放大，count 会变 1（他人那本），收窄口径下仍 ≤ 现有可见集
    normal_user.rules.add(make_user_self_scope())
    normal_user.rules.add(make_owner_book_permission())
    api_client.force_authenticate(user=normal_user)
    draft = {
        "rules": [
            {"table": "demo.book", "field": "name", "type": "value.text", "value": "不存在的书名", "match": "exact"}
        ],
        "mode_type": 1,
    }
    response = api_client.post(trial_url(normal_user), {"model": "demo.book", "draft": draft}, format="json")
    assert response.status_code == 200
    data = response.data["data"]
    assert data["count"] == 0
    assert data["sample"] == []


def test_trial_superuser_note(auth_client, superuser, books):
    make_book_registry()
    response = auth_client.post(trial_url(superuser), {"model": "demo.book"}, format="json")
    assert response.status_code == 200
    data = response.data["data"]
    assert data["count"] == 2
    assert data["note"] and "超级管理员" in data["note"]


def test_trial_generic_context_without_menu(api_client, normal_user, role, menu_factory, books):
    """menu=null 走通用授权上下文（dq 的 menu__isnull=True 分支）。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    normal_user.rules.add(make_user_self_scope())
    normal_user.rules.add(make_owner_book_permission())
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(trial_url(normal_user), {"model": "demo.book", "menu": None}, format="json")
    assert response.status_code == 200
    assert response.data["data"]["count"] == 1


def test_trial_page_context_includes_list_bound_grant(api_client, normal_user, role, menu_factory, books):
    """试算传页面菜单时，其下 list 权限点绑定的授权应参与（与运行时 list 同口径）。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    # 试算入口是 UserViewSet 的 detail action：目标用户本身必须先落在调用者数据范围内
    normal_user.rules.add(make_user_self_scope())
    page_menu = menu_factory(name="SystemBook", path="/demo/book/index", method=None, menu_type=1)
    role.menu.add(page_menu)
    list_menu = menu_factory(name="list:SystemBook", path="api/demo/book$", method="GET", parent=page_menu)
    grant = make_owner_book_permission("列表绑定书籍范围")
    grant.menu.add(list_menu)
    normal_user.rules.add(grant)

    api_client.force_authenticate(user=normal_user)
    response = api_client.post(trial_url(normal_user), {"model": "demo.book", "menu": str(page_menu.pk)}, format="json")
    assert response.status_code == 200
    data = response.data["data"]
    assert data["count"] == 1
    assert "列表绑定书籍范围" in {item["name"] for item in data["grants"]}


# ---------- 角色预览 ----------


def test_role_preview_contract(auth_client, role, normal_user, menu_factory):
    page_menu = menu_factory(name="SystemRole", path="/system/role/index", method=None, menu_type=1)
    role.menu.add(page_menu)
    model_field = ModelLabelField.objects.create(
        name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
    )
    child = ModelLabelField.objects.create(
        name="name", label="书名", parent=model_field, field_type=ModelLabelField.FieldChoices.ROLE
    )
    fp = FieldPermission.objects.create(role=role, menu=page_menu)
    fp.field.add(child)

    response = auth_client.get(role_preview_url(role))
    assert response.status_code == 200
    data = response.data["data"]
    assert data["role"]["code"] == "common"
    assert data["menu_tree"][0]["name"] == "SystemRole"
    assert data["field_permissions"][0]["menu"]["title"] == page_menu.meta.title
    assert data["field_permissions"][0]["models"][0]["fields"] == ["name"]
    assert data["data_permissions"] == []
    assert data["users"]["total"] >= 1
    assert any(user["username"] == "zhangsan" for user in data["users"]["list"])
    assert data["users"]["truncated"] is False


def test_role_preview_includes_data_permissions(auth_client, role, menu_factory):
    """角色维度数据权限：只列启用授权，角色主语解码，空列表口径另有守护。"""
    active = make_owner_book_permission("角色规则")
    active.menu.add(menu_factory(name="角色绑定菜单", menu_type=2))
    inactive = DataPermission.objects.create(
        name="停用角色规则",
        rules=[{"table": "demo.book", "field": "admin", "type": "value.all", "value": "*", "match": "all"}],
        is_active=False,
    )
    role.rules.add(active, inactive)

    response = auth_client.get(role_preview_url(role))
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert len(data["data_permissions"]) == 1
    permission = data["data_permissions"][0]
    assert permission["pk"] == str(active.pk)
    assert permission["name"] == "角色规则"
    assert permission["menu_scoped"] is True
    assert permission["rules"][0]["value_text"] == "角色成员本人（各自）"
    # 既有键形状保持不变
    for key in ("role", "menu_tree", "field_permissions", "users"):
        assert key in data


def test_role_preview_filters_users_by_caller_scope(api_client, normal_user, role, menu_factory):
    """水平越权防线：调用者仅能看到角色本身（system.role 自我范围），持有用户列表为空。"""
    preview_role_menu = menu_factory(name="preview:SystemRole", path=ROLE_PREVIEW_PATH, method="GET")
    role.menu.add(preview_role_menu)
    # 授予 identity.userrole 上 code=common 的可见范围（否则 get_object 404），但不授予 system.user 范围
    normal_user.rules.add(
        DataPermission.objects.create(
            name="仅本角色可见",
            rules=[
                {
                    "table": "identity.userrole",
                    "field": "code",
                    "type": "value.text",
                    "value": "common",
                    "match": "exact",
                }
            ],
        )
    )
    api_client.force_authenticate(user=normal_user)
    response = api_client.get(role_preview_url(role))
    assert response.status_code == 200
    data = response.data["data"]
    assert data["role"]["pk"] == str(role.pk)
    assert data["users"]["total"] == 0
    assert data["users"]["list"] == []


# ---------- 预览与运行时的口径一致性（第三轮复核） ----------


def test_inactive_dept_grant_not_effective(normal_user, dept):
    """停用部门上的授权不参与实际过滤：标 effective=False，且不计入 has_any_grant。

    守护：运行时 filter.py 只把 active 部门加入 active_chain，预览曾无条件展示整条祖先链。
    """
    dept.is_active = False
    dept.save(update_fields=["is_active"])
    dept.rules.add(make_owner_book_permission("停用部门规则"))
    normal_user.dept = dept
    normal_user.save()

    from system.services.permission_preview import get_user_data_permissions

    result = get_user_data_permissions(normal_user)
    assert result["has_any_grant"] is False
    self_row = result["dept_chain"][0]
    assert self_row["is_active"] is False
    assert self_row["effective"] is False
    # 授权仍列出便于定位配置（不隐藏、但不误导为生效）
    assert len(self_row["permissions"]) == 1


def test_inactive_ancestor_dept_grant_not_effective(normal_user, dept):
    """祖先层停用同上（祖先链只保留 active 层）。"""
    parent = type(dept).objects.create(name="停用总公司", code="hq-inactive", is_active=False)
    dept.parent = parent
    dept.save()
    parent.rules.add(make_owner_book_permission("停用上级规则"))
    normal_user.dept = dept
    normal_user.save()

    from system.services.permission_preview import get_user_data_permissions

    result = get_user_data_permissions(normal_user)
    assert result["has_any_grant"] is False
    assert result["dept_chain"][1]["relation"] == "ancestor"
    assert result["dept_chain"][1]["effective"] is False


def test_menu_scoped_grant_flagged_not_general_effective(normal_user, menu_factory):
    """绑定菜单的授权仅在对应菜单上下文生效：标 menu_scoped，不计入通用 has_any_grant。"""
    from system.models import Menu
    from system.services.permission_preview import get_user_data_permissions

    dp = make_owner_book_permission("绑定菜单规则")
    dp.menu.add(menu_factory(name="书籍列表", menu_type=Menu.MenuChoices.MENU))
    normal_user.rules.add(dp)
    result = get_user_data_permissions(normal_user)
    assert result["personal"][0]["menu_scoped"] is True
    assert result["has_any_grant"] is False

    # 再补一条不绑菜单的同类授权 → 通用上下文下有生效授权
    normal_user.rules.add(make_owner_book_permission("通用规则"))
    assert get_user_data_permissions(normal_user)["has_any_grant"] is True


def test_menu_count_counts_all_nodes(auth_client, normal_user, role, menu_factory):
    """summary.menu_count 统计全部页面菜单节点（含子节点），不再只算根节点。"""
    from system.models import Menu

    parent = menu_factory(name="系统管理", menu_type=Menu.MenuChoices.DIRECTORY)
    child = menu_factory(name="用户管理", menu_type=Menu.MenuChoices.MENU, parent=parent)
    role.menu.add(parent, child)

    response = auth_client.get(preview_url(normal_user))
    assert response.status_code == 200
    assert response.data["data"]["summary"]["menu_count"] == 2


def test_role_preview_keeps_ancestor_of_bound_child(api_client, superuser, role, menu_factory):
    """角色只绑子菜单时预览树补齐祖先，避免孤儿子节点被当成根。"""
    from system.models import Menu

    parent = menu_factory(name="系统管理", menu_type=Menu.MenuChoices.DIRECTORY)
    child = menu_factory(name="用户管理", menu_type=Menu.MenuChoices.MENU, parent=parent)
    role.menu.add(child)

    api_client.force_authenticate(user=superuser)
    response = api_client.get(role_preview_url(role))
    assert response.status_code == 200
    tree = response.data["data"]["menu_tree"]
    assert len(tree) == 1
    assert tree[0]["title"] == "系统管理"
    assert tree[0]["children"][0]["title"] == "用户管理"


DEPT_PREVIEW_PATH = "api/identity/dept/(?P<pk>[^/.]+)/preview$"


def dept_preview_url(dept) -> str:
    return f"/api/identity/dept/{dept.pk}/preview"


def test_dept_preview_requires_code(api_client, normal_user, dept):
    """无 preview:SystemDept 权限码 → 403（与用户/角色预览同口径）。"""
    api_client.force_authenticate(user=normal_user)
    assert api_client.get(dept_preview_url(dept)).status_code == 403


def test_dept_preview_contract(auth_client, dept, role, normal_user, menu_factory):
    from system.models import Menu

    dept.leader = normal_user
    dept.save(update_fields=["leader"])
    normal_user.dept = dept
    normal_user.save(update_fields=["dept"])
    dept.roles.add(role)
    dept.rules.add(make_owner_book_permission("部门规则"))
    type(dept).objects.create(name="子部门", code="dept-child-1", parent=dept)
    role.menu.add(menu_factory(name="SystemDept", menu_type=Menu.MenuChoices.MENU))

    response = auth_client.get(dept_preview_url(dept))
    assert response.status_code == 200
    data = response.data["data"]
    assert data["dept"]["name"] == "研发部"
    assert data["dept"]["leader"]["username"] == "zhangsan"
    assert data["dept"]["child_count"] == 1
    assert data["dept"]["active_child_count"] == 1
    assert [item["code"] for item in data["roles"]] == ["common"]
    assert data["menu_tree"][0]["name"] == "SystemDept"
    assert data["field_permission_enabled"] in (True, False)
    assert data["notes"]

    # 部门维度主语是「部门成员」，不依赖某个具体用户
    rule = data["data_permissions"]["rules"][0]["rules"][0]
    assert rule["type_text"] == "目标用户本人"
    assert rule["value_text"] == "部门成员本人（各自）"
    assert data["data_permissions"]["has_any_grant"] is True
    assert data["users"]["total"] >= 1


def test_dept_preview_filters_users_by_caller_scope(api_client, normal_user, dept, menu_factory):
    """水平越权防线：调用者数据范围内看不到部门成员时，成员列表为空。"""
    role = normal_user.roles.first()
    role.menu.add(menu_factory(name="preview:SystemDept", path=DEPT_PREVIEW_PATH, method="GET"))
    # 授予 identity.deptinfo 的可见范围（否则 get_object 404），但不授予 identity.userinfo 范围
    normal_user.rules.add(
        DataPermission.objects.create(
            name="仅本部门可见",
            rules=[
                {
                    "table": "identity.deptinfo",
                    "field": "code",
                    "type": "value.text",
                    "value": "dev",
                    "match": "exact",
                }
            ],
        )
    )
    api_client.force_authenticate(user=normal_user)

    response = api_client.get(dept_preview_url(dept))
    assert response.status_code == 200, response.data
    # normal_user 对 identity.userinfo 无任何授权 → 看不到部门成员
    assert response.data["data"]["users"]["total"] == 0


# ---------- 岗位预览（人员维度，无授权段） ----------


def post_preview_url(post) -> str:
    return f"/api/identity/posts/{post.pk}/preview"


def test_post_preview_contract(auth_client, normal_user, dept):
    from identity.models import Post

    post = Post.objects.create(name="安全员", code="preview_post", dept=dept)
    normal_user.posts.add(post)

    response = auth_client.get(post_preview_url(post))
    assert response.status_code == 200
    data = response.data["data"]
    assert data["post"]["code"] == "preview_post"
    assert data["post"]["dept"]["name"] == dept.name
    assert data["users"]["total"] >= 1
    assert any(user["username"] == "zhangsan" for user in data["users"]["list"])
    assert data["users"]["truncated"] is False
    # 岗位不参与权限判定：无授权段，仅有固定说明
    assert data["notes"]
    assert "menu_tree" not in data and "field_permissions" not in data and "data_permissions" not in data


def test_post_preview_filters_users_by_caller_scope(api_client, normal_user, dept, menu_factory):
    """水平越权防线：调用者数据范围内看不到持岗用户时，成员列表为空。"""
    from identity.models import Post
    from system.models import DataPermission

    role = normal_user.roles.first()
    role.menu.add(
        menu_factory(name="preview:SystemPost", path="api/identity/posts/(?P<pk>[^/.]+)/preview$", method="GET")
    )
    # 授予 identity.post 的可见范围（否则 get_object 404），但不授予 identity.userinfo 范围
    normal_user.rules.add(
        DataPermission.objects.create(
            name="仅本岗位可见",
            rules=[
                {
                    "table": "identity.post",
                    "field": "code",
                    "type": "value.text",
                    "value": "scope_post",
                    "match": "exact",
                }
            ],
        )
    )
    post = Post.objects.create(name="范围岗位", code="scope_post", dept=dept)
    normal_user.posts.add(post)
    api_client.force_authenticate(user=normal_user)

    response = api_client.get(post_preview_url(post))
    assert response.status_code == 200, response.data
    assert response.data["data"]["users"]["total"] == 0
    assert response.data["data"]["users"]["list"] == []


# ---------- 试算草稿（配置页即时验证影响面） ----------


def test_trial_draft_rules_apply_and_narrow_scope(api_client, normal_user, role, menu_factory, books):
    """草稿参与试算但只收窄（existing ∩ 草稿效果），且永不落库（草稿只收窄）。

    旧口径经 extra_grants 的 OR 合并，草稿可把可见集放大到自身口径（含「全部数据」
    = 任意模型全量采样）；改为收窄后，指向「现有授权之外的书」的草稿条件 count=0。
    """
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    normal_user.rules.add(make_user_self_scope())  # 让调用者能看到自己（否则 get_object 404）
    api_client.force_authenticate(user=normal_user)

    # 无任何授权：看不到数据
    response = api_client.post(trial_url(normal_user), {"model": "demo.book"}, format="json")
    assert response.status_code == 200
    assert response.data["data"]["count"] == 0
    assert response.data["data"]["draft_applied"] is False

    # 有「仅本人书籍」授权（可见 own-1）：草稿条件指向授权之外的书名 → 收窄为 0，
    # 不得因 OR 放大看到「别人的书」
    normal_user.rules.add(make_owner_book_permission())
    draft = {
        "rules": [{"table": "demo.book", "field": "isbn", "type": "value.text", "value": "other-1", "match": "exact"}],
        "mode_type": ModeTypeAbstract.ModeChoices.OR,
    }
    response = api_client.post(trial_url(normal_user), {"model": "demo.book", "draft": draft}, format="json")
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert data["draft_applied"] is True
    assert data["count"] == 0
    # 草稿不入库：库存授权数量不变
    assert not DataPermission.objects.filter(name="__draft__").exists()


def test_trial_draft_invalid_rules_rejected(api_client, normal_user, role, menu_factory, books):
    """草稿与保存走同一套写入校验，不能成为绕过校验的后门。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    normal_user.rules.add(make_user_self_scope())
    api_client.force_authenticate(user=normal_user)
    draft = {"rules": [{"table": "demo.book", "field": "creat0r", "type": "value.text", "value": "x"}]}
    response = api_client.post(trial_url(normal_user), {"model": "demo.book", "draft": draft}, format="json")
    assert response.status_code == 400


def test_trial_draft_menu_scoped_only_in_matching_context(api_client, normal_user, role, menu_factory, books):
    """草稿绑定了菜单：仅在对应菜单上下文参与试算，通用上下文不生效。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    menu = menu_factory(name="demo.book", menu_type=2)
    normal_user.rules.add(make_user_self_scope())
    api_client.force_authenticate(user=normal_user)
    draft = {
        "rules": [{"table": "demo.book", "field": "isbn", "type": "value.text", "value": "own-1", "match": "exact"}],
        "menu": str(menu.pk),
    }
    response = api_client.post(trial_url(normal_user), {"model": "demo.book", "draft": draft}, format="json")
    assert response.status_code == 200, response.data
    assert response.data["data"]["draft_applied"] is False


def test_decode_dirty_value_falls_back(normal_user):
    """历史脏值（非法 JSON / 非预期结构）解码不抛异常，回退原始文案（预览不 500）。"""
    dp = DataPermission.objects.create(
        name="脏值规则",
        rules=[
            {"table": "demo.book", "field": "name", "type": "value.date", "value": "not-json", "match": "exact"},
            {
                "table": "demo.book",
                "field": "name",
                "type": "value.datetime.range",
                "value": "oops",
                "match": "exact",
            },
            {"table": "demo.book", "field": "name", "type": "value.table.role.ids", "value": "not-json", "match": "in"},
        ],
    )
    from system.services.permission_preview import decode_data_permission

    decoded = decode_data_permission(dp, normal_user)
    assert decoded["rules"][0]["value_text"] == "not-json"
    assert decoded["rules"][1]["value_text"] == "oops"
    assert decoded["rules"][2]["value_text"] == "（无）"


def test_decode_long_structured_value_is_truncated(normal_user):
    """超大结构化值压成单行并截断：预览规则表不被一条 JSON 值撑成正文墙。"""
    big_value = [{"pk": f"pk-{index}", "table": "demo.book", "fields": []} for index in range(40)]
    dp = DataPermission.objects.create(
        name="长 JSON 值",
        rules=[{"table": "demo.book", "field": "*", "type": "value.json", "value": big_value, "match": "exact"}],
    )
    from system.services.permission_preview import decode_data_permission

    decoded = decode_data_permission(dp, normal_user)
    text = decoded["rules"][0]["value_text"]
    assert text.startswith('[{"pk":"pk-0"')
    assert "…（共 " in text
    assert text.endswith("字符）")
    assert len(text) < 400


def test_trial_rejects_malformed_menu_pk(api_client, normal_user, role, menu_factory):
    """非法菜单 pk（非 UUID）归一为 400：诊断工具不应因非法入参抛 500。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    normal_user.rules.add(make_user_self_scope())
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(trial_url(normal_user), {"model": "demo.book", "menu": "not-a-uuid"}, format="json")
    assert response.status_code == 400
    response = api_client.post(trial_url(normal_user), {"scope": "field", "menu": "not-a-uuid"}, format="json")
    assert response.status_code == 400


# ---------- 试算增强：样本行 / 授权诊断 / 草稿多菜单 ----------


def test_trial_sample_elapsed_and_grant_diagnosis(api_client, normal_user, role, menu_factory, books):
    """试算返回样本行标识、耗时与授权诊断（命中/未命中一目了然）。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    normal_user.rules.add(make_user_self_scope())  # 与 demo.book 无关 → 诊断 kind=none
    normal_user.rules.add(make_owner_book_permission())  # 命中 1 行 → kind=condition
    own = books[1]
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(trial_url(normal_user), {"model": "demo.book"}, format="json")
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert data["count"] == 1
    # 样本行只回行标识（str(obj)），不展开字段内容
    assert len(data["sample"]) == 1
    assert data["sample"][0]["pk"] == str(own.pk)
    assert data["sample"][0]["label"] == "自己的书"
    assert data["sample_limit"] == 5  # TRIAL_SAMPLE_LIMIT：样本上限（命中不足时按实际返回）
    assert isinstance(data["elapsed_ms"], (int, float))
    # 授权诊断：命中的是「仅本人书籍」，无关模型授权如实标注不参与
    diagnosis = {item["name"]: item for item in data["grants"]}
    assert diagnosis["仅本人书籍"]["source"] == "personal"
    assert diagnosis["仅本人书籍"]["applied"] is True
    assert diagnosis["仅本人书籍"]["kind"] == "condition"
    assert diagnosis["仅本人用户"]["applied"] is False
    assert diagnosis["仅本人用户"]["kind"] == "none"


def test_trial_draft_menu_list_matches_any_context(api_client, normal_user, role, menu_factory, books):
    """草稿绑定多个菜单（表单可多选）：上下文命中其一即参与，否则不参与。"""
    grant_preview_menus(role, menu_factory)
    make_book_registry()
    menu_a = menu_factory(name="DemoBookPageA", path="/demo/book/index", menu_type=1)
    menu_b = menu_factory(name="DemoBookPageB", path="/demo/book/other", menu_type=1)
    role.menu.add(menu_a, menu_b)
    normal_user.rules.add(make_user_self_scope())
    api_client.force_authenticate(user=normal_user)
    draft = {
        "rules": [{"table": "demo.book", "field": "isbn", "type": "value.text", "value": "own-1", "match": "exact"}],
        "menu": [str(menu_a.pk), str(menu_b.pk)],
    }
    # 上下文 = 绑定菜单之一 → 草稿参与（条件收窄口径）；调用者对 demo.book
    # 无存量授权，收窄语义下 count=0（草稿只收窄、不凭空创建可见性）
    response = api_client.post(
        trial_url(normal_user), {"model": "demo.book", "menu": str(menu_a.pk), "draft": draft}, format="json"
    )
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert data["draft_applied"] is True
    assert data["count"] == 0
    assert any(item["source"] == "draft" for item in data["grants"])
    # 换一个未绑定的可见菜单 → 草稿不参与
    menu_c = menu_factory(name="DemoBookPageC", path="/demo/book/third", menu_type=1)
    role.menu.add(menu_c)
    response = api_client.post(
        trial_url(normal_user), {"model": "demo.book", "menu": str(menu_c.pk), "draft": draft}, format="json"
    )
    assert response.status_code == 200, response.data
    assert response.data["data"]["draft_applied"] is False


# ---------- 字段权限试算（scope=field） ----------


def make_role_field_tree(name="demo.book", label="书籍", field_names=("name", "author")):
    """ROLE 字段权限注册表：模型根节点 + 字段子节点。"""
    model_field = ModelLabelField.objects.create(name=name, label=label, field_type=ModelLabelField.FieldChoices.ROLE)
    children = [
        ModelLabelField.objects.create(
            name=field_name, label=field_name, parent=model_field, field_type=ModelLabelField.FieldChoices.ROLE
        )
        for field_name in field_names
    ]
    return model_field, children


def make_demo_menu(menu_factory, role, model_field, name="DemoBookPage", path="/demo/book/index"):
    """页面菜单 + 关联模型 + 授予目标用户角色（字段试算的菜单上下文）。"""
    menu = menu_factory(name=name, path=path, menu_type=1)
    menu.model.add(model_field)
    role.menu.add(menu)
    return menu


def test_field_trial_unconfigured_is_empty_with_note(api_client, normal_user, role, menu_factory):
    """未配置字段白名单：可见字段为空 + 明确提示「未配置=裁空」（避免误读成没限制）。"""
    grant_preview_menus(role, menu_factory)
    normal_user.rules.add(make_user_self_scope())  # 调用者需能取到自己（fail-closed 下否则 404）
    model_field, _ = make_role_field_tree()
    menu = make_demo_menu(menu_factory, role, model_field)
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(trial_url(normal_user), {"scope": "field", "menu": str(menu.pk)}, format="json")
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert data["scope"] == "field"
    assert data["menu"]["pk"] == str(menu.pk)
    assert data["draft_applied"] is False
    item = data["models"][0]
    assert item["model"] == "demo.book"
    assert item["configured"] is False
    assert item["fields"] == []
    assert item["total_fields"] == 2
    assert data["note"] and "裁空" in data["note"]


def test_field_trial_merges_existing_and_draft(api_client, normal_user, role, menu_factory):
    """已配置 name + 草稿叠加 author：可见字段取并集，draft_fields 标出新增。"""
    grant_preview_menus(role, menu_factory)
    normal_user.rules.add(make_user_self_scope())  # 调用者需能取到自己（fail-closed 下否则 404）
    model_field, (name_field, _) = make_role_field_tree()
    menu = make_demo_menu(menu_factory, role, model_field)
    field_permission = FieldPermission.objects.create(role=role, menu=menu)
    field_permission.field.add(name_field)
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(
        trial_url(normal_user),
        {"scope": "field", "menu": str(menu.pk), "draft": {"fields": {"demo.book": ["author"]}}},
        format="json",
    )
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert data["draft_applied"] is True
    item = data["models"][0]
    assert item["configured"] is True
    assert set(item["fields"]) == {"name", "author"}
    assert item["draft_fields"] == ["author"]
    assert len(item["field_labels"]) == len(item["fields"])


def test_field_trial_rejects_unregistered_draft(api_client, normal_user, role, menu_factory):
    """草稿字段必须在 ROLE 注册表内：未注册字段/模型 → 400（试算不是绕过校验的后门）。"""
    grant_preview_menus(role, menu_factory)
    normal_user.rules.add(make_user_self_scope())  # 调用者需能取到自己（fail-closed 下否则 404）
    model_field, _ = make_role_field_tree()
    menu = make_demo_menu(menu_factory, role, model_field)
    api_client.force_authenticate(user=normal_user)
    response = api_client.post(
        trial_url(normal_user),
        {"scope": "field", "menu": str(menu.pk), "draft": {"fields": {"demo.book": ["creat0r"]}}},
        format="json",
    )
    assert response.status_code == 400
    response = api_client.post(
        trial_url(normal_user),
        {"scope": "field", "menu": str(menu.pk), "draft": {"fields": {"demo.none": ["name"]}}},
        format="json",
    )
    assert response.status_code == 400


def test_field_trial_requires_visible_menu(api_client, normal_user, role, menu_factory):
    """菜单必填且必须在目标用户可见范围内。"""
    grant_preview_menus(role, menu_factory)
    normal_user.rules.add(make_user_self_scope())  # 调用者需能取到自己（fail-closed 下否则 404）
    model_field, _ = make_role_field_tree()
    make_demo_menu(menu_factory, role, model_field)
    other_menu = menu_factory(name="NotMinePage", path="/demo/other/index", menu_type=1)
    api_client.force_authenticate(user=normal_user)
    assert api_client.post(trial_url(normal_user), {"scope": "field"}, format="json").status_code == 400
    response = api_client.post(trial_url(normal_user), {"scope": "field", "menu": str(other_menu.pk)}, format="json")
    assert response.status_code == 400


def test_field_trial_superuser_bypass(auth_client, superuser, menu_factory):
    """超管旁路：可见全部注册字段 + 明确提示。"""
    model_field, _ = make_role_field_tree()
    menu = menu_factory(name="AdminBookPage", path="/demo/book/index", menu_type=1)
    menu.model.add(model_field)
    response = auth_client.post(trial_url(superuser), {"scope": "field", "menu": str(menu.pk)}, format="json")
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert data["superuser_bypass"] is True
    assert set(data["models"][0]["fields"]) == {"name", "author"}
    assert data["note"] and "超级管理员" in data["note"]
