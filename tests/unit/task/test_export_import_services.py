# -*- coding: utf-8 -*-
"""task 服务层：异步导入的终态通知口径与导出产物的文件名收敛。"""

import pytest

from common import notifications
from task.models.export import ExportRecord
from task.models.import_ import ImportRecord

pytestmark = pytest.mark.django_db

DICT_VIEW_PATH = "system.views.admin.dict.DataDictViewSet"
# 超长 code（>64）制造字段级校验失败：整批行必然全为失败行
LONG_CODE = "imp-" + "x" * 100
CSV_ALL_BAD = b"code,label\n" + "".join(f"{LONG_CODE}{i},Bad{i}\n" for i in range(3)).encode()


@pytest.fixture
def import_messages(monkeypatch):
    """捕获导入终态站内信的载荷（不落真实通知，只留 task 字典）。"""
    captured = []

    class _Message:
        def __init__(self, user, task):
            self.user = user
            self.task = task

        def publish(self):
            captured.append(self.task)

    monkeypatch.setattr(notifications, "ImportDataMessage", _Message)
    return captured


def _post_import(user, body, action="create"):
    from rest_framework.test import APIRequestFactory, force_authenticate

    from system.views.admin.dict import DataDictViewSet

    factory = APIRequestFactory()
    request = factory.post(f"/api/system/dict/import-async?action={action}", body, content_type="text/csv")
    force_authenticate(request, user=user)
    return DataDictViewSet.as_view({"post": "import_async"})(request)


class TestImportAbortNotification:
    def test_aborted_import_notifies_failure(self, superuser, monkeypatch, import_messages):
        """失败率超限中止的导入按失败口径通知（成功行已回滚，记录为 FAILURE）。"""
        from django.utils.translation import gettext as _

        from common.core.config import SysConfig

        monkeypatch.setattr(type(SysConfig), "IMPORT_FAIL_RATE_LIMIT", property(lambda self: 0.3), raising=False)
        response = _post_import(superuser, CSV_ALL_BAD)
        assert response.data["code"] == 1000

        record = ImportRecord.objects.get(pk=response.data["data"]["record_id"])
        record.refresh_from_db()
        assert record.status == ImportRecord.Status.FAILURE
        assert record.success_rows == 0
        assert import_messages, "导入终态应发一条站内信"
        task = import_messages[-1]
        assert task["state"] is False
        # 文案断言与产文同源取 gettext（本机装 .mo 为中文、CI 无 .mo 为英文源串）
        assert str(task["status"]) == _("Operation failed")


class TestExportArtifactFilename:
    def test_unregistered_format_falls_back_to_registered_suffix(self, superuser):
        """未登记的 type 不得进入产物路径：带路径分隔符的取值回落 xlsx 并正常完成。"""
        from task.services import run_async_export

        record = ExportRecord.objects.create(
            name="format-guard",
            path="/api/system/dict/export-data",
            file_format="csv/../../evil",
            creator=superuser,
        )
        run_async_export(str(record.pk), DICT_VIEW_PATH, {"type": "csv/../../evil"}, superuser.pk)

        record.refresh_from_db()
        assert record.status == ExportRecord.Status.SUCCESS, record.error
        assert record.file_id is not None
        assert record.file.filepath.name.endswith(".xlsx")

    @pytest.mark.parametrize(
        ("given", "expected"),
        [("xlsx", "xlsx"), ("CSV", "csv"), ("csv/../../evil", "xlsx"), ("", "xlsx"), (None, "xlsx")],
    )
    def test_export_file_suffix_whitelist(self, given, expected):
        from task.services._export import export_file_suffix

        assert export_file_suffix(given) == expected
