# -*- coding: utf-8 -*-
"""字段级审计 diff 集成测试（白名单模型的 update 写入 OperationLog.changes）。"""

import json

import pytest

from audit.models import OperationLog
from notifications.models import MessageContent

pytestmark = pytest.mark.django_db

NOTICE_URL = "/api/notifications/notice-messages"


@pytest.fixture
def notice(db, superuser):
    return MessageContent.objects.create(title="审计测试", message="<p>v1</p>", notice_type=2)


def test_update_records_changes(auth_client, notice, monkeypatch, django_capture_on_commit_callbacks):
    # SysConfig 有存储级缓存（settings 回退值只在首读时生效），
    # 单测内扩容白名单走 patch property（与 test_export_record 的 SysConfig 覆写范式一致）
    from common.core.config import SysConfig

    monkeypatch.setattr(
        type(SysConfig), "AUDIT_DIFF_MODELS", property(lambda self: ["notifications.MessageContent"]), raising=False
    )
    with django_capture_on_commit_callbacks(execute=True):
        resp = auth_client.patch(f"{NOTICE_URL}/{notice.pk}", {"title": "审计测试v2"}, format="json")
    assert resp.status_code == 200, resp.data

    log = OperationLog.objects.filter(path__icontains="notice-messages", method="PATCH").latest("id")
    changes = json.loads(log.changes)
    assert changes["title"]["old"] == "审计测试"
    assert changes["title"]["new"] == "审计测试v2"
    # 中间件从 detail 路由 URL kwargs 提取对象主键（转 str 存储）
    assert log.object_pk == str(notice.pk)


def test_non_whitelisted_model_not_recorded(auth_client, notice, django_capture_on_commit_callbacks):
    """非白名单模型（MessageContent 不在默认清单内）：不记录 diff，也不额外查询。"""
    with django_capture_on_commit_callbacks(execute=True):
        resp = auth_client.patch(f"{NOTICE_URL}/{notice.pk}", {"title": "审计测试v3"}, format="json")
    assert resp.status_code == 200, resp.data

    log = OperationLog.objects.filter(path__icontains="notice-messages", method="PATCH").latest("id")
    assert not log.changes


def test_batch_update_records_changes(auth_client, role, django_capture_on_commit_callbacks, monkeypatch):
    """批量更新复用单条审计钩子（批量复用单条审计钩子）：白名单模型的治理字段经 batch-update
    改动同样落 changes old/new 明细，不得整批绕过审计。"""
    from common.core.config import SysConfig

    monkeypatch.setattr(
        type(SysConfig), "AUDIT_DIFF_MODELS", property(lambda self: ["identity.UserRole"]), raising=False
    )
    with django_capture_on_commit_callbacks(execute=True):
        resp = auth_client.post(
            "/api/identity/role/batch-update",
            {"pks": [str(role.pk)], "fields": {"is_active": False}},
            format="json",
        )
    assert resp.data["code"] == 1000, resp.data
    assert resp.data["data"]["updated"] == 1

    log = OperationLog.objects.filter(path__icontains="role/batch-update", method="POST").latest("id")
    changes = json.loads(log.changes)
    # JSON 序列化后的布尔为字符串口径（与单条 update 的 changes 同源）
    assert changes["is_active"]["old"] in (True, "True")
    assert changes["is_active"]["new"] in (False, "False")


def test_batch_update_merges_changes_for_multiple_rows(
    auth_client, role, django_capture_on_commit_callbacks, monkeypatch
):
    """多行批更新不得互相覆盖：每行 diff 以 `字段@pk` 区分全部保留。"""
    from common.core.config import SysConfig
    from identity.models import UserRole

    other = UserRole.objects.create(name="批量审计角色", code="batch-audit-role")
    monkeypatch.setattr(
        type(SysConfig), "AUDIT_DIFF_MODELS", property(lambda self: ["identity.UserRole"]), raising=False
    )
    with django_capture_on_commit_callbacks(execute=True):
        resp = auth_client.post(
            "/api/identity/role/batch-update",
            {"pks": [str(role.pk), str(other.pk)], "fields": {"is_active": False}},
            format="json",
        )
    assert resp.data["code"] == 1000, resp.data
    assert set(resp.data["data"]["success"]) == {str(role.pk), str(other.pk)}

    log = OperationLog.objects.filter(path__icontains="role/batch-update", method="POST").latest("id")
    changes = json.loads(log.changes)
    for pk in (str(role.pk), str(other.pk)):
        assert changes[f"is_active@{pk}"]["new"] in (False, "False")
    assert "is_active" not in changes


def test_default_whitelist_covers_user_management(settings):
    """默认白名单覆盖「用户管理」：它是当前唯一挂「变更历史」入口的页面。

    回归守护：默认清单曾被置空 → 变更历史弹窗的字段明细恒为空（前端显示「—」），
    用户改了性别/昵称也看不到任何 diff。
    """
    assert "identity.UserInfo" in (settings.AUDIT_DIFF_MODELS or [])


def test_user_update_records_changes_by_default(
    auth_client, superuser, normal_user, django_capture_on_commit_callbacks
):
    """默认白名单下的端到端：用户管理改性别/昵称即落 changes（变更明细可见）。"""
    with django_capture_on_commit_callbacks(execute=True):
        resp = auth_client.patch(
            f"/api/identity/user/{normal_user.pk}", {"gender": 2, "nickname": "改名"}, format="json"
        )
    assert resp.status_code == 200, resp.data

    log = OperationLog.objects.filter(path=f"/api/identity/user/{normal_user.pk}", method="PATCH").latest("id")
    changes = json.loads(log.changes)
    assert changes["gender"]["old"] == "0"
    assert changes["gender"]["new"] == "2"
    assert changes["nickname"]["new"] == "改名"


def test_list_request_has_no_object_pk(auth_client, django_capture_on_commit_callbacks):
    """计划 Task 2.3：list/create 等无 pk 路由的日志行 object_pk 留空（仅 detail 路由提取）。

    GET 不在 API_LOG_METHODS 白名单，用 POST create（同样无 pk kwargs）验证。
    """
    with django_capture_on_commit_callbacks(execute=True):
        resp = auth_client.post("/api/system/dict", {"code": "oplog-pk-none", "label": "对象定位"}, format="json")
    assert resp.status_code == 200, resp.data

    log = OperationLog.objects.filter(path="/api/system/dict", method="POST").latest("id")
    assert not log.object_pk


def test_credential_fields_not_recorded_in_changes(normal_user, monkeypatch):
    """凭据字段（密码哈希 / OTP 密钥）不进字段级变更历史。

    审计只需证明「改过」；复制哈希/密文会让操作日志变成第二份凭据存储。
    """
    from django.contrib.auth.hashers import make_password

    import common.core.modelset.crud as crud_module
    from common.core.modelset import BaseModelSet
    from identity.models import UserInfo

    class _DummyViewSet(BaseModelSet):
        queryset = UserInfo.objects.all()

    old_values = UserInfo.objects.filter(pk=normal_user.pk).values().first()
    normal_user.password = make_password("New@123456")
    normal_user.otp_secret_key = "OTPSECRET"
    normal_user.nickname = "新昵称"
    normal_user.save(update_fields=["password", "otp_secret_key", "nickname"])

    class _Request:
        pass

    request = _Request()
    monkeypatch.setattr(crud_module, "get_current_request", lambda: request)
    _DummyViewSet()._stash_audit_changes(old_values)

    changes = request.operation_log_changes
    assert "password" not in changes
    assert "otp_secret_key" not in changes
    assert changes["nickname"]["new"] == "新昵称"


def test_m2m_changes_recorded(auth_client, superuser, menu_factory, monkeypatch, django_capture_on_commit_callbacks):
    """M2M 关系变更纳入 diff（角色菜单授权）：与标量字段同形态落 changes。"""
    from common.core.config import SysConfig
    from identity.models import UserRole

    monkeypatch.setattr(
        type(SysConfig), "AUDIT_DIFF_MODELS", property(lambda self: ["identity.UserRole"]), raising=False
    )
    role = UserRole.objects.create(name="审计角色", code="audit-diff-m2m")
    menu = menu_factory("授权菜单", path="api/audit-m2m$", method="GET")

    with django_capture_on_commit_callbacks(execute=True):
        resp = auth_client.put(
            f"/api/identity/role/{role.pk}",
            {"name": "审计角色v2", "code": "audit-diff-m2m", "menu": [str(menu.pk)], "fields": {}},
            format="json",
        )
    assert resp.status_code == 200, resp.data

    log = OperationLog.objects.filter(path=f"/api/identity/role/{role.pk}", method="PUT").latest("id")
    changes = json.loads(log.changes)
    assert changes["name"]["old"] == "审计角色"
    assert changes["name"]["new"] == "审计角色v2"
    assert not changes["menu"]["old"]
    assert changes["menu"]["new"] == str(menu.pk)


def test_m2m_unchanged_not_recorded(
    auth_client, superuser, menu_factory, monkeypatch, django_capture_on_commit_callbacks
):
    """M2M 未变化的 update 不产生该字段 diff（groups 等恒空关系亦无噪声）。"""
    from common.core.config import SysConfig
    from identity.models import UserRole

    monkeypatch.setattr(
        type(SysConfig), "AUDIT_DIFF_MODELS", property(lambda self: ["identity.UserRole"]), raising=False
    )
    role = UserRole.objects.create(name="无变化角色", code="audit-diff-m2m-2")

    with django_capture_on_commit_callbacks(execute=True):
        resp = auth_client.put(
            f"/api/identity/role/{role.pk}",
            {"name": "无变化角色v2", "code": "audit-diff-m2m-2", "fields": {}},
            format="json",
        )
    assert resp.status_code == 200, resp.data

    log = OperationLog.objects.filter(path=f"/api/identity/role/{role.pk}", method="PUT").latest("id")
    changes = json.loads(log.changes)
    assert "menu" not in changes
    assert changes["name"]["new"] == "无变化角色v2"
