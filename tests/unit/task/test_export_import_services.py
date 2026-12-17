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


class TestCustomExportFormatter:
    """标准扩展点 core.data.export_formatter 的同步 / 异步导出接线。"""

    @pytest.fixture(autouse=True)
    def _reset_extensions(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    @staticmethod
    def _register(cid, provider, metadata):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import EXPORT_FORMATTER_POINT

        return get_extension_hub().register(EXPORT_FORMATTER_POINT, cid, provider, metadata=metadata)

    def test_mime_and_suffix_follow_formatter_metadata(self):
        from task.services._export import export_file_suffix, mime_type_for

        self._register(
            "unit.md",
            lambda dataset, options=None: b"#",
            {"format": "md", "mime": "text/markdown", "suffix": "md"},
        )
        assert export_file_suffix("md") == "md"
        assert mime_type_for("md") == "text/markdown"
        # 未登记格式仍按既有白名单回落
        assert export_file_suffix("csv/../../evil") == "xlsx"
        assert mime_type_for("unknown") == "application/octet-stream"

    def test_sync_export_data_uses_formatter(self, superuser):
        from rest_framework.test import APIRequestFactory, force_authenticate

        from system.views.admin.dict import DataDictViewSet

        self._register(
            "unit.md",
            lambda dataset, options=None: b"# custom",
            {"format": "md", "mime": "text/markdown", "suffix": "md"},
        )
        request = APIRequestFactory().get("/api/system/dict/export-data?type=md")
        force_authenticate(request, user=superuser)
        response = DataDictViewSet.as_view({"get": "export_data"})(request)
        assert response.status_code == 200
        assert response["Content-Type"] == "text/markdown"
        assert response.content == b"# custom"
        assert ".md" in response["Content-Disposition"]

    def test_sync_export_data_formatter_error_returns_readable_400(self, superuser):
        import json

        from rest_framework.test import APIRequestFactory, force_authenticate

        from system.views.admin.dict import DataDictViewSet

        def broken(dataset, options=None):
            raise RuntimeError("formatter boom")

        self._register("unit.bad_md", broken, {"format": "md"})
        request = APIRequestFactory().get("/api/system/dict/export-data?type=md")
        force_authenticate(request, user=superuser)
        response = DataDictViewSet.as_view({"get": "export_data"})(request)
        assert response.status_code == 400
        payload = json.loads(response.content)
        assert payload["code"] == 1001
        assert payload["detail"]
        assert "formatter boom" not in response.content.decode()

    def test_builtin_xlsx_and_csv_unaffected(self, superuser):
        from rest_framework.test import APIRequestFactory, force_authenticate

        from system.views.admin.dict import DataDictViewSet

        factory = APIRequestFactory()
        for fmt in ("xlsx", "csv"):
            request = factory.get(f"/api/system/dict/export-data?type={fmt}")
            force_authenticate(request, user=superuser)
            response = DataDictViewSet.as_view({"get": "export_data"})(request)
            assert response.status_code == 200
            assert hasattr(response, "streaming_content")

    def test_async_export_uses_formatter_and_records_mime(self, superuser):
        from task.services import run_async_export

        self._register(
            "unit.md",
            lambda dataset, options=None: b"# async",
            {"format": "md", "mime": "text/markdown", "suffix": "md"},
        )
        record = ExportRecord.objects.create(
            name="custom-md", path="/api/system/dict/export-async", file_format="md", creator=superuser
        )
        run_async_export(str(record.pk), DICT_VIEW_PATH, {"type": "md"}, superuser.pk)

        record.refresh_from_db()
        assert record.status == ExportRecord.Status.SUCCESS, record.error
        assert record.file_id is not None
        assert record.file.filepath.name.endswith(".md")
        assert record.file.mime_type == "text/markdown"
        with record.file.filepath.open("rb") as handle:
            assert handle.read() == b"# async"
