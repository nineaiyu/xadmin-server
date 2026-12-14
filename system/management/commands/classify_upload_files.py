#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""存量上传文件分类回填。

上传自动分类（`file/utils/upload_category.py`）只对新上传生效——历史上传
记录的 category 仍为空，因此「存储面板分类分布」对存量数据不准确。本命令按
同一套推断规则批量整理（含回收站记录，恢复后分类仍在）。

推断只写字典中存在的分类（字典是分类唯一事实来源）：无法归类且字典未配置
「其他」时保持原值，绝不写字典外取值。

用法：
    python manage.py classify_upload_files --dry-run   # 只统计，不改库
    python manage.py classify_upload_files             # 回填未分类（含空串）记录
    python manage.py classify_upload_files --all       # 全部重新推断（覆盖人工分类，谨慎）
"""

from typing import Any

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from common.utils import get_logger
from file.models import UploadFile
from file.utils.upload_category import available_upload_categories, resolve_upload_category

logger = get_logger(__name__)


class Command(BaseCommand):
    help = "Backfill upload file category by MIME/extension (dict-bounded values only)"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dry-run", action="store_true", help="Only report, do not write")
        parser.add_argument("--all", action="store_true", help="Re-classify records that already have a category")
        parser.add_argument("--batch-size", type=int, default=1000, help="Bulk update batch size")

    def handle(self, *args: Any, **options: Any) -> None:
        dry_run = options["dry_run"]
        batch_size = options["batch_size"]
        # 含回收站：软删除记录恢复后分类仍然有效；默认只动未分类（含历史空串）
        queryset = UploadFile.all_objects.all()
        if not options["all"]:
            queryset = queryset.filter(Q(category__isnull=True) | Q(category=""))

        changed = 0
        skipped = 0
        batch: list[Any] = []
        # 字典取值整批读一次：逐行 resolve 会每次重读字典缓存（约 4 次 Redis 往返/行）
        available = available_upload_categories()
        for upload in queryset.iterator(chunk_size=batch_size):
            category = resolve_upload_category(upload.filename, upload.mime_type, available)
            if category and category != upload.category:
                upload.category = category
                # bulk_update 不触发 auto_now，手动补 updated_time（列表排序/审计口径一致）
                upload.updated_time = timezone.now()
                batch.append(upload)
                changed += 1
                if len(batch) >= batch_size:
                    # 按批落库：全表累积到内存再一次性 bulk_update 会在大表上放大
                    # 内存占用与单条大事务（锁与回滚段）
                    self._flush(batch, dry_run, batch_size)
                    batch = []
            else:
                skipped += 1

        self._flush(batch, dry_run, batch_size)
        verb = "would classify" if dry_run else "classified"
        summary = f"{verb}: {changed}, unchanged: {skipped}"
        self.stdout.write(self.style.SUCCESS(summary))
        logger.info("classify upload files. %s", summary)

    @staticmethod
    def _flush(rows: list[Any], dry_run: bool, batch_size: int) -> None:
        if not rows or dry_run:
            return
        UploadFile.all_objects.bulk_update(rows, ["category", "updated_time"], batch_size=batch_size)
