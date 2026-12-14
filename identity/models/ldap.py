#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LDAP 目录绑定：本地账号与目录条目的关联锚点。"""

from django.db import models
from django.utils.translation import gettext_lazy as _

from common.core.models import DbAuditModel


class LdapUserBinding(DbAuditModel):
    """用户与 LDAP 条目的绑定：dn 是目录侧唯一身份（改名不丢绑定）。

    只存绑定不存目录凭证；存在绑定即视为「密码由目录管理」，本地改密/重置入口
    会被序列化器拒绝。
    """

    user = models.OneToOneField(
        "identity.UserInfo",
        on_delete=models.CASCADE,
        related_name="ldap_binding",
        verbose_name=_("User"),
    )
    dn = models.CharField(_("Distinguished name"), max_length=512, unique=True, db_index=True)
    synced_at = models.DateTimeField(_("Last synced at"), null=True, blank=True)
    #: 停用动作是否由目录同步发起：只有同步发起的停用才允许后续同步自动恢复，
    #: 管理员在本地的停用不会被下一轮同步撤销。
    disabled_by_sync = models.BooleanField(_("Disabled by sync"), default=False)
    #: 软删动作是否由目录同步发起：只有同步发起的删除才允许后续同步自动恢复，
    #: 管理员在回收站手工删除的账号不会被下一轮同步复活。
    deleted_by_sync = models.BooleanField(_("Deleted by sync"), default=False)

    class Meta:
        verbose_name = _("LDAP binding")
        verbose_name_plural = _("LDAP bindings")
        ordering = ["-created_time"]

    def __str__(self) -> str:
        return f"{self.user}(dn={self.dn})"
