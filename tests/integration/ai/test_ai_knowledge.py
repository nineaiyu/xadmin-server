# -*- coding: utf-8 -*-
"""AI 知识库文档管理集成测试。

覆盖：上传（同名覆盖/校验）、列表轻量与详情预览（全文 + 分块摘要）、
检索即时命中、删除与启停的分块联动、仓库文档保护、sync 与上传互不越界、
权限门控。检索面即分块表——上传/删除/停用后无需额外动作即生效。
"""

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError

from ai.models.ai import AiKnowledgeChunk, AiKnowledgeDocument
from ai.services.assistant.ai import retrieve

pytestmark = pytest.mark.django_db

KNOWLEDGE_URL = "/api/ai/knowledge-documents"

DOC_CONTENT = """# 内网使用指南

## 登录说明

首次登录使用管理员分配的初始密码，登录后立即修改。

## 报表导出

报表导出在下载中心查看进度，支持 xlsx 格式。
"""


def _upload(client, name="内网使用指南", content=DOC_CONTENT):
    return client.post(KNOWLEDGE_URL, {"name": name, "content": content}, format="json")


class TestUpload:
    def test_upload_creates_document_and_chunks(self, auth_client):
        response = _upload(auth_client)
        assert response.status_code == 200, response.data
        doc = AiKnowledgeDocument.objects.get(title="内网使用指南")
        assert doc.source_type == AiKnowledgeDocument.SourceType.UPLOAD
        # 存储路径按上传者命名空间隔离（同名覆盖仅限本人文档）
        assert doc.path == f"upload/{doc.creator.pk}/内网使用指南.md"
        assert doc.chunk_count == 3
        assert AiKnowledgeChunk.objects.filter(source_path=doc.path).count() == 3
        assert doc.creator is not None
        # 检索即时命中（无需额外重建动作）
        hits = retrieve("报表导出在哪里看")
        assert any("下载中心" in item["chunk"].content for item in hits)

    def test_same_name_overwrites_in_place(self, auth_client):
        assert _upload(auth_client).status_code == 200
        updated = _upload(auth_client, content="# 内网使用指南\n\n## 新章节\n\n内容已更新")
        assert updated.status_code == 200
        assert AiKnowledgeDocument.objects.filter(title="内网使用指南").count() == 1
        doc = AiKnowledgeDocument.objects.get(title="内网使用指南")
        assert doc.chunk_count == 2
        assert not AiKnowledgeChunk.objects.filter(source_path=doc.path, content__contains="下载中心").exists()

    def test_same_name_other_creator_coexists(self, auth_client, api_client, django_user_model):
        """他人同名文档不被覆盖——上传按 creator 隔离，双方并存。"""
        assert _upload(auth_client, name="部署手册", content="管理员版本").status_code == 200
        other_admin = django_user_model.objects.create_superuser(
            username="other-admin", email="other@example.com", password="Other@123456"
        )
        api_client.force_authenticate(user=other_admin)
        response = api_client.post(KNOWLEDGE_URL, {"name": "部署手册", "content": "普通用户版本"}, format="json")
        assert response.status_code == 200, response.data

        docs = AiKnowledgeDocument.objects.filter(title="部署手册")
        assert docs.count() == 2, "两个上传者的同名文档应并存"
        mine = docs.get(creator=other_admin)
        theirs = docs.exclude(creator=other_admin).first()
        assert mine.content == "普通用户版本"
        assert theirs.content == "管理员版本", "后上传者不得改写他人文档内容"
        assert mine.path != theirs.path, "同名文档按 creator 命名空间隔离存储路径"

    def test_same_name_reupload_adopts_legacy_row(self, auth_client, superuser):
        """存量兼容：本人 legacy 全局路径同名行被收编（不产生第二份文档）。"""
        from ai.services.knowledge import ai_knowledge

        legacy = AiKnowledgeDocument.objects.create(
            path="upload/存量文档.md",
            title="存量文档",
            content="旧内容",
            source_type=AiKnowledgeDocument.SourceType.UPLOAD,
            creator=superuser,
        )
        doc, created = ai_knowledge.upsert_upload_document("存量文档", "新内容", superuser)
        assert created is False
        assert doc.pk == legacy.pk, "本人 legacy 文档应原行收编（path 不变）"
        assert doc.path == "upload/存量文档.md"
        assert doc.content == "新内容"
        assert AiKnowledgeDocument.objects.filter(title="存量文档").count() == 1

    def test_same_name_legacy_row_of_other_creator_not_touched(self, superuser, normal_user):
        """他人 legacy 全局路径同名行不收编、不改写：上传者得到自己的命名空间文档。"""
        from ai.services.knowledge import ai_knowledge

        AiKnowledgeDocument.objects.create(
            path="upload/共享笔记.md",
            title="共享笔记",
            content="他人旧内容",
            source_type=AiKnowledgeDocument.SourceType.UPLOAD,
            creator=normal_user,
        )
        doc, created = ai_knowledge.upsert_upload_document("共享笔记", "我的新内容", superuser)
        assert created is True
        assert doc.path == f"upload/{superuser.pk}/共享笔记.md"
        legacy = AiKnowledgeDocument.objects.get(path="upload/共享笔记.md")
        assert legacy.content == "他人旧内容", "他人 legacy 文档内容不得被改写"

    @pytest.mark.parametrize(
        "payload",
        [
            {"name": "   ", "content": "内容"},
            {"name": "a/b", "content": "内容"},
            {"name": "a\\b", "content": "内容"},
            {"name": "..", "content": "内容"},
            {"name": "指南", "content": "   "},
        ],
    )
    def test_upload_validation(self, auth_client, payload):
        response = auth_client.post(KNOWLEDGE_URL, payload, format="json")
        assert response.status_code == 400

    def test_upload_content_too_large(self, auth_client):
        response = _upload(auth_client, name="超大文档", content="x" * 200_001)
        assert response.status_code == 400

    def test_upload_xlsx_parsed_into_searchable_chunks(self, auth_client):
        """二进制表格解析：XLSX 按工作表切成 Markdown 小节后参与检索。"""
        import base64
        import io

        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "报销制度"
        sheet.append(["事项", "要求"])
        sheet.append(["差旅报销", "发票需在出差结束后七日内提交"])
        buffer = io.BytesIO()
        workbook.save(buffer)
        payload = {
            "name": "报销制度表格",
            "file_type": "xlsx",
            "file_b64": base64.b64encode(buffer.getvalue()).decode(),
        }
        response = auth_client.post(KNOWLEDGE_URL, payload, format="json")
        assert response.status_code == 200, response.data
        doc = AiKnowledgeDocument.objects.get(title="报销制度表格")
        assert doc.content.startswith("## 报销制度")
        assert "差旅报销" in doc.content
        assert doc.chunk_count >= 1
        hits = retrieve("差旅报销什么时候交发票")
        assert any("七日内提交" in item["chunk"].content for item in hits)

    def test_upload_xlsx_broken_payload_rejected(self, auth_client):
        response = auth_client.post(
            KNOWLEDGE_URL,
            {"name": "坏表格", "file_type": "xlsx", "file_b64": "bm90LWEtemlw"},
            format="json",
        )
        assert response.status_code == 400
        assert "XLSX" in str(response.data)


class TestPreviewAndList:
    def test_retrieve_test_endpoint(self, auth_client):
        """检索测试台：返回与问答链路同源的命中块（title/path/score/preview）。"""
        _upload(auth_client)
        body = auth_client.post(
            f"{KNOWLEDGE_URL}/test-retrieve", {"question": "报表导出在哪里看"}, format="json"
        ).json()
        assert body["code"] == 1000, body
        results = body["data"]["results"]
        assert results and results[0]["path"].startswith("upload/")
        assert "score" in results[0] and results[0]["preview"]
        # 提问停用词不计入命中：无关提问返回空列表而非报错
        empty = auth_client.post(f"{KNOWLEDGE_URL}/test-retrieve", {"question": "请解释一下什么是它？"}, format="json")
        assert empty.json()["data"]["results"] == []
        # 空问题被拒绝
        assert (
            auth_client.post(f"{KNOWLEDGE_URL}/test-retrieve", {"question": ""}, format="json").json()["code"] == 1001
        )

    def test_query_stop_tokens_do_not_trigger_false_hits(self, auth_client):
        """提问词（什么/解释/一下…）不计入命中：纯提问措辞不误命中知识块。"""
        _upload(auth_client)
        # 查询词元被停用词过滤后，剩余词元不在语料中 → 无命中（真实模型冒烟中
        # 「解释量子纠缠」曾因提问词凑够阈值误命中入职指南）
        assert retrieve("请解释一下什么是它？") == []
        # 实义词保留：正常问题仍命中
        assert retrieve("报表导出在哪里看")

    def test_retrieve_returns_content_and_chunks(self, auth_client):
        doc_pk = _upload(auth_client).json()["data"]["pk"]
        body = auth_client.get(f"{KNOWLEDGE_URL}/{doc_pk}").json()["data"]
        assert "报表导出在下载中心" in body["content"]
        assert len(body["chunks"]) == 3
        assert body["chunks"][0]["index"] == 0 and body["chunks"][0]["size"] > 0

    def test_chunk_preview_truncated_on_db_side(self, auth_client):
        """分块摘要只展示开头 120 字符：DB 侧裁剪（Left/Length），预览语义与全文长度不变。"""
        long_text = "字" * 300
        _upload(auth_client, name="超长分块文档", content=f"# 超长分块文档\n\n## 长章节\n\n{long_text}")
        doc = AiKnowledgeDocument.objects.get(title="超长分块文档")
        chunk = AiKnowledgeChunk.objects.get(source_path=doc.path, chunk_index=1)
        assert len(chunk.content) > 120
        body = auth_client.get(f"{KNOWLEDGE_URL}/{doc.pk}").json()["data"]
        preview_row = body["chunks"][1]
        assert preview_row["preview"] == chunk.content[:120]
        assert len(preview_row["preview"]) == 120
        assert preview_row["size"] == len(chunk.content)

    def test_list_is_lightweight(self, auth_client):
        _upload(auth_client)
        rows = auth_client.get(KNOWLEDGE_URL).json()["data"]["results"]
        assert rows and "content" not in rows[0] and "chunks" not in rows[0]
        assert rows[0]["chunk_count"] == 3


class TestCategory:
    def test_upload_with_category_and_filter(self, auth_client):
        """上传带分类 + 列表按分类筛选（自由文本分组）。"""
        response = auth_client.post(
            KNOWLEDGE_URL, {"name": "制度文档", "content": DOC_CONTENT, "category": "制度"}, format="json"
        )
        assert response.status_code == 200, response.data
        listed = auth_client.get(f"{KNOWLEDGE_URL}?category=制度").json()["data"]["results"]
        assert listed and listed[0]["category"] == "制度"
        # 同名覆盖未带分类时保留原分类（避免覆盖丢分组）
        auth_client.post(KNOWLEDGE_URL, {"name": "制度文档", "content": DOC_CONTENT + "\n补充"}, format="json")
        still = auth_client.get(f"{KNOWLEDGE_URL}?category=制度").json()["data"]["results"]
        assert still and still[0]["category"] == "制度"

    def test_category_explicit_clear_and_patch(self, auth_client):
        """分类语义：显式空串清空；PATCH 可改；未传保留。"""
        auth_client.post(KNOWLEDGE_URL, {"name": "分类文档", "content": DOC_CONTENT, "category": "制度"}, format="json")
        doc = AiKnowledgeDocument.objects.get(title="分类文档")
        # 同名覆盖显式传空串 = 清空
        auth_client.post(KNOWLEDGE_URL, {"name": "分类文档", "content": DOC_CONTENT, "category": ""}, format="json")
        doc.refresh_from_db()
        assert doc.category == ""
        # 管理端直接修改分类
        patched = auth_client.patch(f"{KNOWLEDGE_URL}/{doc.pk}", {"category": "研发"}, format="json")
        assert patched.status_code == 200, patched.data
        doc.refresh_from_db()
        assert doc.category == "研发"


class TestDeleteAndToggle:
    def test_delete_upload_removes_chunks(self, auth_client):
        doc_pk = _upload(auth_client).json()["data"]["pk"]
        assert auth_client.delete(f"{KNOWLEDGE_URL}/{doc_pk}").status_code == 200
        assert not AiKnowledgeChunk.objects.filter(source_path__startswith="upload/").exists()
        assert retrieve("报表导出在哪里看") == []

    def test_repo_document_delete_rejected(self, auth_client):
        repo_doc = AiKnowledgeDocument.objects.create(
            path="docs/manual.md", title="仓库手册", content="内容", source_type=AiKnowledgeDocument.SourceType.REPO
        )
        response = auth_client.delete(f"{KNOWLEDGE_URL}/{repo_doc.pk}")
        assert response.status_code == 400
        assert AiKnowledgeDocument.objects.filter(pk=repo_doc.pk).exists()

    def test_toggle_active_removes_and_restores_chunks(self, auth_client):
        doc_pk = _upload(auth_client).json()["data"]["pk"]
        off = auth_client.patch(f"{KNOWLEDGE_URL}/{doc_pk}", {"is_active": False}, format="json")
        assert off.status_code == 200, off.data
        assert AiKnowledgeChunk.objects.filter(source_path__startswith="upload/").count() == 0
        assert retrieve("报表导出在哪里看") == []
        on = auth_client.patch(f"{KNOWLEDGE_URL}/{doc_pk}", {"is_active": True}, format="json")
        assert on.status_code == 200, on.data
        assert AiKnowledgeChunk.objects.filter(source_path__startswith="upload/").count() == 3


class TestSyncIsolation:
    def test_sync_keeps_upload_documents(self, tmp_path, monkeypatch, auth_client):
        """关键守护：仓库同步（含清理）不得触碰上传文档及其分块。"""
        from ai.services.assistant import ai as ai_utils
        from ai.services.knowledge import ai_knowledge

        _upload(auth_client)
        empty_docs = tmp_path / "docs"
        empty_docs.mkdir()
        # 实现位于 ai_knowledge（ai.services.assistant.ai 仅再导出），patch 目标须与实现同源
        monkeypatch.setattr(ai_knowledge, "DOCS_DIR", empty_docs)
        monkeypatch.setattr(ai_knowledge, "ROOT_DOCS", [])
        summary = ai_utils.sync_knowledge()
        assert summary["removed"] == 0
        assert AiKnowledgeChunk.objects.filter(source_path__startswith="upload/").count() == 3
        assert any("下载中心" in item["chunk"].content for item in retrieve("报表导出在哪里看"))


class TestRepoRebuildAction:
    def test_sync_repo_action(self, auth_client, tmp_path, monkeypatch):
        from ai.services.knowledge import ai_knowledge

        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "guide.md").write_text("# Guide\n\n## Setup\n\n安装说明内容", encoding="utf-8")
        # 实现位于 ai_knowledge（ai.services.assistant.ai 仅再导出），patch 目标须与实现同源
        monkeypatch.setattr(ai_knowledge, "DOCS_DIR", docs)
        monkeypatch.setattr(ai_knowledge, "ROOT_DOCS", [])
        response = auth_client.post(f"{KNOWLEDGE_URL}/sync-repo", {}, format="json")
        assert response.status_code == 200, response.data
        # 异步契约：响应只带任务提交信息，同步摘要改经状态端点轮询（测试档 eager 同步跑完）
        data = response.json()["data"]
        assert data["state"] == "running"
        assert data["status_url"] == "sync-repo/status"
        assert AiKnowledgeDocument.objects.filter(path="docs/guide.md").exists()
        status = auth_client.get(f"{KNOWLEDGE_URL}/sync-repo/status").json()["data"]
        assert status["state"] == "done"
        assert status["summary"]["created"] == 1

    def test_sync_repo_conflict_when_already_running(self, auth_client):
        """单飞：已有同步在跑时返回 1001，不排队、不重复扫盘。"""
        from ai.services.knowledge.sync_progress import try_acquire_lock

        assert try_acquire_lock()
        response = auth_client.post(f"{KNOWLEDGE_URL}/sync-repo", {}, format="json")
        assert response.json()["code"] == 1001

    def test_sync_repo_task_error_releases_lock(self, monkeypatch):
        """任务级兜底：同步异常落 error 终态并释放单飞锁（同步入口不会永久卡死）。"""
        from ai.services.knowledge import ai_knowledge
        from ai.services.knowledge.sync_progress import get_status, try_acquire_lock
        from ai.tasks import sync_repo_task

        def _boom():
            raise RuntimeError("sync exploded")

        monkeypatch.setattr(ai_knowledge, "sync_knowledge", _boom)
        with pytest.raises(RuntimeError):
            sync_repo_task.apply(args=[])
        assert get_status()["state"] == "error"
        assert try_acquire_lock()

    def test_first_poll_after_submit_never_hits_previous_terminal_state(self, auth_client, settings):
        """提交即翻 running：上一轮随通道保留的旧终态从提交时刻起不可命中，
        首轮轮询（任务尚未被 worker 拉起）读到的只能是 running，而非旧摘要。"""
        from django.core.cache import cache

        from ai.services.knowledge.sync_progress import SYNC_STATUS_KEY, release_lock

        cache.set(
            SYNC_STATUS_KEY,
            {"state": "done", "summary": {"created": 9, "updated": 8, "removed": 7}, "finished_time": "prev"},
            3600,
        )
        settings.CELERY_TASK_ALWAYS_EAGER = False  # 只验证提交时刻的通道语义，不真跑任务
        response = auth_client.post(f"{KNOWLEDGE_URL}/sync-repo", {}, format="json")
        assert response.status_code == 200, response.data
        status = auth_client.get(f"{KNOWLEDGE_URL}/sync-repo/status").json()["data"]
        assert status["state"] == "running"
        assert "summary" not in status
        assert "finished_time" not in status
        release_lock()


class TestBatchOperations:
    def test_batch_destroy_only_uploads_and_reports_skipped_repo(self, auth_client):
        """批量删除：只删上传文档，仓库文档按 failures 明示跳过（不再静默）。"""
        _upload(auth_client, name="批量甲")
        _upload(auth_client, name="批量乙")
        repo = AiKnowledgeDocument.objects.create(
            path="docs/manual.md",
            title="仓库手册",
            content="内容",
            source_type=AiKnowledgeDocument.SourceType.REPO,
        )
        pks = [
            str(pk)
            for pk in AiKnowledgeDocument.objects.filter(source_type=AiKnowledgeDocument.SourceType.UPLOAD).values_list(
                "pk", flat=True
            )
        ]
        assert len(pks) == 2
        response = auth_client.post(f"{KNOWLEDGE_URL}/batch-destroy", pks + [str(repo.pk)], format="json")
        assert response.status_code == 200, response.data
        body = response.json()
        assert body["data"]["deleted"] == 2
        assert [item["pk"] for item in body["data"]["failures"]] == [str(repo.pk)]
        assert not AiKnowledgeDocument.objects.filter(source_type=AiKnowledgeDocument.SourceType.UPLOAD).exists()
        # 分块必须随删除清理（框架批量删除不触发 perform_destroy，此处逐条清理）
        assert not AiKnowledgeChunk.objects.filter(source_path__startswith="upload/").exists()
        assert AiKnowledgeDocument.objects.filter(pk=repo.pk).exists()

    def test_batch_toggle_updates_chunks(self, auth_client):
        """批量停用 → 分块移除退出检索；批量启用 → 分块重建。"""
        _upload(auth_client, name="批量启停甲")
        _upload(auth_client, name="批量启停乙")
        pks = [
            str(pk)
            for pk in AiKnowledgeDocument.objects.filter(source_type=AiKnowledgeDocument.SourceType.UPLOAD).values_list(
                "pk", flat=True
            )
        ]
        off = auth_client.post(f"{KNOWLEDGE_URL}/batch-toggle", {"pks": pks, "is_active": False}, format="json")
        assert off.status_code == 200, off.data
        assert off.json()["data"]["changed"] == 2
        assert AiKnowledgeChunk.objects.filter(source_path__startswith="upload/").count() == 0
        on = auth_client.post(f"{KNOWLEDGE_URL}/batch-toggle", {"pks": pks, "is_active": True}, format="json")
        assert on.status_code == 200, on.data
        assert on.json()["data"]["changed"] == 2
        assert AiKnowledgeChunk.objects.filter(source_path__startswith="upload/").count() == 6

    def test_batch_toggle_merged_rebuild(self, auth_client, monkeypatch):
        """批量启用走合并重建：多文档只触发一次批量重建，不逐文档循环。"""
        from ai.services.knowledge import ai_knowledge

        _upload(auth_client, name="合并启停甲")
        _upload(auth_client, name="合并启停乙")
        pks = [
            str(pk)
            for pk in AiKnowledgeDocument.objects.filter(source_type=AiKnowledgeDocument.SourceType.UPLOAD).values_list(
                "pk", flat=True
            )
        ]
        assert (
            auth_client.post(
                f"{KNOWLEDGE_URL}/batch-toggle", {"pks": pks, "is_active": False}, format="json"
            ).status_code
            == 200
        )
        calls = []
        original = ai_knowledge.rebuild_chunks_bulk

        def _spy(documents):
            calls.append([doc.path for doc in documents])
            return original(documents)

        monkeypatch.setattr(ai_knowledge, "rebuild_chunks_bulk", _spy)
        on = auth_client.post(f"{KNOWLEDGE_URL}/batch-toggle", {"pks": pks, "is_active": True}, format="json")
        assert on.status_code == 200, on.data
        assert on.json()["data"]["changed"] == 2
        assert len(calls) == 1 and len(calls[0]) == 2
        assert AiKnowledgeChunk.objects.filter(source_path__startswith="upload/").count() == 6
        for doc in AiKnowledgeDocument.objects.filter(source_type=AiKnowledgeDocument.SourceType.UPLOAD):
            assert doc.is_active and doc.chunk_count == 3

    @pytest.mark.parametrize("payload", [{"pks": []}, {"is_active": True}])
    def test_batch_toggle_validation(self, auth_client, payload):
        response = auth_client.post(f"{KNOWLEDGE_URL}/batch-toggle", payload, format="json")
        assert response.status_code == 400

    def test_batch_destroy_tolerates_invalid_pks(self, auth_client):
        """非法主键不得 500：DB 侧 UUID 转换失败，按「匹配不到任何文档」处理。"""
        _upload(auth_client, name="非法主键甲")
        response = auth_client.post(f"{KNOWLEDGE_URL}/batch-destroy", ["not-a-uuid", "  "], format="json")
        assert response.status_code == 200, response.data
        assert response.json()["data"]["deleted"] == 0
        assert AiKnowledgeDocument.objects.filter(title="非法主键甲").exists()

    def test_batch_toggle_tolerates_invalid_pks(self, auth_client):
        _upload(auth_client, name="非法主键乙")
        response = auth_client.post(
            f"{KNOWLEDGE_URL}/batch-toggle", {"pks": ["not-a-uuid"], "is_active": False}, format="json"
        )
        assert response.status_code == 200, response.data
        assert response.json()["data"]["changed"] == 0
        assert AiKnowledgeChunk.objects.filter(source_path__startswith="upload/").count() == 3


class TestPermissions:
    def test_anonymous_rejected(self, api_client):
        assert api_client.get(KNOWLEDGE_URL).status_code == 401

    def test_normal_user_without_menu_rejected(self, normal_user):
        from rest_framework.test import APIClient

        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        assert client.get(KNOWLEDGE_URL).status_code == 403

    def test_normal_user_with_menu_allowed(self, normal_user):
        from rest_framework.test import APIClient

        from system.models import Menu, MenuMeta

        meta = MenuMeta.objects.create(title="list:AiKnowledge")
        menu = Menu.objects.create(
            name="list:AiKnowledge",
            path="api/ai/knowledge-documents$",
            method="GET",
            menu_type=Menu.MenuChoices.PERMISSION,
            meta=meta,
        )
        normal_user.roles.first().menu.set([menu])
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        assert client.get(KNOWLEDGE_URL).status_code == 200


# ---------------------------------------------------------------- 7.3 二进制文档解析


def _build_pdf(text: str) -> bytes:
    """构造含单行文本的最小合法 PDF（pypdf 可解析；测试专用）。"""
    import io

    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{index} 0 obj\n".encode() + body + b"\nendobj\n")
    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode())
    return out.getvalue()


def _build_docx(text: str) -> bytes:
    """构造含单段文本的最小 DOCX（python-docx 生成；测试专用）。"""
    import io

    import docx

    out = io.BytesIO()
    docx.Document().save(out)  # 空文档建立包结构后追加段落
    document = docx.Document(io.BytesIO(out.getvalue()))
    document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


class TestBinaryDocumentUpload:
    """PDF/DOCX 上传：解析为纯文本入库，检索/分块链路零改动。"""

    def test_pdf_upload_extracts_text_and_searchable(self, auth_client):
        import base64

        payload = {
            "name": "平台白皮书",
            "file_type": "pdf",
            "file_b64": base64.b64encode(_build_pdf("xadmin white paper chapter one")).decode(),
        }
        response = auth_client.post(KNOWLEDGE_URL, payload, format="json")
        assert response.status_code == 200, response.data
        doc = AiKnowledgeDocument.objects.get(title="平台白皮书")
        assert "white paper" in doc.content
        assert AiKnowledgeChunk.objects.filter(source_path=doc.path).exists()
        hits = retrieve("white paper")
        assert any("white paper" in item["chunk"].content for item in hits)

    def test_docx_upload_extracts_text(self, auth_client):
        import base64

        payload = {
            "name": "入职手册",
            "file_type": "docx",
            "file_b64": base64.b64encode(_build_docx("入职手册正文内容")).decode(),
        }
        response = auth_client.post(KNOWLEDGE_URL, payload, format="json")
        assert response.status_code == 200, response.data
        doc = AiKnowledgeDocument.objects.get(title="入职手册")
        assert "入职手册正文内容" in doc.content

    def test_binary_upload_requires_both_fields(self, auth_client):
        import base64

        response = auth_client.post(
            KNOWLEDGE_URL, {"name": "半载荷", "file_b64": base64.b64encode(_build_pdf("x")).decode()}, format="json"
        )
        assert response.status_code == 400
        response = auth_client.post(KNOWLEDGE_URL, {"name": "半载荷", "file_type": "pdf"}, format="json")
        assert response.status_code == 400
        assert not AiKnowledgeDocument.objects.filter(title="半载荷").exists()

    def test_invalid_base64_rejected(self, auth_client):
        response = auth_client.post(
            KNOWLEDGE_URL, {"name": "坏载荷", "file_type": "pdf", "file_b64": "not-base64!!"}, format="json"
        )
        assert response.status_code == 400

    def test_broken_pdf_rejected(self, auth_client):
        import base64

        response = auth_client.post(
            KNOWLEDGE_URL,
            {"name": "坏PDF", "file_type": "pdf", "file_b64": base64.b64encode(b"%PDF-1.4 broken").decode()},
            format="json",
        )
        assert response.status_code == 400
        assert not AiKnowledgeDocument.objects.filter(title="坏PDF").exists()

    def test_unsupported_binary_type_rejected(self, auth_client):
        import base64

        response = auth_client.post(
            KNOWLEDGE_URL,
            {"name": "exe文档", "file_type": "exe", "file_b64": base64.b64encode(b"MZ").decode()},
            format="json",
        )
        assert response.status_code == 400

    def test_text_upload_contract_unchanged(self, auth_client):
        """文本直传路径零变化（回归护栏）。"""
        assert _upload(auth_client, name="纯文本回归").status_code == 200


class TestUploadAsyncIngest:
    def test_defer_marks_pending_before_task(self, monkeypatch):
        """异步入口：先落库为 PENDING，任务完成前不假装已生成分块。"""
        from ai.services.knowledge import ai_knowledge

        monkeypatch.setattr(ai_knowledge, "schedule_upload_ingest", lambda _doc: None)

        doc, created = ai_knowledge.upsert_upload_document("异步文档", "# 标题\n\n## 小节\n\n正文", defer_chunks=True)

        assert created is True
        assert doc.ingest_status == AiKnowledgeDocument.IngestStatus.PENDING
        assert doc.chunk_count == 0

    def test_task_marks_success(self, superuser):
        from ai.services.knowledge import ai_knowledge
        from ai.tasks import ingest_upload_document_task

        doc, _ = ai_knowledge.upsert_upload_document(
            "任务文档", "# 标题\n\n## 小节\n\n正文", superuser, defer_chunks=True
        )
        ingest_upload_document_task.apply(args=[str(doc.pk)])

        doc.refresh_from_db()
        assert doc.ingest_status == AiKnowledgeDocument.IngestStatus.SUCCESS
        assert doc.chunk_count >= 1

    def test_task_failure_keeps_reason(self, superuser, monkeypatch):
        from ai.services.knowledge import ai_knowledge
        from ai.tasks import ingest_upload_document_task

        doc, _ = ai_knowledge.upsert_upload_document("失败文档", "# 标题\n\n正文", superuser, defer_chunks=True)

        def boom(_doc):
            raise RuntimeError("chunk build failed")

        monkeypatch.setattr(ai_knowledge, "rebuild_chunks", boom)
        ingest_upload_document_task.apply(args=[str(doc.pk)])

        doc.refresh_from_db()
        assert doc.ingest_status == AiKnowledgeDocument.IngestStatus.FAILED
        assert "chunk build failed" in doc.ingest_error

    def test_task_removes_chunks_when_document_deleted_mid_rebuild(self, superuser, monkeypatch):
        """排队/重建期间文档被删除：不得留下 upload/ 前缀的孤儿分块。

        上传前缀不在 sync_knowledge 的清理范围内，残留分块会永久参与检索，
        把已删除文档的内容继续喂给所有用户。
        """
        from ai.services.knowledge import ai_knowledge
        from ai.tasks import ingest_upload_document_task

        doc, _ = ai_knowledge.upsert_upload_document("并发删除文档", "# 标题\n\n## 小节\n\n正文", superuser)
        path = doc.path
        original = ai_knowledge.rebuild_chunks

        def _rebuild_then_document_removed(target):
            count = original(target)
            AiKnowledgeDocument.objects.filter(pk=target.pk).delete()
            return count

        monkeypatch.setattr(ai_knowledge, "rebuild_chunks", _rebuild_then_document_removed)
        result = ingest_upload_document_task.apply(args=[str(doc.pk)]).result

        assert result == {"ok": False, "detail": "document removed"}
        assert not AiKnowledgeChunk.objects.filter(source_path=path).exists()


class TestSyncMissingDocsGuard:
    """docs/ 不可用时同步必须失败：不能把「镜像没带文档」当成「文件全被删」清空知识库。"""

    def test_missing_docs_dir_aborts_without_deleting(self, tmp_path, monkeypatch):
        from ai.models.ai import AiKnowledgeDocument
        from ai.services.knowledge import ai_knowledge

        existing = AiKnowledgeDocument.objects.create(
            path="docs/keep.md",
            source_type=AiKnowledgeDocument.SourceType.REPO,
            title="保留",
            content="内容",
            content_hash=AiKnowledgeDocument.hash_content("内容"),
        )
        monkeypatch.setattr(ai_knowledge, "DOCS_DIR", tmp_path / "missing-docs")
        monkeypatch.setattr(ai_knowledge, "ROOT_DOCS", [])

        with pytest.raises(DjangoValidationError):
            ai_knowledge.sync_knowledge()

        assert AiKnowledgeDocument.objects.filter(pk=existing.pk).exists()

    def test_existing_empty_docs_dir_skips_cleanup(self, tmp_path, monkeypatch):
        from ai.models.ai import AiKnowledgeDocument
        from ai.services.knowledge import ai_knowledge

        existing = AiKnowledgeDocument.objects.create(
            path="docs/keep.md",
            source_type=AiKnowledgeDocument.SourceType.REPO,
            title="保留",
            content="内容",
            content_hash=AiKnowledgeDocument.hash_content("内容"),
        )
        empty_docs = tmp_path / "docs"
        empty_docs.mkdir()
        monkeypatch.setattr(ai_knowledge, "DOCS_DIR", empty_docs)
        monkeypatch.setattr(ai_knowledge, "ROOT_DOCS", [])

        summary = ai_knowledge.sync_knowledge()

        assert summary["removed"] == 0
        assert summary["cleanup_skipped"] is True
        assert AiKnowledgeDocument.objects.filter(pk=existing.pk).exists()


class TestSyncUnreadableDocumentGuard:
    """单个文档读取失败（权限/瞬时 IO）不得被当成「文件已删除」清掉登记与分块。"""

    def test_unreadable_document_kept(self, tmp_path, monkeypatch):
        from ai.services.knowledge import ai_knowledge

        content = "内容"
        kept = AiKnowledgeDocument.objects.create(
            path="docs/guide.md",
            source_type=AiKnowledgeDocument.SourceType.REPO,
            title="指南",
            content=content,
            content_hash=AiKnowledgeDocument.hash_content(content),
        )
        AiKnowledgeChunk.objects.create(
            source_path="docs/guide.md",
            title="指南",
            chunk_index=0,
            content=content,
            content_hash=AiKnowledgeDocument.hash_content(content),
        )
        docs = tmp_path / "docs"
        docs.mkdir()
        readable = docs / "ok.md"
        readable.write_text("# OK\n\n## 小节\n\n正文", encoding="utf-8")

        class _Unreadable:
            def read_text(self, *args, **kwargs):
                raise OSError("permission denied")

        monkeypatch.setattr(ai_knowledge, "DOCS_DIR", docs)
        monkeypatch.setattr(ai_knowledge, "ROOT_DOCS", [])
        # 一个可读 + 一个读取失败：seen_paths 非空才会走到清理分支（缺陷触发面）
        monkeypatch.setattr(
            ai_knowledge,
            "_iter_doc_files",
            lambda: [(readable, "docs/ok.md"), (_Unreadable(), "docs/guide.md")],
        )

        summary = ai_knowledge.sync_knowledge()

        assert summary["removed"] == 0
        assert AiKnowledgeDocument.objects.filter(pk=kept.pk).exists()
        assert AiKnowledgeChunk.objects.filter(source_path="docs/guide.md").exists()
