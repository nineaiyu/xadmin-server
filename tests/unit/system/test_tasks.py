# -*- coding: utf-8 -*-
"""system 定时任务清理逻辑单元测试（task/utils/ctasks.py 与 system/tasks/__init__.py）。"""

import datetime
import uuid

import pytest
from django.utils import timezone
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from audit.models import OperationLog
from audit.services import auto_clean_operation_log
from file.models import UploadFile
from file.services import auto_clean_tmp_file
from system import tasks
from task.utils.ctasks import auto_clean_black_token


def _real_remove_expired(clean_day=None, batch_size=2000):
    """直接调用模型层实现，绕过 ctasks 的日志封装。"""
    return OperationLog.remove_expired(clean_day=clean_day, batch_size=batch_size)


pytestmark = pytest.mark.django_db

#: 用例专属 module 标签：pytest-xdist 共享测试库，其它用例（插件子进程等）的近期审计行
#: 可能并发落库；淘汰逻辑的计数断言只统计本用例创建的行，避免跨用例污染。
AUTO_CLEAN_TEST_MODULE = "test:auto-clean-operation-log"


def _ago(days):
    """返回距今 days 天前的时间点（允许复数形式，用于构造未来时间）。"""
    return timezone.now() + datetime.timedelta(days=days)


def _make_operation_log(created_days_ago):
    obj = OperationLog.objects.create(module=AUTO_CLEAN_TEST_MODULE, method="GET", path="/api/demo")
    OperationLog.objects.filter(pk=obj.pk).update(created_time=_ago(-created_days_ago))
    return obj


def _make_upload(superuser, *, is_tmp, created_days_ago=None):
    obj = UploadFile.objects.create(
        filename="f.png",
        filesize=10,
        mime_type="image/png",
        md5sum="m" * 32,
        creator=superuser,
        is_tmp=is_tmp,
    )
    if created_days_ago is not None:
        UploadFile.objects.filter(pk=obj.pk).update(created_time=_ago(-created_days_ago))
    return obj


def _make_token(superuser, expires_days):
    return OutstandingToken.objects.create(
        user=superuser,
        jti=uuid.uuid4().hex,
        token="fake-token",
        expires_at=_ago(expires_days),
    )


class TestAutoCleanOperationLog:
    def test_removes_only_expired(self):
        expired = _make_operation_log(created_days_ago=400)
        fresh = _make_operation_log(created_days_ago=0)

        auto_clean_operation_log()

        assert not OperationLog.objects.filter(pk=expired.pk).exists()
        assert OperationLog.objects.filter(pk=fresh.pk).exists()

    def test_respects_custom_clean_day(self):
        old = _make_operation_log(created_days_ago=200)
        recent = _make_operation_log(created_days_ago=100)

        auto_clean_operation_log(clean_day=150)

        assert not OperationLog.objects.filter(pk=old.pk).exists()
        assert OperationLog.objects.filter(pk=recent.pk).exists()

    def test_batched_delete_across_multiple_batches(self):
        """总行数 > 批大小时循环正确：分多批删除，全部清除"""
        for _ in range(5):
            _make_operation_log(created_days_ago=400)

        deleted = _real_remove_expired(clean_day=180, batch_size=2)

        assert deleted == 5
        assert OperationLog.objects.filter(module=AUTO_CLEAN_TEST_MODULE).count() == 0

    def test_batched_delete_keeps_recent_rows(self):
        for _ in range(3):
            _make_operation_log(created_days_ago=400)
        _make_operation_log(created_days_ago=0)

        deleted = _real_remove_expired(clean_day=180, batch_size=2)

        assert deleted == 3
        assert OperationLog.objects.filter(module=AUTO_CLEAN_TEST_MODULE).count() == 1

    def test_default_clean_day_reads_sys_config(self, monkeypatch):
        """未显式传 clean_day 时读取系统配置 OPERATION_LOG_RETENTION_DAYS"""
        from common.core.config import SysConfig

        old = _make_operation_log(created_days_ago=100)
        monkeypatch.setattr(type(SysConfig), "OPERATION_LOG_RETENTION_DAYS", property(lambda self: 30), raising=False)

        auto_clean_operation_log()

        assert not OperationLog.objects.filter(pk=old.pk).exists()

    def test_invalid_clean_day_noop(self):
        _make_operation_log(created_days_ago=400)
        assert OperationLog.remove_expired(clean_day=0) == 0
        assert OperationLog.remove_expired(clean_day=None) > 0


class TestAutoCleanBlackToken:
    def test_removes_only_expired(self, superuser):
        expired = _make_token(superuser, expires_days=-2)
        active = _make_token(superuser, expires_days=2)

        auto_clean_black_token()

        assert not OutstandingToken.objects.filter(pk=expired.pk).exists()
        assert OutstandingToken.objects.filter(pk=active.pk).exists()


class TestAutoCleanTmpFile:
    def test_removes_only_tmp_and_expired(self, superuser):
        expired_tmp = _make_upload(superuser, is_tmp=True, created_days_ago=10)
        fresh_tmp = _make_upload(superuser, is_tmp=True, created_days_ago=0)
        expired_regular = _make_upload(superuser, is_tmp=False, created_days_ago=10)

        auto_clean_tmp_file()

        assert not UploadFile.objects.filter(pk=expired_tmp.pk).exists()
        assert UploadFile.objects.filter(pk=fresh_tmp.pk).exists()
        assert UploadFile.objects.filter(pk=expired_regular.pk).exists()

    def test_iterates_rows_in_chunks(self, superuser, monkeypatch):
        """积压的临时文件行必须分批迭代，整表 list() 会把全部实例读进 worker 内存。"""
        from django.db.models import QuerySet

        calls = []
        original_iterator = QuerySet.iterator

        def spy(self, *args, **kwargs):
            calls.append(kwargs.get("chunk_size", args[0] if args else None))
            return original_iterator(self, *args, **kwargs)

        monkeypatch.setattr(QuerySet, "iterator", spy)
        _make_upload(superuser, is_tmp=True, created_days_ago=10)

        auto_clean_tmp_file()

        assert calls, "临时文件清理未使用分批迭代（整表加载会撑爆内存）"
        assert calls[0]


class TestPeriodicJobs:
    def test_auto_clean_operation_job(self):
        expired = _make_operation_log(created_days_ago=400)
        fresh = _make_operation_log(created_days_ago=0)

        tasks.auto_clean_operation_job()

        assert not OperationLog.objects.filter(pk=expired.pk).exists()
        assert OperationLog.objects.filter(pk=fresh.pk).exists()

    def test_auto_clean_black_token_job(self, superuser):
        expired = _make_token(superuser, expires_days=-10)
        active = _make_token(superuser, expires_days=10)

        tasks.auto_clean_black_token_job()

        assert not OutstandingToken.objects.filter(pk=expired.pk).exists()
        assert OutstandingToken.objects.filter(pk=active.pk).exists()

    def test_auto_clean_tmp_file_job(self, superuser):
        expired_tmp = _make_upload(superuser, is_tmp=True, created_days_ago=10)
        fresh_tmp = _make_upload(superuser, is_tmp=True, created_days_ago=0)

        tasks.auto_clean_tmp_file_job()

        assert not UploadFile.objects.filter(pk=expired_tmp.pk).exists()
        assert UploadFile.objects.filter(pk=fresh_tmp.pk).exists()
