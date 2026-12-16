#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : models
# author : ly_13
# date : 12/20/2023
import os
import time
import uuid
from typing import TYPE_CHECKING, Any

from django.core.exceptions import ImproperlyConfigured, ObjectDoesNotExist
from django.db import models, transaction
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from common.settings_contract import kernel_required_setting
from common.utils import get_logger

logger = get_logger(__name__)


class DbUuidModel(models.Model):
    id = models.UUIDField(default=uuid.uuid4, primary_key=True, verbose_name=_("ID"))

    class Meta:
        abstract = True


class DbCharModel(models.Model):
    id = models.CharField(primary_key=True, max_length=128, verbose_name=_("ID"))

    class Meta:
        abstract = True


class AutoCleanFileMixin:
    """
    当对象包含文件字段，更新或者删除的时候，自动删除底层文件
    """

    if TYPE_CHECKING:  # 宿主 Model 提供的接口（mixin 模式）
        _meta: Any
        pk: Any

    def save(self, *args: Any, **kwargs: Any) -> Any:
        update_fields = kwargs.get("update_fields")
        if kwargs.get("force_insert", None):
            filelist: list[tuple[Any, ...]] = []
        elif update_fields and not (set(update_fields) & self._file_field_names):
            # 本次保存不涉及文件字段时，文件内容不可能变化，
            # 跳过 diff 前置 SELECT。UserInfo 每次登录更新 last_login、
            # MessageContent 每条消息保存都因此少一次查询。
            filelist = []
        else:
            filelist = self.__get_filelist(self._meta.model.objects.filter(pk=self.pk).first())
        result = super().save(*args, **kwargs)  # type: ignore[misc]  # 宿主 Model 提供基类实现（mixin 模式）
        if filelist:
            # 物理删除挂到提交后：事务回滚时记录仍在，文件不能被提前删掉
            transaction.on_commit(lambda: self.__delete_file(filelist, True))
        return result

    @property
    def _file_field_names(self) -> Any:
        if not hasattr(self, "_cached_file_field_names"):
            self._cached_file_field_names = {
                field.name for field in self._meta.fields if isinstance(field, (models.ImageField, models.FileField))
            }
        return self._cached_file_field_names

    @classmethod
    def has_file_cleanup(cls, model: Any = None) -> Any:
        """模型是否存在需要逐行 delete() 才能清理的文件/附件。

        - 自身含文件字段（ImageField/FileField）；或
        - 与 file.UploadFile 存在关联（delete() 时级联清理附件记录）。
        """
        model = model or cls
        if any(isinstance(field, (models.ImageField, models.FileField)) for field in model._meta.fields):
            return True
        return any(
            field.is_relation
            and field.related_model is not None
            and field.related_model._meta.label == "file.UploadFile"
            for field in model._meta.get_fields()
            if field.is_relation
        )

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        filelist = self.__get_filelist()
        related_filelist = self.__get_related_filelist()
        # 磁盘删除守护必须在记录删除**之前**求值：反向外键会随 DELETE 被 SET_NULL
        # 或级联删除，删除后再判定引用必然查不到（守护形同失效）
        keep_flags = {name: self.file_still_referenced(field, name) for field, name, _file in filelist}
        result = super().delete(*args, **kwargs)  # type: ignore[misc]  # 宿主 Model 提供基类实现（mixin 模式）
        # 提交后再删物理文件：删除记录的事务回滚时文件必须还在
        if filelist:
            transaction.on_commit(lambda: self.__delete_file(filelist, keep_flags=keep_flags))
        if related_filelist:
            transaction.on_commit(lambda: self.__delete_related_files(related_filelist))
        return result

    def file_still_referenced(self, file_field_name: str, file_name: str) -> bool:
        """磁盘文件删除守护钩子：True = 文件仍被别处引用，只删记录、保留磁盘文件。

        默认 False：普通模型的文件字段没有「多条记录共享同一物理文件」语义。
        `file.UploadFile` 覆写为「同路径/同 md5 的其他活动记录 或 业务反向外键引用」检测，
        避免去重与业务引用场景下连带删掉别人仍在用的文件。
        """
        return False

    def __delete_file(self, filelist: Any, is_save: bool = False, keep_flags: Any = None) -> None:
        keep_flags = keep_flags or {}
        try:
            for item in filelist:
                if is_save:
                    file = getattr(self, item[0], None)
                    if file and file.name == item[1]:
                        continue
                    # 替换文件时同样守护：旧文件可能被去重后的其他记录共用
                    if self.file_still_referenced(item[0], item[1]):
                        logger.warning(f"keep referenced file on disk. {self} file:{item[1]}")
                        continue
                elif keep_flags.get(item[1]):
                    logger.warning(f"keep referenced file on disk. {self} file:{item[1]}")
                    continue
                item[2].name = item[1]
                item[2].delete(save=False)
        except OSError as e:
            logger.warning(f"remove {self} old file {filelist} failed, {e}")

    def __get_filelist(self, obj: Any = None) -> Any:
        filelist = []
        if obj is None:
            obj = self
        for field in obj._meta.fields:
            if isinstance(field, (models.ImageField, models.FileField)) and hasattr(obj, field.name):
                file_obj = getattr(obj, field.name, None)
                if file_obj:
                    filelist.append((field.name, file_obj.name, file_obj))
        return filelist

    def __get_related_filelist(self, obj: Any = None) -> Any:
        filelist: list[Any] = []
        if obj is None:
            obj = self
        for field in obj._meta.get_fields():
            if field.is_relation and field.related_model._meta.label == "file.UploadFile":
                try:
                    file_data = getattr(obj, field.name, None)
                except ObjectDoesNotExist:
                    # 关联的附件行已被（级联）删除，而实例内存中的外键仍指向旧行：
                    # 批量逐行删除共享同一附件的对象时必然发生，无可清理，跳过
                    continue
                if file_data is None:
                    # FK 为空的实例不能把 None 放进待删列表，否则 None.delete() 崩溃
                    continue
                if isinstance(field, models.ManyToManyField):
                    file_data = file_data.all()
                if isinstance(file_data, (list, QuerySet)):
                    filelist.extend(file_data)
                else:
                    filelist.append(file_data)
        return filelist

    def __delete_related_files(self, filelist: Any) -> None:
        for file in filelist:
            file.delete()


class DbBaseModel(models.Model):
    created_time = models.DateTimeField(auto_now_add=True, verbose_name=_("Created time"), null=True, blank=True)
    updated_time = models.DateTimeField(auto_now=True, verbose_name=_("Updated time"), null=True, blank=True)
    description = models.CharField(max_length=256, verbose_name=_("Description"), null=True, blank=True)

    class Meta:
        abstract = True


class DbAuditModel(DbBaseModel):
    creator = models.ForeignKey(
        to=kernel_required_setting("AUTH_USER_MODEL"),
        related_query_name="creator_query",
        null=True,
        blank=True,
        verbose_name=_("Creator"),
        on_delete=models.SET_NULL,
        related_name="+",
    )
    modifier = models.ForeignKey(
        to=kernel_required_setting("AUTH_USER_MODEL"),
        related_query_name="modifier_query",
        null=True,
        blank=True,
        verbose_name=_("Modifier"),
        on_delete=models.SET_NULL,
        related_name="+",
    )
    dept_belong = models.ForeignKey(
        to="identity.DeptInfo",
        related_query_name="dept_belong_query",
        null=True,
        blank=True,
        verbose_name=_("Data ownership department"),
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        abstract = True


class SoftDeleteQuerySet(models.QuerySet):
    """
    批量软删除：只做标记，不触发级联与文件清理（逐行清理请走回收站 purge）。
    返回值对齐 Django 约定的 (total, per_model_dict) 元组，
    调用方（如 batch-destroy 的解包）才不会因返回 int 而崩溃。
    """

    def delete(self) -> Any:
        """批量软删除"""
        rows = self.update(deleted_at=timezone.now())
        return rows, {self.model._meta.label: rows}


#: 软删除默认查询集模板：(模型类, 库别名) → 已带 ``deleted_at IS NULL`` 的查询集。
#: ``get_queryset`` 是关联管理器 / 预取 / 序列化逐行取值的高频入口（列表请求实测 60+ 次），
#: 每次重建 ``filter(deleted_at__isnull=True)`` 都要重新编译一遍查询树；模板只在首次构建，
#: 之后一律返回 ``.all()`` 克隆（Django ``_chain`` 会复制 query 与 where 子节点，互不影响），
#: 生成的 SQL 与逐次重建完全一致。模板不含行数据，因此没有失效问题。
#: 条目上限兜底：动态建模型的测试/二开会不断产生新模型类，超限整表清理即可。
_SOFT_DELETE_QUERYSET_TEMPLATES: dict[tuple[Any, Any], "SoftDeleteQuerySet"] = {}
_SOFT_DELETE_QUERYSET_TEMPLATE_LIMIT = 256


class SoftDeleteManager(models.Manager):
    def get_queryset(self) -> Any:
        """默认查询集：排除软删除行（复用查询集模板，见 ``_SOFT_DELETE_QUERYSET_TEMPLATES``）。"""
        key = (self.model, self._db)
        template = _SOFT_DELETE_QUERYSET_TEMPLATES.get(key)
        if template is None:
            if len(_SOFT_DELETE_QUERYSET_TEMPLATES) >= _SOFT_DELETE_QUERYSET_TEMPLATE_LIMIT:
                _SOFT_DELETE_QUERYSET_TEMPLATES.clear()
            template = SoftDeleteQuerySet(self.model, using=self._db).filter(deleted_at__isnull=True)
            _SOFT_DELETE_QUERYSET_TEMPLATES[key] = template
        return template.all()


class SoftDeleteModel(models.Model):
    """软删除基类。delete() 只标记 deleted_at，回收站可恢复；
    hard_delete() 沿 MRO 走原有 delete() 链（含文件清理与级联），供物理清除使用。

    使用时必须放在 MRO 首位（如 class Foo(SoftDeleteModel, AutoCleanFileMixin, DbAuditModel)），
    使 delete() 优先于 AutoCleanFileMixin.delete 解析，软删除不清理物理文件。
    """

    deleted_at = models.DateTimeField(verbose_name=_("Deleted at"), null=True, blank=True, db_index=True)

    objects = SoftDeleteManager()
    all_objects = models.Manager()

    class Meta:
        abstract = True

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        mro_names = [base.__name__ for base in cls.__mro__]
        if "AutoCleanFileMixin" in mro_names and mro_names.index("AutoCleanFileMixin") < mro_names.index(
            "SoftDeleteModel"
        ):
            raise ImproperlyConfigured(
                f"{cls.__name__}: SoftDeleteModel must precede AutoCleanFileMixin in MRO, "
                "otherwise delete() physically removes files before soft-deleting the row"
            )

    def delete(self, *args: Any, **kwargs: Any) -> int:
        """软删除：标记 deleted_at 并触发 post_save 信号（权限缓存失效依赖此链路）。"""
        if self.deleted_at is not None:
            return 0
        self.deleted_at = timezone.now()
        self.save(update_fields=["deleted_at"])
        return 1

    def hard_delete(self, *args: Any, **kwargs: Any) -> Any:
        """物理删除：跳过软删除标记，走原始 delete() 链（文件清理/级联照常生效）。"""
        return super().delete(*args, **kwargs)


def upload_directory_path(instance: Any, filename: Any) -> Any:
    prefix = filename.split(".")[-1]
    tmp_name = f"{filename}_{time.time()}"
    new_filename = f"{uuid.uuid5(uuid.NAMESPACE_DNS, tmp_name).__str__().replace('-', '')}.{prefix}"
    labels = instance._meta.label_lower.split(".")
    if creator := getattr(instance, "creator", None):
        creator_pk = creator.pk
    else:
        creator_pk = 0
    return os.path.join(labels[0], labels[1], str(creator_pk), str(instance.pk if instance.pk else 0), new_filename)
