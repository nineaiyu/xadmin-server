#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""账号安全风险巡检与处置。

检测函数与登录拦截**同源**（`settings.services` 的密码套件），避免「巡检说没问题、
登录被拦」；风险项按「用户 × 风险类型」幂等维护：

- 新发现 → 创建 PENDING；
- 仍存在且 PENDING → 刷新等级 / 明细；
- 仍存在但 RESOLVED（已处置过）→ **重新置 PENDING**（风险复现需要再处理）；
- 仍存在且 IGNORED → 保持（人工豁免不打扰）；
- 已消失且 PENDING → 自动置 RESOLVED（remark 注明自动解除）。

处置动作：通知本人 / 强制改密（登录后引导改密）/ 强制下线 / 停用账号 / 豁免 / 关闭，
全部记录处置人与时间（留痕口径与审计一致）。
"""

from typing import Any

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from common.core.package.availability import is_package_enabled
from common.utils import get_logger
from settings.contracts import is_password_expired

logger = get_logger(__name__)

# 处置动作清单（前端按钮与元数据同源）
HANDLE_ACTIONS = ("notify", "force_change_password", "force_logout", "disable", "ignore", "resolve")


def _password_risks(user: Any, now: Any, stale_days: int) -> list[dict[str, Any]]:
    """密码类风险：已过期（HIGH）+ 超过阈值未修改（MEDIUM，stale_days > 0 时启用）。"""
    from identity.models import AccountRisk

    items: list[dict[str, Any]] = []
    if is_password_expired(user):
        items.append(
            {
                "user": user,
                "risk_type": AccountRisk.RiskType.PASSWORD_EXPIRED,
                "level": AccountRisk.Level.HIGH,
                "detail": {
                    "description": str(_("The password has expired but is still in use")),
                    "suggestion": str(_("Notify the user or force a password change")),
                    "date_password_updated": user.date_password_updated.isoformat()
                    if user.date_password_updated
                    else "",
                },
            }
        )
    if stale_days > 0:
        anchor = user.date_password_updated or user.date_joined
        if anchor and (now - anchor).days >= stale_days:
            items.append(
                {
                    "user": user,
                    "risk_type": AccountRisk.RiskType.PASSWORD_STALE,
                    "level": AccountRisk.Level.MEDIUM,
                    "detail": {
                        "description": str(_("The password has not been changed for {} days")).format(stale_days),
                        "suggestion": str(_("Notify the user to change the password")),
                        "days": (now - anchor).days,
                    },
                }
            )
    return items


def _login_risks(user: Any, now: Any, idle_days: int) -> list[dict[str, Any]]:
    """登录活跃风险：从未登录（MEDIUM）+ 长期未登录（LOW）；仅启用账号参与（idle_days > 0 时）。"""
    from identity.models import AccountRisk

    if idle_days <= 0 or not user.is_active:
        return []
    if user.last_login is None:
        if (now - user.date_joined).days >= idle_days:
            return [
                {
                    "user": user,
                    "risk_type": AccountRisk.RiskType.NEVER_LOGGED_IN,
                    "level": AccountRisk.Level.MEDIUM,
                    "detail": {
                        "description": str(_("The account has never logged in since creation")),
                        "suggestion": str(_("Confirm whether the account is still needed, or disable it")),
                        "days": (now - user.date_joined).days,
                    },
                }
            ]
        return []
    if (now - user.last_login).days >= idle_days:
        return [
            {
                "user": user,
                "risk_type": AccountRisk.RiskType.LOGIN_STALE,
                "level": AccountRisk.Level.LOW,
                "detail": {
                    "description": str(_("No login for {} days")).format(idle_days),
                    "suggestion": str(_("Confirm whether the account is still needed, or disable it")),
                    "days": (now - user.last_login).days,
                },
            }
        ]
    return []


def _privilege_risks(user: Any) -> list[dict[str, Any]]:
    """特权风险：启用中的管理员未绑定 MFA（HIGH）。"""
    from identity.models import AccountRisk

    if user.is_superuser and user.is_active and not user.mfa_enabled:
        return [
            {
                "user": user,
                "risk_type": AccountRisk.RiskType.SUPERUSER_NO_MFA,
                "level": AccountRisk.Level.HIGH,
                "detail": {
                    "description": str(_("The administrator has not bound MFA")),
                    "suggestion": str(_("Guide the administrator to bind OTP or Passkey")),
                },
            }
        ]
    return []


def _superuser_count_risk(max_superusers: int, user_model: Any) -> list[dict[str, Any]]:
    """全局风险：启用管理员数量超阈值（MEDIUM，max_superusers > 0 时启用）。"""
    from identity.models import AccountRisk

    if max_superusers <= 0:
        return []
    count = user_model.objects.filter(is_superuser=True, is_active=True).count()
    if count <= max_superusers:
        return []
    return [
        {
            "user": None,
            "risk_type": AccountRisk.RiskType.SUPERUSER_COUNT,
            "level": AccountRisk.Level.MEDIUM,
            "detail": {
                "description": str(_("The number of active administrators exceeds the threshold ({})")).format(
                    max_superusers
                ),
                "suggestion": str(_("Review the administrator list and remove redundant accounts")),
                "count": count,
                "threshold": max_superusers,
            },
        }
    ]


def _collect_risks(now: Any, progress: Any = None) -> Any:
    """产出当前全部风险项：[{"user", "risk_type", "level", "detail"}]。"""
    from identity.models import UserInfo

    idle_days = int(getattr(settings, "SECURITY_ACCOUNT_IDLE_DAYS", 90) or 0)
    stale_days = int(getattr(settings, "SECURITY_PASSWORD_STALE_DAYS", 180) or 0)
    max_superusers = int(getattr(settings, "SECURITY_SUPERUSER_MAX_COUNT", 5) or 0)

    items = []
    queryset = UserInfo.objects.all().only(
        "pk",
        "username",
        "nickname",
        "last_login",
        "date_joined",
        "is_active",
        "is_superuser",
        "mfa_level",
        "otp_secret_key",
        "date_password_updated",
    )
    total = queryset.count()
    for index, user in enumerate(queryset.iterator(chunk_size=500), start=1):
        items.extend(_password_risks(user, now, stale_days))
        items.extend(_login_risks(user, now, idle_days))
        items.extend(_privilege_risks(user))
        # 每 500 人上报一次扫描进度（10% → 50%），避免逐用户写进度表
        if progress and total and index % 500 == 0:
            progress(10 + int(index / total * 40), "Scanning users")
    items.extend(_superuser_count_risk(max_superusers, UserInfo))
    return items


def _existing_risk_rows(current: Any) -> Any:
    """按「用户 × 风险类型」取回既有风险行（本次无风险项时不查库）。"""
    from identity.models import AccountRisk

    if not current:
        return {}
    user_pks = {pk for pk, _ in current if pk is not None}
    risk_types = {risk_type for _, risk_type in current}
    rows = AccountRisk.objects.filter(Q(user_id__in=user_pks) | Q(user_id__isnull=True), risk_type__in=risk_types)
    return {(row.user_id, row.risk_type): row for row in rows}


def _user_display(user: Any) -> str:
    """用户显示名：审批包可用时复用其契约门面，被摘除时回落内核显示名 API。"""
    if is_package_enabled("approval"):
        from approval.contracts import user_display

        return user_display(user)
    from common.utils.display import user_label

    return user_label(user)


def _classify_risk_rows(current: Any, existing: Any, now: Any) -> tuple[list[Any], list[Any], list[Any]]:
    """本次巡检结果 vs 既有行，按状态分流：新建 / 刷新 / 复活（判定顺序与阈值不变）。

    - 库里没有 → 新建 PENDING；
    - IGNORED → 保持（人工豁免不打扰）；
    - RESOLVED → 复活（风险复现需再处理），清空处置人与留痕；
    - 其余（PENDING）→ 刷新等级与明细。
    """
    from identity.models import AccountRisk

    to_create, refreshed, revived = [], [], []
    for (user_id, risk_type), item in current.items():
        row = existing.get((user_id, risk_type))
        user = item["user"]
        if row is None:
            to_create.append(
                AccountRisk(
                    user=user,
                    risk_type=risk_type,
                    level=item["level"],
                    detail=item["detail"],
                    user_display=_user_display(user) if user else str(_("Global")),
                )
            )
            continue
        if row.status == AccountRisk.Status.IGNORED:
            # 人工豁免：保持不打扰
            continue
        row.level = item["level"]
        row.detail = item["detail"]
        row.user_display = _user_display(user) if user else str(_("Global"))
        row.updated_time = now
        if row.status == AccountRisk.Status.RESOLVED:
            # 风险复现：重新置为待处理
            row.status = AccountRisk.Status.PENDING
            row.remark = ""
            row.handled_by = None
            row.handled_at = None
            revived.append(row)
        else:
            refreshed.append(row)
    return to_create, refreshed, revived


def _stale_pending_pks(current: Any) -> list[Any]:
    """风险已消失但仍待处理的既有行 pk（自动解除候选）。"""
    from identity.models import AccountRisk

    pending = AccountRisk.objects.filter(status=AccountRisk.Status.PENDING).values_list("pk", "user_id", "risk_type")
    return [pk for pk, user_id, risk_type in pending if (user_id, risk_type) not in current]


def scan_account_risks(operator: Any = None, progress: Any = None) -> dict[str, Any]:
    """执行一次巡检（幂等），返回 {"created", "updated", "resolved", "total"}。

    ``progress`` 可选回调 ``(percent, stage)``：供异步任务把扫描阶段写入
    任务执行记录；同步调用（测试/脚本）不传即保持原行为。

    写入侧批量落库：存量行一次取回、按状态分流后 bulk_create / bulk_update，
    自动解除一次 queryset update——避免用户量大时「逐风险项 SELECT + 逐行写」
    的 N 次往返把同步请求拖长（巡检语义与逐行处理完全一致）。
    """
    from identity.models import AccountRisk

    now = timezone.now()
    if progress:
        progress(10, "Scanning users")
    items = _collect_risks(now, progress=progress)
    if progress:
        progress(55, "Merging risk items")
    current = {}
    for item in items:
        user = item["user"]
        current[(user.pk if user else None, item["risk_type"])] = item
    existing = _existing_risk_rows(current)
    to_create, refreshed, revived = _classify_risk_rows(current, existing, now)
    if progress:
        progress(65, "Saving risk items")
    if to_create:
        # 并发巡检可能已插入同一 (user, risk_type)：忽略冲突而不是整批 500
        AccountRisk.objects.bulk_create(to_create, batch_size=500, ignore_conflicts=True)
    if refreshed:
        AccountRisk.objects.bulk_update(refreshed, ["level", "detail", "user_display", "updated_time"], batch_size=500)
    for row in revived:
        # 条件更新：仅当行仍为 RESOLVED 才复活，不能覆盖并发发生的人工处置留痕
        AccountRisk.objects.filter(pk=row.pk, status=AccountRisk.Status.RESOLVED).update(
            level=row.level,
            detail=row.detail,
            user_display=row.user_display,
            status=AccountRisk.Status.PENDING,
            remark="",
            handled_by=None,
            handled_at=None,
            updated_time=row.updated_time,
        )
    created, updated = len(to_create), len(refreshed) + len(revived)
    if progress:
        progress(80, "Resolving stale risks")

    resolved = 0
    stale_pks = _stale_pending_pks(current)
    for start in range(0, len(stale_pks), 500):
        resolved += AccountRisk.objects.filter(pk__in=stale_pks[start : start + 500]).update(
            status=AccountRisk.Status.RESOLVED,
            remark=str(_("Automatically resolved (risk no longer detected)"))[:255],
            handled_at=now,
            updated_time=now,
        )
    result = {"created": created, "updated": updated, "resolved": resolved, "total": len(items)}
    if progress:
        progress(95, "Resolving stale risks")
    logger.info("account risk scan: %s (operator=%s)", result, getattr(operator, "username", None))
    return result


def _notify_user(user: Any, title: Any, message: Any, level: Any = "info") -> None:
    from notifications.message import SiteMessageUtil

    try:
        if level == "error":
            SiteMessageUtil.notify_error(users=user, title=title, message=message)
        elif level == "success":
            SiteMessageUtil.notify_success(users=user, title=title, message=message)
        else:
            SiteMessageUtil.notify_info(users=user, title=title, message=message)
    except Exception:  # noqa: BLE001 通知失败不影响处置留痕
        logger.warning("notify account risk handler failed. user:%s", getattr(user, "pk", None), exc_info=True)


def handle_account_risk(risk: Any, action: Any, operator: Any = None, remark: Any = "") -> tuple[Any, ...]:
    """处置一项风险，返回 (是否成功, 说明文案)。"""
    from identity.models import AccountRisk
    from identity.utils.session import force_logout_user

    if action not in HANDLE_ACTIONS:
        return False, str(_("Unsupported action"))
    user = risk.user
    if action in ("notify", "force_change_password", "force_logout", "disable") and user is None:
        return False, str(_("The user of this risk item no longer exists"))
    if user is not None and user.is_superuser and action in ("force_logout", "disable"):
        # 与用户管理页 target-mutable 同口径：风险处置入口不能成为停用/踢超管的旁路。
        return False, str(_("Superuser accounts cannot be disabled or forcibly logged out by risk handling"))

    try:
        if action == "notify":
            _notify_user(
                user,
                str(_("Account security reminder")),
                str(_("Your account has a security risk: {}")).format(
                    (risk.detail or {}).get("description", risk.get_risk_type_display())
                ),
            )
        elif action == "force_change_password":
            user.must_change_password = True
            user.save(update_fields=["must_change_password"])
            _notify_user(
                user,
                str(_("Password change required")),
                str(_("Your account requires a password change, please change it as soon as possible")),
            )
        elif action == "force_logout":
            force_logout_user(user.pk, operator=operator)
        elif action == "disable":
            user.is_active = False
            user.save(update_fields=["is_active"])
            force_logout_user(user.pk, operator=operator)
        elif action == "ignore":
            risk.status = AccountRisk.Status.IGNORED
        elif action == "resolve":
            risk.status = AccountRisk.Status.RESOLVED
    except Exception as exc:  # noqa: BLE001 处置异常归一为可读失败，不抛 500
        logger.exception("handle account risk failed. risk:%s action:%s", risk.pk, action)
        return False, str(exc)[:200]

    if action in ("ignore", "resolve"):
        risk.handled_by = operator
        risk.handled_at = timezone.now()
        risk.remark = (remark or risk.remark or "")[:255]
        risk.save(update_fields=["status", "handled_by", "handled_at", "remark", "updated_time"])
    else:
        # 处置动作执行成功即留痕；风险项保持 PENDING（待风险消失后自动解除）
        risk.handled_by = operator
        risk.handled_at = timezone.now()
        if remark:
            risk.remark = remark[:255]
        risk.save(update_fields=["handled_by", "handled_at", "remark", "updated_time"])
    return True, ""
