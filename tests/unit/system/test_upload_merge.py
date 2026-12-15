# -*- coding:utf-8 -*-
"""分片上传拆分后的模块边界守护（合并落盘 / 分片清理在 upload_merge，协议入口仍在 upload_chunk）。

拆分只为行数门禁：``init_session`` / ``store_part`` / ``complete_session`` / ``abort_session`` /
``auto_clean_upload_sessions`` 仍在 upload_chunk，存储侧实现（命名、合并、CAS 迁移、分片清理）
在 upload_merge，且两侧必须是**同一份对象**——否则 complete / abort / 清理任务会各走一套实现。
"""

from datetime import timedelta
from types import SimpleNamespace

from django.utils import timezone

from file.utils import upload_chunk, upload_merge

# 协议入口：调用方（视图 / 清理任务）与测试都从这里取，拆分后不得缺失
ENTRY_POINTS = (
    "init_session",
    "store_part",
    "complete_session",
    "abort_session",
    "auto_clean_upload_sessions",
    "normalize_content_hash",
    "part_storage_name",
    "ContentHashMismatch",
)

# 存储侧实现：定义在 upload_merge，经 upload_chunk 转出
MERGE_HELPERS = (
    "part_storage_name",
    "_merge_and_store",
    "_merge_claim_expired",
    "_merge_stale_cutoff",
    "_transition_and_purge",
    "_purge_parts",
    "_delete_storage_objects",
    "ContentHashMismatch",
    "CHECKSUM_MISMATCH_CODE",
    "MERGE_STALE_SECONDS",
)


class TestModuleBoundary:
    def test_protocol_entry_points_stay_in_upload_chunk(self):
        for name in ENTRY_POINTS:
            assert hasattr(upload_chunk, name), name

    def test_merge_helpers_are_shared_objects(self):
        """转出的必须是同一对象而不是副本：monkeypatch / 行为口径才不会分叉。"""

        for name in MERGE_HELPERS:
            assert getattr(upload_chunk, name) is getattr(upload_merge, name), name


class TestStorageNaming:
    def test_part_storage_name_shape_unchanged(self):
        """8 位补零是已落盘分片的存储命名口径，改名等于让存量分片找不到。"""

        assert upload_merge.part_storage_name(42, 7) == "upload_sessions/42/part-00000007"
        assert upload_merge.part_storage_name("s", 0) == "upload_sessions/s/part-00000000"


class TestMergeClaimExpiry:
    def test_expiry_follows_stale_threshold(self):
        now = timezone.now()
        threshold = upload_merge.MERGE_STALE_SECONDS
        fresh = SimpleNamespace(updated_time=now)
        stale = SimpleNamespace(updated_time=now - timedelta(seconds=threshold + 1))

        assert upload_merge._merge_claim_expired(fresh) is False
        assert upload_merge._merge_claim_expired(stale) is True
        # 无活动时间（老数据 / 已脱离库的行）按「未过期」处理，交给认领 CAS 判定
        assert upload_merge._merge_claim_expired(SimpleNamespace(updated_time=None)) is False


class TestStorageCleanup:
    def test_single_delete_failure_does_not_stop_the_rest(self, monkeypatch):
        """单个存储对象清理失败只告警：不得中断其余分片清理与会话状态流转。"""

        deleted: list[str] = []

        class _Storage:
            def delete(self, name: str) -> None:
                deleted.append(name)
                if name.endswith("part-00000001"):
                    raise OSError("storage hiccup")

        monkeypatch.setattr(upload_merge, "default_storage", _Storage())
        upload_merge._delete_storage_objects(
            [
                "upload_sessions/1/part-00000000",
                "upload_sessions/1/part-00000001",
                "upload_sessions/1/part-00000002",
            ]
        )

        assert [name.rsplit("-", 1)[-1] for name in deleted] == ["00000000", "00000001", "00000002"]
