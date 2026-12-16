# -*- coding: utf-8 -*-
"""SCIM 2.0 用户目录同步：鉴权 / 能力声明 / Users / Groups / 审计 / 限流。

覆盖 RFC 7644 子集的核心契约：独立 Bearer Token（与 JWT/PAT 分离）、
filter 子集、PATCH 停用即踢会话、Group ↔ UserRole 成员同步、写操作审计。
"""

import pytest
from django.utils import timezone

from audit.models import OperationLog
from common.cache.storage import UserTokenRevokedCache
from common.core.config import SysConfig
from identity.models import UserInfo, UserRole

pytestmark = pytest.mark.django_db

SCIM_BASE = "/api/scim/v2"
TOKEN = "scim-secret-token"
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}
USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"


@pytest.fixture
def scim_enabled():
    SysConfig.set_value("SCIM_ENABLED", True)
    SysConfig.set_value("SCIM_TOKEN", TOKEN)
    return TOKEN


class TestScimAuthAndConfig:
    def test_disabled_by_default(self, api_client):
        """默认休眠：即使带正确格式的令牌也 403（避免未配置环境暴露目录同步面）。"""
        SysConfig.set_value("SCIM_TOKEN", TOKEN)
        response = api_client.get(f"{SCIM_BASE}/Users", **AUTH)
        assert response.status_code == 403
        assert response.json()["schemas"][-1].endswith("Error")

    def test_missing_and_invalid_token(self, api_client, scim_enabled):
        assert api_client.get(f"{SCIM_BASE}/Users").status_code == 401
        bad = {"HTTP_AUTHORIZATION": "Bearer wrong-token"}
        assert api_client.get(f"{SCIM_BASE}/Users", **bad).status_code == 401

    def test_business_user_token_denied(self, api_client, scim_enabled, superuser):
        """JWT 登录态不能访问 SCIM（凭证体系分离）。

        force_authenticate 会跳过认证器，此时由权限类拒绝（403）；真实 JWT 请求
        走认证器无 Bearer 头 → 401。两种拒绝都是"业务身份不得访问 SCIM"。
        """
        api_client.force_authenticate(user=superuser)
        assert api_client.get(f"{SCIM_BASE}/Users").status_code in (401, 403)

    def test_service_provider_and_schemas(self, api_client, scim_enabled):
        config = api_client.get(f"{SCIM_BASE}/ServiceProviderConfig", **AUTH)
        assert config.status_code == 200
        assert config.json()["patch"]["supported"] is True
        assert config.json()["bulk"]["supported"] is False

        schemas = api_client.get(f"{SCIM_BASE}/Schemas", **AUTH).json()
        assert schemas["schemas"] == [LIST_SCHEMA]
        assert {item["id"] for item in schemas["Resources"]} == {
            USER_SCHEMA,
            "urn:ietf:params:scim:schemas:core:2.0:Group",
        }

        types = api_client.get(f"{SCIM_BASE}/ResourceTypes", **AUTH).json()
        assert {item["id"] for item in types["Resources"]} == {"User", "Group"}

    def test_rate_limit(self, api_client, scim_enabled):
        """凭证级限流：1/min 下第二次请求 429。"""
        SysConfig.set_value("SCIM_RATE_LIMIT", "1/min")
        assert api_client.get(f"{SCIM_BASE}/Users", **AUTH).status_code == 200
        assert api_client.get(f"{SCIM_BASE}/Users", **AUTH).status_code == 429


class TestScimUsers:
    def test_create_and_list_and_filter(self, api_client, scim_enabled):
        response = api_client.post(
            f"{SCIM_BASE}/Users",
            {
                "schemas": [USER_SCHEMA],
                "userName": "scim_alice",
                "displayName": "Alice",
                "emails": [{"value": "alice@example.com", "primary": True}],
                "phoneNumbers": [{"value": "13800000000"}],
            },
            format="json",
            **AUTH,
        )
        assert response.status_code == 201
        payload = response.json()
        assert payload["userName"] == "scim_alice"
        assert payload["active"] is True
        assert payload["emails"][0]["value"] == "alice@example.com"
        user = UserInfo.objects.get(username="scim_alice")
        # 未下发密码 → 不可用密码（只能经身份联邦登录）
        assert not user.has_usable_password()

        # 重复 userName → 409 uniqueness
        duplicate = api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_alice"}, format="json", **AUTH)
        assert duplicate.status_code == 409
        assert duplicate.json()["scimType"] == "uniqueness"

        # filter=userName eq "..." 命中；不支持的 filter 表达式 → invalidFilter
        listed = api_client.get(f'{SCIM_BASE}/Users?filter=userName eq "scim_alice"', **AUTH).json()
        assert listed["totalResults"] == 1
        assert listed["Resources"][0]["userName"] == "scim_alice"
        bad_filter = api_client.get(f'{SCIM_BASE}/Users?filter=userName co "alice"', **AUTH)
        assert bad_filter.status_code == 400
        assert bad_filter.json()["scimType"] == "invalidFilter"

    def test_filter_by_id_matches_detail_path(self, api_client, scim_enabled):
        """`filter=id eq "<pk>"` 与单查同口径命中：用户主键是整型，按 UUID 解析会落空页。

        对端（IdP）常用 id 过滤替代单查（如批量核对成员是否仍在目录内），
        返回空页会让它把在用账号判成「已删除」并触发误停用。
        """
        api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_by_id"}, format="json", **AUTH)
        user = UserInfo.objects.get(username="scim_by_id")

        listed = api_client.get(f'{SCIM_BASE}/Users?filter=id eq "{user.pk}"', **AUTH).json()
        assert listed["totalResults"] == 1
        assert listed["Resources"][0]["id"] == str(user.pk)
        # 畸形主键形态仍按「无命中」返回空页（不作 400）
        malformed = api_client.get(f'{SCIM_BASE}/Users?filter=id eq "not-a-pk"', **AUTH).json()
        assert malformed["totalResults"] == 0

    def test_create_with_password_sets_usable_password(self, api_client, scim_enabled):
        """带 password 的建号请求正常落库：新建账号没有目录绑定，口令无需让位 LDAP。"""
        response = api_client.post(
            f"{SCIM_BASE}/Users",
            {"userName": "scim_with_pwd", "password": "Test@123456"},
            format="json",
            **AUTH,
        )
        assert response.status_code == 201
        user = UserInfo.objects.get(username="scim_with_pwd")
        assert user.has_usable_password()
        assert user.check_password("Test@123456")

    def test_soft_deleted_user_hidden_from_list_but_gettable(self, api_client, scim_enabled):
        """软删是站内生命周期终点：不出现在目录列表；单查保留（对端按 id 撤销/审计）。"""
        api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_softdel"}, format="json", **AUTH)
        user = UserInfo.objects.get(username="scim_softdel")
        UserInfo.objects.filter(pk=user.pk).update(deleted_at=timezone.now())

        listed = api_client.get(f'{SCIM_BASE}/Users?filter=userName eq "scim_softdel"', **AUTH).json()
        assert listed["totalResults"] == 0

        detail = api_client.get(f"{SCIM_BASE}/Users/{user.pk}", **AUTH)
        assert detail.status_code == 200
        assert detail.json()["userName"] == "scim_softdel"

    def test_get_put_and_patch(self, api_client, scim_enabled):
        api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_bob", "displayName": "Bob"}, format="json", **AUTH)
        user = UserInfo.objects.get(username="scim_bob")

        detail = api_client.get(f"{SCIM_BASE}/Users/{user.pk}", **AUTH)
        assert detail.status_code == 200
        assert detail.json()["id"] == str(user.pk)

        replaced = api_client.put(
            f"{SCIM_BASE}/Users/{user.pk}",
            {
                "userName": "scim_bob2",
                "displayName": "Bob Two",
                "emails": [{"value": "bob@example.com"}],
                "active": True,
            },
            format="json",
            **AUTH,
        )
        assert replaced.status_code == 200
        user.refresh_from_db()
        assert user.username == "scim_bob2" and user.email == "bob@example.com"

        patched = api_client.patch(
            f"{SCIM_BASE}/Users/{user.pk}",
            {
                "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
                "Operations": [
                    {"op": "replace", "path": "displayName", "value": "Bob Three"},
                    {"op": "replace", "path": "phoneNumbers", "value": [{"value": "13900000000"}]},
                ],
            },
            format="json",
            **AUTH,
        )
        assert patched.status_code == 200
        user.refresh_from_db()
        assert user.nickname == "Bob Three" and user.phone == "13900000000"

    def test_put_rejects_non_boolean_active_and_non_list_emails(self, api_client, scim_enabled):
        """PUT 与 PATCH/建号同口径：字符串 "false" 不得被当成启用，多值属性必须是数组。"""
        api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_strict"}, format="json", **AUTH)
        user = UserInfo.objects.get(username="scim_strict")

        response = api_client.put(
            f"{SCIM_BASE}/Users/{user.pk}",
            {"userName": "scim_strict", "displayName": "Strict", "active": "false"},
            format="json",
            **AUTH,
        )
        assert response.status_code == 400
        assert response.json()["scimType"] == "invalidValue"

        response = api_client.put(
            f"{SCIM_BASE}/Users/{user.pk}",
            {"userName": "scim_strict", "emails": "strict@example.com"},
            format="json",
            **AUTH,
        )
        assert response.status_code == 400
        assert response.json()["scimType"] == "invalidValue"

    def test_patch_deactivate_revokes_sessions(self, api_client, scim_enabled):
        """停用即失效：active=false 触发用户级令牌失效时间戳（与强制下线同链路）。"""
        api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_carol"}, format="json", **AUTH)
        user = UserInfo.objects.get(username="scim_carol")

        response = api_client.patch(
            f"{SCIM_BASE}/Users/{user.pk}",
            {"Operations": [{"op": "replace", "path": "active", "value": False}]},
            format="json",
            **AUTH,
        )
        assert response.status_code == 200
        user.refresh_from_db()
        assert user.is_active is False
        assert UserTokenRevokedCache(user.pk).get_storage_cache() is not None

    def test_delete_deactivates(self, api_client, scim_enabled):
        """DELETE 按 RFC 7644 §3.6 语义为停用（保留审计与历史数据）。"""
        api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_dave"}, format="json", **AUTH)
        user = UserInfo.objects.get(username="scim_dave")
        assert api_client.delete(f"{SCIM_BASE}/Users/{user.pk}", **AUTH).status_code == 204
        user.refresh_from_db()
        assert user.is_active is False

    def test_not_found_and_write_audit(self, api_client, scim_enabled):
        assert api_client.get(f"{SCIM_BASE}/Users/999999", **AUTH).status_code == 404
        api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_erin"}, format="json", **AUTH)
        log = OperationLog.objects.filter(auth_type=OperationLog.AuthType.SCIM).order_by("-created_time").first()
        assert log is not None
        assert log.module == "SCIM:create"
        assert log.path.endswith("/Users")
        # 审计绝不落请求体（可能含密码）
        assert not log.body

    def test_duplicate_login_identity_rejected(self, api_client, scim_enabled):
        """email/phone 是登录标识（库层唯一）：目录再推同值 → 409 uniqueness，不产生半写。"""
        UserInfo.objects.create_user(username="scim_taken", email="taken@example.com", phone="13900000000")
        other = UserInfo.objects.create_user(username="scim_other", phone="13700000000")
        created = api_client.post(
            f"{SCIM_BASE}/Users",
            {
                "userName": "scim_conflict",
                "emails": [{"value": "taken@example.com"}],
            },
            format="json",
            **AUTH,
        )
        assert created.status_code == 409, created.json()
        assert created.json()["scimType"] == "uniqueness"
        assert not UserInfo.objects.filter(username="scim_conflict").exists()

        existing = UserInfo.objects.get(username="scim_taken")
        patched = api_client.patch(
            f"{SCIM_BASE}/Users/{existing.pk}",
            {"Operations": [{"op": "replace", "path": "phoneNumbers", "value": [{"value": other.phone}]}]},
            format="json",
            **AUTH,
        )
        assert patched.status_code == 409, patched.json()
        existing.refresh_from_db()
        assert existing.phone == "13900000000"


class TestScimGroups:
    def test_group_lifecycle(self, api_client, scim_enabled):
        api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_member"}, format="json", **AUTH)
        member = UserInfo.objects.get(username="scim_member")

        created = api_client.post(
            f"{SCIM_BASE}/Groups",
            {"displayName": "SCIM Team", "externalId": "scim_team", "members": [{"value": str(member.pk)}]},
            format="json",
            **AUTH,
        )
        assert created.status_code == 201
        payload = created.json()
        assert payload["displayName"] == "SCIM Team" and payload["externalId"] == "scim_team"
        assert payload["members"][0]["value"] == str(member.pk)
        assert UserRole.objects.filter(code="scim_team").exists()
        assert member.roles.filter(code="scim_team").exists()

        # filter=displayName eq / externalId eq
        listed = api_client.get(f'{SCIM_BASE}/Groups?filter=displayName eq "SCIM Team"', **AUTH).json()
        assert listed["totalResults"] == 1

        # PATCH：增成员（追加语义）
        other = UserInfo.objects.create_user(username="scim_member2", password="Test@123456")
        patched = api_client.patch(
            f"{SCIM_BASE}/Groups/{payload['id']}",
            {"Operations": [{"op": "add", "path": "members", "value": [{"value": str(other.pk)}]}]},
            format="json",
            **AUTH,
        )
        assert patched.status_code == 200
        assert len(patched.json()["members"]) == 2

        # PATCH：remove 成员
        removed = api_client.patch(
            f"{SCIM_BASE}/Groups/{payload['id']}",
            {"Operations": [{"op": "remove", "path": f'members[value eq "{other.pk}"]'}]},
            format="json",
            **AUTH,
        )
        assert removed.status_code == 200
        assert len(removed.json()["members"]) == 1

        # 组删除
        assert api_client.delete(f"{SCIM_BASE}/Groups/{payload['id']}", **AUTH).status_code == 204
        assert not UserRole.objects.filter(code="scim_team").exists()


class TestGovernanceGuards:
    """治理面护栏：内置角色与超管账号不接受 SCIM 写操作（fail-closed）。

    场景：单一全局 SCIM_TOKEN 泄露 / IdP 侧误操作，不得摧毁治理配置（内置角色
    code 被代码与治理配置引用）与超管账号（停用即锁死管理面）。
    """

    @pytest.fixture
    def builtin_role(self):
        from identity.builtin import sync_builtin_roles

        sync_builtin_roles()
        return UserRole.objects.get(code="SystemAdmin")

    def test_builtin_role_delete_denied(self, api_client, scim_enabled, builtin_role):
        resp = api_client.delete(f"{SCIM_BASE}/Groups/{builtin_role.pk}", **AUTH)
        assert resp.status_code == 403
        assert resp.json()["scimType"] == "mutability"
        assert UserRole.objects.filter(pk=builtin_role.pk).exists()

    def test_builtin_role_write_denied(self, api_client, scim_enabled, builtin_role, superuser):
        patched = api_client.patch(
            f"{SCIM_BASE}/Groups/{builtin_role.pk}",
            {"Operations": [{"op": "replace", "path": "externalId", "value": "hacked"}]},
            format="json",
            **AUTH,
        )
        assert patched.status_code == 403
        replaced = api_client.put(
            f"{SCIM_BASE}/Groups/{builtin_role.pk}", {"displayName": "改写"}, format="json", **AUTH
        )
        assert replaced.status_code == 403
        added = api_client.patch(
            f"{SCIM_BASE}/Groups/{builtin_role.pk}",
            {"Operations": [{"op": "add", "path": "members", "value": [{"value": str(superuser.pk)}]}]},
            format="json",
            **AUTH,
        )
        assert added.status_code == 403
        builtin_role.refresh_from_db()
        assert builtin_role.code == "SystemAdmin"
        assert not superuser.roles.filter(pk=builtin_role.pk).exists()

    def test_superuser_write_denied(self, api_client, scim_enabled, superuser):
        deleted = api_client.delete(f"{SCIM_BASE}/Users/{superuser.pk}", **AUTH)
        assert deleted.status_code == 403
        patched = api_client.patch(
            f"{SCIM_BASE}/Users/{superuser.pk}",
            {"Operations": [{"op": "replace", "path": "active", "value": False}]},
            format="json",
            **AUTH,
        )
        assert patched.status_code == 403
        replaced = api_client.put(
            f"{SCIM_BASE}/Users/{superuser.pk}",
            {"userName": "hijacked", "active": False},
            format="json",
            **AUTH,
        )
        assert replaced.status_code == 403
        superuser.refresh_from_db()
        assert superuser.is_active is True
        assert superuser.username == "admin"

    def test_regular_user_still_writable(self, api_client, scim_enabled):
        """对照：护栏只拦治理面对象，普通用户链路行为不变。"""
        created = api_client.post(f"{SCIM_BASE}/Users", {"userName": "scim_plain"}, format="json", **AUTH)
        assert created.status_code == 201
        assert api_client.delete(f"{SCIM_BASE}/Users/{created.json()['id']}", **AUTH).status_code == 204


class TestIdpFlavorMock:
    """真实 IdP（Okta / Entra）请求形态的本地 mock 验证（不依赖外部租户）。

    固定联调关键面：payload 字段形态、组成员增删的 RFC 7644 形态、成员值直传
    username，以及 Users externalId 过滤的明确边界（Entra 联调需把匹配属性配为
    userName，见 [scim-idp-readiness](../../../docs/architecture/scim-idp-readiness.md)）。
    """

    def _create_user(self, api_client, username):
        assert api_client.post(f"{SCIM_BASE}/Users", {"userName": username}, format="json", **AUTH).status_code == 201
        return UserInfo.objects.get(username=username)

    def test_okta_style_payload_and_deactivation(self, api_client, scim_enabled):
        """Okta：name 对象 + displayName + emails(primary)；停用 PATCH 幂等可重放。"""
        created = api_client.post(
            f"{SCIM_BASE}/Users",
            {
                "schemas": [USER_SCHEMA],
                "userName": "okta_user",
                "name": {"givenName": "Ada", "familyName": "Lovelace"},
                "displayName": "Ada Lovelace",
                "emails": [{"primary": True, "value": "ada@corp.com", "type": "work"}],
                "active": True,
            },
            format="json",
            **AUTH,
        )
        assert created.status_code == 201
        payload = created.json()
        assert payload["displayName"] == "Ada Lovelace"
        assert payload["emails"][0]["value"] == "ada@corp.com"

        user = UserInfo.objects.get(username="okta_user")
        for _ in range(2):  # IdP 重放同一停用请求应保持幂等
            resp = api_client.patch(
                f"{SCIM_BASE}/Users/{user.pk}",
                {"Operations": [{"op": "replace", "path": "active", "value": False}]},
                format="json",
                **AUTH,
            )
            assert resp.status_code == 200
        user.refresh_from_db()
        assert user.is_active is False

    def test_entra_style_group_member_ops(self, api_client, scim_enabled):
        """Entra：externalId 匹配组；成员 add 直传 username、remove 用 §3.5.2.2 路径形态。"""
        member = self._create_user(api_client, "entra_member")
        created = api_client.post(
            f"{SCIM_BASE}/Groups",
            {"displayName": "Entra Team", "externalId": "entra_team"},
            format="json",
            **AUTH,
        )
        assert created.status_code == 201
        group_id = created.json()["id"]

        listed = api_client.get(f'{SCIM_BASE}/Groups?filter=externalId eq "entra_team"', **AUTH).json()
        assert listed["totalResults"] == 1

        added = api_client.patch(
            f"{SCIM_BASE}/Groups/{group_id}",
            {"Operations": [{"op": "add", "path": "members", "value": [{"value": "entra_member"}]}]},
            format="json",
            **AUTH,
        )
        assert added.status_code == 200
        assert member.roles.filter(code="entra_team").exists()

        removed = api_client.patch(
            f"{SCIM_BASE}/Groups/{group_id}",
            {"Operations": [{"op": "remove", "path": 'members[value eq "entra_member"]'}]},
            format="json",
            **AUTH,
        )
        assert removed.status_code == 200
        assert not member.roles.filter(code="entra_team").exists()

    def test_users_external_id_filter_is_explicit_boundary(self, api_client, scim_enabled):
        """Users 过滤仅 userName/id：externalId 明确 400 invalidFilter（联调前置边界）。"""
        resp = api_client.get(f'{SCIM_BASE}/Users?filter=externalId eq "abc"', **AUTH)
        assert resp.status_code == 400
        assert resp.json()["scimType"] == "invalidFilter"
