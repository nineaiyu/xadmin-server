# -*- coding: utf-8 -*-
"""文件存储搬迁守护测试。

用两个本地 FileSystemStorage 模拟「源 / 目标」两端（不依赖真实 S3），覆盖：
幂等搬迁（断点续搬）/ 冲突不覆盖 / --overwrite / dry-run / verify / 去重与 limit。
"""

import hashlib

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage

from common.storage import MirrorStorage
from file.models import UploadFile
from file.utils.storage_migrate import (
    get_remote_storage,
    iter_upload_names,
    migrate_uploads,
    object_md5,
    summary_line,
)

pytestmark = pytest.mark.django_db


def _make_storage(tmp_path, name: str) -> FileSystemStorage:
    location = tmp_path / name
    location.mkdir(parents=True, exist_ok=True)
    return FileSystemStorage(location=str(location), base_url=f"/{name}/")


def _create_upload(storage, name: str, content: bytes, creator=None) -> UploadFile:
    saved = storage.save(name, ContentFile(content))
    return UploadFile.objects.create(
        filepath=saved,
        filename=saved.rsplit("/", 1)[-1],
        filesize=len(content),
        md5sum=hashlib.md5(content).hexdigest(),  # noqa: S324 文件指纹（非安全用途）
        creator=creator,
        modifier=creator,
    )


class _DelegatingStorage:
    """非 FileSystemStorage 的远端替身（对象存储不可用时命令会拒绝执行）。"""

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, item):
        return getattr(self.inner, item)


class TestMigrateUploads:
    def test_push_copies_then_skips(self, tmp_path, superuser):
        source = _make_storage(tmp_path, "src")
        target = _make_storage(tmp_path, "dst")
        _create_upload(source, "a/one.txt", b"one", superuser)
        _create_upload(source, "a/two.txt", b"two", superuser)

        stats = migrate_uploads(source, target)
        assert stats["scanned"] == 2
        assert stats["copied"] == 2
        assert stats["failed"] == 0
        assert target.exists("a/one.txt") and target.exists("a/two.txt")
        with target.open("a/one.txt", "rb") as file:
            assert file.read() == b"one"

        # 幂等：第二次全部跳过（断点续搬语义）
        stats = migrate_uploads(source, target)
        assert stats["copied"] == 0
        assert stats["skipped"] == 2

    def test_conflict_not_overwritten_by_default(self, tmp_path, superuser):
        source = _make_storage(tmp_path, "src")
        target = _make_storage(tmp_path, "dst")
        _create_upload(source, "c/doc.txt", b"new-content", superuser)
        target.save("c/doc.txt", ContentFile(b"other-length-content"))

        stats = migrate_uploads(source, target)
        assert stats["conflict"] == 1
        assert stats["copied"] == 0
        with target.open("c/doc.txt", "rb") as file:
            assert file.read() == b"other-length-content"

        # --overwrite 显式覆盖
        stats = migrate_uploads(source, target, overwrite=True)
        assert stats["copied"] == 1
        with target.open("c/doc.txt", "rb") as file:
            assert file.read() == b"new-content"

    def test_dry_run_does_not_write(self, tmp_path, superuser):
        source = _make_storage(tmp_path, "src")
        target = _make_storage(tmp_path, "dst")
        _create_upload(source, "d/doc.txt", b"content", superuser)

        stats = migrate_uploads(source, target, dry_run=True)
        assert stats["copied"] == 1
        assert target.exists("d/doc.txt") is False

    def test_dry_run_reports_missing_source_and_conflict(self, tmp_path, superuser):
        """预演与实跑同源判定：源端缺失 / 大小冲突不能被算成「待搬迁」后成功退出。"""
        source = _make_storage(tmp_path, "src")
        target = _make_storage(tmp_path, "dst")
        _create_upload(source, "f/ok.txt", b"ok", superuser)
        _create_upload(source, "f/conflict.txt", b"new", superuser)
        target.save("f/conflict.txt", ContentFile(b"different-length"))
        # DB 有记录、物理对象已不在（历史数据 / 人工清理）
        UploadFile.objects.create(
            filepath="f/gone.txt",
            filename="gone.txt",
            filesize=3,
            md5sum=hashlib.md5(b"abc").hexdigest(),  # noqa: S324
            creator=superuser,
        )

        stats = migrate_uploads(source, target, dry_run=True)
        assert stats["scanned"] == 3
        assert stats["copied"] == 1, "只有真正会搬迁的对象计入 copied"
        assert stats["conflict"] == 1
        assert stats["missing_source"] == 1
        assert target.exists("f/ok.txt") is False
        results = {detail["name"]: detail["result"] for detail in stats["details"]}
        assert results == {"f/conflict.txt": "conflict", "f/gone.txt": "missing_source"}

    def test_renamed_target_object_counts_as_failed(self, tmp_path, superuser):
        """目标端把同名对象改名落盘时按失败处理，不留「已搬迁」假成功与错名副本。"""

        class _RenamingStorage(FileSystemStorage):
            def save(self, name, content, max_length=None):
                return super().save(f"{name}.renamed", content, max_length)

        source = _make_storage(tmp_path, "src")
        target = _RenamingStorage(location=str(tmp_path / "dst"), base_url="/dst/")
        _create_upload(source, "r/doc.txt", b"payload", superuser)

        stats = migrate_uploads(source, target)
        assert stats["copied"] == 0
        assert stats["failed"] == 1
        assert target.exists("r/doc.txt") is False
        assert target.exists("r/doc.txt.renamed") is False, "错名副本应被清理"

    def test_limit_and_dedup(self, tmp_path, superuser):
        source = _make_storage(tmp_path, "src")
        target = _make_storage(tmp_path, "dst")
        upload = _create_upload(source, "e/one.txt", b"one", superuser)
        # 同一物理文件被两条记录引用：只搬一次
        UploadFile.objects.create(
            filepath=upload.filepath.name,
            filename="one.txt",
            filesize=3,
            md5sum=hashlib.md5(b"one").hexdigest(),  # noqa: S324
            creator=superuser,
        )
        _create_upload(source, "e/two.txt", b"two", superuser)

        assert migrate_uploads(source, target, limit=1)["scanned"] == 1


def test_iter_upload_names_handles_empty_limits(tmp_path, superuser):
    """limit 0 语义是空跑（不是「第一个」）；batch_size 0 不能把 iterator 参数弄崩。"""
    source = _make_storage(tmp_path, "src")
    _create_upload(source, "g/a.txt", b"a", superuser)

    assert list(iter_upload_names(limit=0)) == []
    assert [name for _pk, name in iter_upload_names(batch_size=0)] == ["g/a.txt"]


class TestDetailsCap:
    """失败 / 校验明细带上限：大表全冲突时不把逐条结果堆进内存。"""

    def test_details_capped_while_counts_stay_complete(self, tmp_path, superuser, monkeypatch):
        from file.utils import storage_migrate as util

        monkeypatch.setattr(util, "MAX_DETAILS", 2)
        source = _make_storage(tmp_path, "src")
        target = _make_storage(tmp_path, "dst")
        for index in range(5):
            name = f"cap/{index}.txt"
            _create_upload(source, name, b"new", superuser)
            target.save(name, ContentFile(b"other-length-content"))

        stats = util.migrate_uploads(source, target)

        assert stats["conflict"] == 5, "统计口径不受明细上限影响"
        assert len(stats["details"]) == 2
        assert stats["details_truncated"] == 3
        assert "truncated=3" in util.summary_line(stats, "push")

    def test_no_truncation_marker_without_overflow(self, tmp_path, superuser):
        source = _make_storage(tmp_path, "src")
        target = _make_storage(tmp_path, "dst")
        _create_upload(source, "cap/only.txt", b"new", superuser)
        target.save("cap/only.txt", ContentFile(b"other-length-content"))

        stats = migrate_uploads(source, target)

        assert len(stats["details"]) == 1
        assert stats["details_truncated"] == 0
        assert "truncated=" not in summary_line(stats, "push")


class TestRemoteStorageResolution:
    """mirror（搬迁窗口）下「远端」必须是副本：拿 mirror 本身当目标会静默全量跳过。"""

    def _configure(self, monkeypatch, delegate) -> None:
        monkeypatch.setattr("file.utils.storage_migrate.storage_config", lambda: {"backend": "mirror"})
        monkeypatch.setattr("common.storage.build_delegate", lambda config: delegate)

    def test_mirror_backend_backfills_replica(self, tmp_path, monkeypatch, superuser):
        primary = _make_storage(tmp_path, "local")
        replica = _DelegatingStorage(_make_storage(tmp_path, "remote"))
        mirror = MirrorStorage(primary, replica)
        self._configure(monkeypatch, mirror)
        _create_upload(primary, "m/a.txt", b"abc", superuser)

        # 缺陷现场：mirror 的存在性 / 大小全委托本地主存储 → 目标永远「已存在且大小一致」
        assert migrate_uploads(primary, mirror)["skipped"] == 1
        assert migrate_uploads(primary, mirror, verify=True)["verify_ok"] == 1
        assert not replica.inner.exists("m/a.txt"), "存量对象其实一个都没进对象存储"

        # 修复后：远端解包成副本，搬迁真的写入对象存储且校验有意义
        remote = get_remote_storage()
        assert remote is replica
        assert migrate_uploads(primary, remote)["copied"] == 1
        assert replica.inner.exists("m/a.txt")
        assert migrate_uploads(primary, remote, verify=True)["verify_ok"] == 1


class TestVerify:
    def test_verify_reports_missing_and_mismatch(self, tmp_path, superuser):
        source = _make_storage(tmp_path, "src")
        target = _make_storage(tmp_path, "dst")
        _create_upload(source, "v/ok.txt", b"same", superuser)
        _create_upload(source, "v/missing.txt", b"abc", superuser)
        _create_upload(source, "v/short.txt", b"0123456789", superuser)
        target.save("v/ok.txt", ContentFile(b"same"))
        target.save("v/short.txt", ContentFile(b"01"))

        stats = migrate_uploads(source, target, verify=True)
        assert stats["verify_ok"] == 1
        assert stats["verify_failed"] == 2
        results = {detail["name"]: detail["result"] for detail in stats["details"]}
        assert results["v/missing.txt"] == "missing"
        assert results["v/short.txt"] == "size_mismatch"

        # md5 比对：源内容不一致的目标文件（大小相同）也能被抓出
        target.save("v/md5.txt", ContentFile(b"1234"))
        _create_upload(source, "v/md5.txt", b"5678", superuser)
        stats = migrate_uploads(source, target, verify=True, check_md5=True)
        results = {detail["name"]: detail["result"] for detail in stats["details"]}
        assert results["v/md5.txt"] == "md5_mismatch"

    def test_object_md5(self, tmp_path):
        storage = _make_storage(tmp_path, "src")
        storage.save("m/a.txt", ContentFile(b"abcdef"))
        assert object_md5(storage, "m/a.txt") == hashlib.md5(b"abcdef").hexdigest()  # noqa: S324
        assert object_md5(storage, "m/none.txt") is None

    @pytest.mark.parametrize("broken_side", ["source", "target"])
    def test_md5_unreadable_is_failure(self, tmp_path, superuser, monkeypatch, broken_side):
        """md5 任一端读失败不得判 ok（fail-closed）：计入 verify_failed 并写明原因。"""
        from file.utils import storage_migrate as util

        source = _make_storage(tmp_path, "src")
        target = _make_storage(tmp_path, "dst")
        _create_upload(source, "u/a.txt", b"same", superuser)
        target.save("u/a.txt", ContentFile(b"same"))
        broken = source if broken_side == "source" else target

        def fake_md5(storage, name):
            return None if storage is broken else hashlib.md5(b"same").hexdigest()  # noqa: S324

        monkeypatch.setattr(util, "object_md5", fake_md5)
        stats = util.migrate_uploads(source, target, verify=True, check_md5=True)

        assert stats["verify_ok"] == 0, "读不出内容不能算通过"
        assert stats["verify_failed"] == 1
        assert stats["details"] == [{"name": "u/a.txt", "result": "md5_unreadable"}]


def test_summary_line_contains_counts():
    stats = {
        "scanned": 3,
        "copied": 2,
        "skipped": 1,
        "conflict": 0,
        "missing_source": 0,
        "failed": 0,
        "verify_ok": 0,
        "verify_failed": 0,
        "details": [],
    }
    line = summary_line(stats, "push", dry_run=True)
    assert "direction=push" in line and "copied=2" in line and "dry-run" in line
