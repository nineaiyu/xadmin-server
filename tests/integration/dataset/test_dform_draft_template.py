# -*- coding: utf-8 -*-
"""动态表单：草稿（DRAFT）/ 模板（is_template）/ 数据字典联动。

口径：
- 草稿：`as_draft=true` 创建/编辑走轻校验（允许缺必填），`{pk}/submit` 时按
  schema 严格校验后进入 流程引擎 / 操作审批 / 直接生效 三分支；
- 模板：与表单同表（is_template），列表默认不出模板（kind=templates 只出模板），
  available-forms 与提交外键均排除模板，模板创建后标记不可变、不可绑定流程；
- 字典：选项型字段可绑定 dict（与内联 options 互斥），提交校验读字典值（fail-closed）。
"""

import pytest

from approval.models.approval import ApprovalFlow, ApprovalFlowNode
from dataset.models.dform import DynamicForm, DynamicFormSubmission
from identity.models import UserInfo
from system.models.dict import DataDict

pytestmark = pytest.mark.django_db

FORMS_URL = "/api/dataset/dynamic-forms"
SUBMISSIONS_URL = "/api/dataset/dynamic-form-submissions"


def _make_form(**overrides):
    defaults = {
        "name": "入职登记",
        "schema": {
            "fields": [
                {"key": "name", "label": "姓名", "type": "input", "required": True},
            ]
        },
    }
    defaults.update(overrides)
    return DynamicForm.objects.create(**defaults)


def _make_flow(approver, code="dform_draft_flow"):
    flow = ApprovalFlow.objects.create(name=f"流程-{code}", code=code, form_schema=[], is_active=True)
    ApprovalFlowNode.objects.create(
        flow=flow,
        name="人事确认",
        order=1,
        approve_type=ApprovalFlowNode.ApproveType.OR,
        assignee_type=ApprovalFlowNode.AssigneeType.USER,
        assignee_value=approver.username,
    )
    return flow


class TestDraftLifecycle:
    def test_draft_create_skips_required(self, auth_client, superuser):
        form = _make_form()
        resp = auth_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {}, "as_draft": True}, format="json")
        assert resp.data["code"] == 1000, resp.data
        submission = DynamicFormSubmission.objects.get(pk=resp.data["data"]["pk"])
        assert submission.status == DynamicFormSubmission.Status.DRAFT

    def test_draft_submit_strict_validation_then_effective(self, auth_client):
        form = _make_form()
        created = auth_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {}, "as_draft": True}, format="json")
        pk = created.data["data"]["pk"]

        missing = auth_client.post(f"{SUBMISSIONS_URL}/{pk}/submit", {}, format="json")
        assert missing.data["code"] == 1001, missing.data

        ok = auth_client.post(f"{SUBMISSIONS_URL}/{pk}/submit", {"data": {"name": "张三"}}, format="json")
        assert ok.data["code"] == 1000, ok.data
        submission = DynamicFormSubmission.objects.get(pk=pk)
        assert submission.status == ""
        assert submission.data == {"name": "张三"}

    def test_draft_update_allows_missing_required(self, auth_client):
        form = _make_form()
        created = auth_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {}, "as_draft": True}, format="json")
        pk = created.data["data"]["pk"]
        updated = auth_client.patch(f"{SUBMISSIONS_URL}/{pk}", {"data": {"name": ""}}, format="json")
        assert updated.data["code"] == 1000, updated.data

    def test_submit_only_for_draft(self, auth_client):
        form = _make_form()
        created = auth_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {"name": "李四"}}, format="json")
        pk = created.data["data"]["pk"]
        resp = auth_client.post(f"{SUBMISSIONS_URL}/{pk}/submit", {}, format="json")
        # 已生效单（status=""）按终态只读收敛：守卫先于「仅草稿可提交」检查
        assert resp.data["code"] == 1003, resp.data
        submission = DynamicFormSubmission.objects.get(pk=pk)
        assert submission.status == ""
        assert submission.data == {"name": "李四"}

    def test_draft_submit_with_flow_enters_engine(self, auth_client, superuser):
        approver = UserInfo.objects.create_user(username="draft_approver", password="Test@123456")
        flow = _make_flow(approver)
        form = _make_form(name="流程登记表", approval_flow=flow)
        created = auth_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {}, "as_draft": True}, format="json")
        pk = created.data["data"]["pk"]

        resp = auth_client.post(f"{SUBMISSIONS_URL}/{pk}/submit", {"data": {"name": "王五"}}, format="json")
        assert resp.data["code"] == 1000, resp.data
        submission = DynamicFormSubmission.objects.get(pk=pk)
        assert submission.status == DynamicFormSubmission.Status.PENDING
        assert submission.instance_id is not None
        assert submission.instance.biz_type == "dform_submission"

    def test_submit_flow_failure_rolls_back_saved_data(self, auth_client, monkeypatch):
        """流程发起失败必须回滚：草稿数据保持提交前原样，不能被新值覆盖或裁剪。"""
        approver = UserInfo.objects.create_user(username="draft_rollback_approver", password="Test@123456")
        flow = _make_flow(approver, code="dform_rollback_flow")
        form = _make_form(name="回滚登记表", approval_flow=flow)
        created = auth_client.post(
            f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {"name": "旧值"}, "as_draft": True}, format="json"
        )
        pk = created.data["data"]["pk"]

        from dataset.views import dform_submission as view_module

        monkeypatch.setattr(view_module, "create_flow_instance", lambda *args, **kwargs: (False, "no approver"))
        resp = auth_client.post(f"{SUBMISSIONS_URL}/{pk}/submit", {"data": {"name": "新值"}}, format="json")
        assert resp.data["code"] == 1001, resp.data
        submission = DynamicFormSubmission.objects.get(pk=pk)
        assert submission.status == DynamicFormSubmission.Status.DRAFT
        assert submission.data == {"name": "旧值"}
        assert submission.filter_data == {}

    def test_edit_legacy_submission_uses_snapshot_schema(self, auth_client):
        """驳回态编辑历史提交：按提交时 schema 校验，不报未知键/新增必填缺失。

        提交行先置 REJECTED：已生效单（status=""）属终态只读（改写等于绕过留痕），
        可继续编辑的是草稿与驳回态。
        """
        form = _make_form(
            name="历史表单",
            schema={
                "fields": [
                    {"key": "name", "label": "姓名", "type": "input", "required": True},
                    {"key": "age", "label": "年龄", "type": "number"},
                ]
            },
        )
        created = auth_client.post(
            f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {"name": "张三", "age": 30}}, format="json"
        )
        pk = created.data["data"]["pk"]
        DynamicFormSubmission.objects.filter(pk=pk).update(status=DynamicFormSubmission.Status.REJECTED)

        # 改版：删除 age、新增必填 email，并把 v1 归档进 schema_history
        form.schema_history = [{"version": form.schema_version, "schema": form.schema}]
        form.schema = {
            "fields": [
                {"key": "name", "label": "姓名", "type": "input", "required": True},
                {"key": "email", "label": "邮箱", "type": "input", "required": True},
            ]
        }
        form.schema_version = 2
        form.save(update_fields=["schema", "schema_history", "schema_version"])

        resp = auth_client.patch(f"{SUBMISSIONS_URL}/{pk}", {"data": {"name": "李四", "age": 31}}, format="json")
        assert resp.data["code"] == 1000, resp.data
        submission = DynamicFormSubmission.objects.get(pk=pk)
        assert submission.data == {"name": "李四", "age": 31}
        # 版本保持提交时版本，不用当前版本覆盖
        assert submission.schema_version == 1

    def test_other_user_cannot_submit_draft(self, api_client, normal_user, menu_factory):
        """creator 隔离：他人草稿对普通用户不可见（取值域过滤 → 404），提交无从下手。"""
        form = _make_form()
        owner = UserInfo.objects.create_user(username="draft_owner", password="Test@123456")
        submission = DynamicFormSubmission.objects.create(
            form=form, data={}, status=DynamicFormSubmission.Status.DRAFT, creator=owner, modifier=owner
        )
        list_menu = menu_factory("list:FormMySubmission", path="api/dataset/dynamic-form-submissions$", method="GET")
        submit_menu = menu_factory(
            "submit:FormMySubmission",
            path="api/dataset/dynamic-form-submissions/(?P<pk>[^/.]+)/submit$",
            method="POST",
        )
        normal_user.roles.first().menu.add(list_menu, submit_menu)
        api_client.force_authenticate(user=normal_user)
        resp = api_client.post(f"{SUBMISSIONS_URL}/{submission.pk}/submit", {}, format="json")
        # 取值域过滤后对象不存在（全局异常处理把 404 归一为 400 业务码）
        assert resp.status_code == 400, resp.data
        submission.refresh_from_db()
        assert submission.status == DynamicFormSubmission.Status.DRAFT


class TestDraftOperationApproval:
    """草稿提交 × 操作审批（表单 approval_required）：412 待审批 → 通过后自动落库。"""

    def _grant(self, normal_user, menu_factory):
        menus = [
            menu_factory("list:FormMySubmission", path="api/dataset/dynamic-form-submissions$", method="GET"),
            menu_factory("create:FormMySubmission", path="api/dataset/dynamic-form-submissions$", method="POST"),
            menu_factory(
                "submit:FormMySubmission",
                path="api/dataset/dynamic-form-submissions/(?P<pk>[^/.]+)/submit$",
                method="POST",
            ),
        ]
        normal_user.roles.first().menu.add(*menus)

    def test_draft_submit_then_auto_complete_and_replay(self, api_client, normal_user, menu_factory):
        from approval.models.approval import ApprovalRequest
        from approval.services.approval import approve_request

        approver = UserInfo.objects.create_superuser(
            username="draft_op_approver", email="draft_op@example.com", password="Test@123456"
        )
        form = _make_form(name="操作审批草稿表", approval_required=True)
        self._grant(normal_user, menu_factory)
        api_client.force_authenticate(user=normal_user)

        created = api_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {}, "as_draft": True}, format="json")
        pk = created.data["data"]["pk"]
        payload = {"data": {"name": "张三"}}

        pending = api_client.post(f"{SUBMISSIONS_URL}/{pk}/submit", payload, format="json")
        assert pending.status_code == 412, pending.data
        submission = DynamicFormSubmission.objects.get(pk=pk)
        assert submission.status == DynamicFormSubmission.Status.DRAFT

        approval = ApprovalRequest.objects.get(creator=normal_user, status=ApprovalRequest.Status.PENDING)
        ok, detail = approve_request(approval, approver)
        assert ok, detail
        submission.refresh_from_db()
        assert submission.status == ""
        assert submission.data == {"name": "张三"}

        # 审批通过后的重放（携令牌）返回成功语义，不被「仅草稿可提交」拦截
        replay = api_client.post(
            f"{SUBMISSIONS_URL}/{pk}/submit",
            payload,
            format="json",
            HTTP_X_APPROVAL_ID=str(approval.pk),
        )
        assert replay.data.get("code") == 1000, replay.data

    def test_flow_branch_does_not_burn_approval_token(self, api_client, normal_user, menu_factory):
        """同时开启 approval_required 且绑定流程：流程发起失败不得白耗一次性令牌。

        口径：令牌只属于「无流程」分支，流程分支先判先跑；失败（流程停用等）时令牌
        保持未消费，修好流程后原样重放即可成功。
        """
        from approval.models.approval import ApprovalRequest

        approver = UserInfo.objects.create_superuser(
            username="draft_flow_approver", email="draft_flow@example.com", password="Test@123456"
        )
        flow = _make_flow(approver, code="dform_draft_flow_token")
        flow.is_active = False
        flow.save(update_fields=["is_active", "updated_time"])
        form = _make_form(name="流程加操作审批草稿表", approval_required=True, approval_flow=flow)
        self._grant(normal_user, menu_factory)
        api_client.force_authenticate(user=normal_user)

        created = api_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {}, "as_draft": True}, format="json")
        pk = created.data["data"]["pk"]
        payload = {"data": {"name": "张三"}}
        approval = ApprovalRequest.objects.create(
            module="动态表单提交",
            method="POST",
            path=f"{SUBMISSIONS_URL}/{pk}/submit",
            object_pk=str(pk),
            params=payload,
            status=ApprovalRequest.Status.APPROVED,
            creator=normal_user,
            approver=approver,
        )

        failed = api_client.post(
            f"{SUBMISSIONS_URL}/{pk}/submit",
            payload,
            format="json",
            HTTP_X_APPROVAL_ID=str(approval.pk),
        )
        assert failed.data.get("code") == 1001, failed.data
        approval.refresh_from_db()
        assert approval.consume_time is None, "流程发起失败不得消费一次性令牌"
        submission = DynamicFormSubmission.objects.get(pk=pk)
        assert submission.status == DynamicFormSubmission.Status.DRAFT

        # 令牌未白耗：流程恢复后原样重放即进入流程引擎
        flow.is_active = True
        flow.save(update_fields=["is_active", "updated_time"])
        retried = api_client.post(
            f"{SUBMISSIONS_URL}/{pk}/submit",
            payload,
            format="json",
            HTTP_X_APPROVAL_ID=str(approval.pk),
        )
        assert retried.data.get("code") == 1000, retried.data
        submission.refresh_from_db()
        assert submission.status == DynamicFormSubmission.Status.PENDING


class TestFormTemplate:
    def test_template_created_and_listed_by_kind(self, auth_client):
        _make_form(name="普通表单")
        created = auth_client.post(
            FORMS_URL,
            {
                "name": "模板-入职",
                "is_template": True,
                "is_active": False,
                "schema": {"fields": [{"key": "name", "label": "姓名", "type": "input"}]},
            },
            format="json",
        )
        assert created.data["code"] == 1000, created.data

        listed = auth_client.get(FORMS_URL)
        names = [row["name"] for row in listed.data["data"]["results"]]
        assert "普通表单" in names and "模板-入职" not in names

        templates = auth_client.get(f"{FORMS_URL}?kind=templates")
        names = [row["name"] for row in templates.data["data"]["results"]]
        assert names == ["模板-入职"]

    def test_template_excluded_from_available_forms_and_submit(self, auth_client):
        template = _make_form(name="模板-A", is_template=True, is_active=True)
        available = auth_client.get(f"{SUBMISSIONS_URL}/available-forms")
        assert template.pk not in [row["pk"] for row in available.data["data"]]

        resp = auth_client.post(f"{SUBMISSIONS_URL}", {"form": template.pk, "data": {}}, format="json")
        assert resp.status_code == 400, resp.data

    def test_available_forms_truncated_at_limit(self, auth_client, monkeypatch):
        """数据源量级上限：超限只回传前 N 条并随响应给出提示（小集合接口保护）。"""
        from common.utils.datasource import truncation_detail

        monkeypatch.setattr("common.utils.datasource.DATASOURCE_MAX_ROWS", 1)
        _make_form(name="表单-A", is_active=True)
        _make_form(name="表单-B", is_active=True)

        resp = auth_client.get(f"{SUBMISSIONS_URL}/available-forms")
        assert resp.data["code"] == 1000
        assert len(resp.data["data"]) == 1
        assert resp.data["detail"] == truncation_detail()

    def test_template_flag_immutable(self, auth_client):
        form = _make_form()
        resp = auth_client.patch(f"{FORMS_URL}/{form.pk}", {"is_template": True}, format="json")
        assert resp.status_code == 400, resp.data

    def test_template_cannot_bind_flow(self, auth_client, superuser):
        approver = UserInfo.objects.create_user(username="tmpl_approver", password="Test@123456")
        flow = _make_flow(approver, code="tmpl_flow")
        resp = auth_client.post(
            FORMS_URL,
            {
                "name": "模板-流程",
                "is_template": True,
                "is_active": False,
                "approval_flow": str(flow.pk),
                "schema": {"fields": [{"key": "name", "label": "姓名", "type": "input"}]},
            },
            format="json",
        )
        assert resp.status_code == 400, resp.data


class TestDictDrivenFields:
    @pytest.fixture
    def priority_dict(self, db):
        parent = DataDict.objects.create(code="dform_priority", label="优先级", sort=1)
        DataDict.objects.create(parent=parent, code="high", label="高", value="high", sort=1)
        DataDict.objects.create(parent=parent, code="low", label="低", value="low", sort=2)
        return parent

    def _dict_form(self):
        return _make_form(
            name="字典表单",
            schema={
                "fields": [
                    {"key": "priority", "label": "优先级", "type": "select", "dict": "dform_priority"},
                ]
            },
        )

    def test_schema_rejects_invalid_dict_code(self, auth_client):
        resp = auth_client.post(
            FORMS_URL,
            {
                "name": "非法字典",
                "schema": {"fields": [{"key": "p", "label": "P", "type": "select", "dict": "Invalid-Code"}]},
            },
            format="json",
        )
        assert resp.status_code == 400, resp.data

    def test_schema_rejects_options_with_dict(self, auth_client):
        resp = auth_client.post(
            FORMS_URL,
            {
                "name": "双配置",
                "schema": {
                    "fields": [{"key": "p", "label": "P", "type": "select", "dict": "dform_priority", "options": ["a"]}]
                },
            },
            format="json",
        )
        assert resp.status_code == 400, resp.data

    def test_schema_rejects_dict_on_plain_type(self, auth_client):
        resp = auth_client.post(
            FORMS_URL,
            {
                "name": "错位字典",
                "schema": {"fields": [{"key": "p", "label": "P", "type": "input", "dict": "dform_priority"}]},
            },
            format="json",
        )
        assert resp.status_code == 400, resp.data

    def test_submit_validates_against_dict_values(self, auth_client, priority_dict):
        form = self._dict_form()
        bad = auth_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {"priority": "unknown"}}, format="json")
        assert bad.status_code == 400, bad.data

        ok = auth_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {"priority": "high"}}, format="json")
        assert ok.data["code"] == 1000, ok.data

    def test_empty_dict_fails_closed(self, auth_client):
        DataDict.objects.create(code="dform_empty", label="空字典", sort=1)
        form = _make_form(
            name="空字典表单",
            schema={"fields": [{"key": "p", "label": "P", "type": "radio", "dict": "dform_empty"}]},
        )
        resp = auth_client.post(f"{SUBMISSIONS_URL}", {"form": form.pk, "data": {"p": "any"}}, format="json")
        assert resp.status_code == 400, resp.data


class TestUploadOwnership:
    """upload 控件值归属断言：文件必须存在且由提交人上传（防引用他人文件 pk）。"""

    @staticmethod
    def _upload_form(name="附件表单"):
        return _make_form(
            name=name,
            schema={"fields": [{"key": "files", "label": "附件", "type": "upload"}]},
        )

    @staticmethod
    def _make_upload(creator, filename):
        from django.core.files.base import ContentFile

        from file.models import UploadFile

        row = UploadFile(filename=filename, is_upload=True, is_tmp=False, creator=creator)
        row.filepath.save(f"e2e/{filename}", ContentFile(b"e2e-upload"), save=True)
        return row

    def test_owner_can_submit_own_upload(self, auth_client, superuser):
        form = self._upload_form("归属-本人")
        row = self._make_upload(superuser, "owner.pdf")
        resp = auth_client.post(
            SUBMISSIONS_URL,
            {"form": form.pk, "data": {"files": [{"pk": str(row.pk), "filename": "owner.pdf"}]}},
            format="json",
        )
        assert resp.data["code"] == 1000, resp.data

    def test_others_upload_rejected(self, auth_client, normal_user):
        """引用他人文件：提交被拒（fail-closed），不落库。"""
        from django.utils.translation import gettext as _

        form = self._upload_form("归属-他人")
        row = self._make_upload(normal_user, "others.pdf")
        before = DynamicFormSubmission.objects.count()
        resp = auth_client.post(
            SUBMISSIONS_URL,
            {"form": form.pk, "data": {"files": [{"pk": str(row.pk)}]}},
            format="json",
        )
        assert resp.status_code == 400, resp.data
        assert str(resp.data["detail"] if "detail" in resp.data else resp.data)  # 可读错误
        assert _("Field {} contains files that do not belong to you").format("附件") in str(resp.data)
        assert DynamicFormSubmission.objects.count() == before

    def test_missing_file_rejected(self, auth_client):
        """不存在/非法形态的文件 pk：同样 fail-closed。"""
        import uuid

        form = self._upload_form("归属-不存在")
        resp = auth_client.post(
            SUBMISSIONS_URL,
            {"form": form.pk, "data": {"files": [{"pk": str(uuid.uuid4())}]}},
            format="json",
        )
        assert resp.status_code == 400, resp.data

        illegal = auth_client.post(
            SUBMISSIONS_URL,
            {"form": form.pk, "data": {"files": [{"pk": "not-a-uuid"}]}},
            format="json",
        )
        assert illegal.status_code == 400, illegal.data

    def test_draft_submit_rechecks_ownership(self, auth_client, normal_user, superuser):
        """草稿轻校验不查文件；提交端点按 schema 重校验时才做归属断言。"""
        form = self._upload_form("归属-草稿提交")
        others = self._make_upload(normal_user, "draft-others.pdf")
        created = auth_client.post(
            SUBMISSIONS_URL,
            {"form": form.pk, "data": {"files": [{"pk": str(others.pk)}]}, "as_draft": True},
            format="json",
        )
        assert created.data["code"] == 1000, created.data
        pk = created.data["data"]["pk"]

        rejected = auth_client.post(f"{SUBMISSIONS_URL}/{pk}/submit", {}, format="json")
        assert rejected.data["code"] == 1001, rejected.data
        assert "附件" in str(rejected.data["detail"])

        # 换成提交人自己的文件：同一链路通过（超管无豁免，仍按 creator 判定）
        own = self._make_upload(superuser, "draft-own.pdf")
        created = auth_client.post(
            SUBMISSIONS_URL,
            {"form": form.pk, "data": {"files": [{"pk": str(own.pk)}]}, "as_draft": True},
            format="json",
        )
        ok = auth_client.post(f"{SUBMISSIONS_URL}/{created.data['data']['pk']}/submit", {}, format="json")
        assert ok.data["code"] == 1000, ok.data


class TestAICatalogTemplateExclusion:
    """AI 通道与 REST 同口径：模板表单不可出现在目录里，也不能被提交。"""

    def test_catalog_and_submit_exclude_template(self, auth_client, superuser):
        from dataset.ai_declarations import _catalog, _resolve_form

        template = _make_form(name="AI模板-A", is_template=True, is_active=True)
        normal = _make_form(name="AI普通表单", is_active=True)

        form_ids = [item["form_id"] for item in _catalog(superuser)["forms"]]
        assert str(normal.pk) in form_ids
        assert str(template.pk) not in form_ids

        form, error = _resolve_form({"form_id": str(template.pk)})
        assert form is None
        assert error
