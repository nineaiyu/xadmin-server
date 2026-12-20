#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : permission
# author : ly_13
# date : 6/6/2023
"""运行时接口权限：用户权限字典、权限点解析与默认权限类。

热点入口（``get_user_permission`` / ``get_menu_pk`` / ``user_has_permission`` /
``match_permission_white_url`` / ``get_user_permission_codes`` /
``select_shared_permission`` / ``IsAuthenticated``）留在本模块；PAT scope 校验与
字段 / 菜单授权解析已按职责拆到 ``permission_pat`` / ``permission_field``，此处经
``__all__`` 再导出——所有 ``from common.core.permission import <name>`` 的历史导入面
与对象身份保持不变。
"""

import re
import uuid
from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import NotAuthenticated, PermissionDenied
from rest_framework.permissions import BasePermission

from common.contracts import Menu, enforce_application_grant
from common.core import permission_meta
from common.core.data_scope.menu_scope import NO_MENU_SENTINEL
from common.core.modules import filter_menu_queryset
from common.core.permission_field import (
    get_user_field_queryset,
    get_user_field_queryset_for_menus,
    get_user_menu_queryset,
    get_user_readonly_fields_for_menus,
    role_dept_q,
    user_permission_bundle,
)
from common.core.permission_pat import (
    PAT_SCOPE_FALLBACK_CACHE_SECONDS,
    PatScopePermission,
    check_pat_scope,
    resolve_pat_scopes,
)
from common.core.request_memo import request_memo
from common.core.url_inventory import permission_path_matches
from common.local import get_current_request, set_current_request
from common.settings_contract import kernel_required_setting, kernel_setting
from common.utils import get_logger

logger = get_logger(__name__)

# 显式公开面：内核严格类型口径（no_implicit_reexport）下再导出必须经 __all__ 声明；
# 同时固化运行时入口与历史导入面（``filter_menu_queryset`` 等经本模块转引的名字）。
__all__ = (
    "PAT_SCOPE_FALLBACK_CACHE_SECONDS",
    "SHARED_PERMISSION_PRIORITY",
    "IsAuthenticated",
    "PatScopePermission",
    "check_pat_scope",
    "enforce_auth_policy",
    "filter_menu_queryset",
    "get_menu_pk",
    "get_user_field_queryset",
    "get_user_field_queryset_for_menus",
    "get_user_menu_queryset",
    "get_user_permission",
    "get_user_permission_codes",
    "get_user_permission_menus",
    "match_permission_white_url",
    "resolve_pat_scopes",
    "role_dept_q",
    "select_shared_permission",
    "user_can_update_menu",
    "user_has_permission",
)

#: 同一 (path, method) 登记多个权限码时的兜底主权限点优先级（兼容期）。
#: 新代码应在视图声明处用 ``@shared_permissions`` 登记（注册表为唯一事实源）；
#: 本表仅为「URLconf 尚未装载 / 离线扫描」时的 import 顺序兜底，允许注册表有而本表无；
#: 重叠项的主权限点顺序由守护测试锁定一致。
SHARED_PERMISSION_PRIORITY: dict[tuple[str, str], tuple[str, ...]] = {
    ("api/settings/basic$", "GET"): ("retrieve:SettingBasic", "retrieve:SettingWatermark"),
    ("api/settings/basic$", "PATCH"): ("partialUpdate:SettingBasic", "partialUpdate:SettingWatermark"),
    ("api/audit/logs/operation$", "GET"): (
        "list:SystemOperationLog",
        "changeHistory:SystemUser",
        "changeHistory:SystemDept",
    ),
    ("api/task/executions$", "GET"): ("list:SystemTaskExecution", "log:SystemTask"),
}


def get_user_permission_menus(user_obj: Any, method: Any) -> dict[str, list[tuple[Any, str, Any]]]:
    """用户在各权限 path 上持有的全部权限点：``path -> [(menu_pk, code, model), ...]``。

    运行时访问控制只需一个主权限点（见 ``get_user_permission``），但字段权限上下文
    需要该端点用户持有的全部权限码做并集，避免同 path 多码时只命中其中一个。
    ``model`` 保留权限点绑定的模型 id（无绑定为 ``None``），供父级回退判定使用。

    取自用户权限束（``permission_field.user_permission_bundle``：全部权限点 + 字段
    白名单一次取齐，按权限版本签名缓存、请求内 memo），HEAD 与 GET 同权。
    返回结构只读，调用方不得修改。
    """
    method = "GET" if str(method).upper() == "HEAD" else method
    menus: dict[str, list[tuple[Any, str, Any]]] = user_permission_bundle(user_obj)["menus"].get(str(method), {})
    return menus


def select_shared_permission(path: str, method: Any, entries: list[tuple[Any, str, Any]]) -> tuple[Any, str, Any]:
    """从同 path 多权限码中选一个确定的主权限点（声明注册表 → 硬编码表 → 码名 → pk）。"""
    method_key = str(method or "").upper()
    priority = permission_meta.shared_priority(path, method_key)
    if priority is None:
        priority = SHARED_PERMISSION_PRIORITY.get((path, method_key), ())

    def sort_key(entry: tuple[Any, str, Any]) -> tuple[int, str, str]:
        menu_pk, name, _model = entry
        rank = priority.index(name) if name in priority else len(priority)
        return rank, name, str(menu_pk)

    return sorted(entries, key=sort_key)[0]


def get_user_permission(user_obj: Any, method: Any) -> Any:
    """用户按请求方法持有的权限点映射：``path -> (menu_pk, 绑定模型)``。

    同一 path 登记多个权限码时只取主权限点（见 ``select_shared_permission``）；数据取自
    用户权限束（按权限版本签名缓存），本函数本身只做派生，不再单独缓存。
    """
    menus = get_user_permission_menus(user_obj, method)
    return {
        path: (entry[0], entry[2])
        for path, entries in menus.items()
        for entry in [select_shared_permission(path, method, entries)]
    }


def get_user_permission_codes(user: Any, method: str | None = None) -> set[str]:
    """用户持有的权限码集合（``动作:模型名``），供同一 path+method 多权限点的字段面隔离。

    运行时访问控制按 path 建字典（同 path 的多个码会互相覆盖），无法回答「用户
    持有的是哪一个码」；这里直接按角色/部门菜单授权取码，不经过 path 字典。
    """
    if not user or not getattr(user, "is_authenticated", False):
        return set()
    menu_queryset = get_user_menu_queryset(user)
    if menu_queryset is None:
        return set()
    filters: dict[str, Any] = {"menu_type": Menu.MenuChoices.PERMISSION}
    if method:
        filters["method"] = method.upper()
    return set(menu_queryset.filter(**filters).values_list("name", flat=True))


def get_menu_pk(permission_data: Any, url: Any, view: Any = None) -> Any:
    # 1.直接get api/system/permission$   /api/system/config/system
    p_data = permission_data.get(f"{url[1:]}$")
    if not p_data:
        # 回退分支：逐条覆盖匹配（口径见 permission_path_matches，与扫描/应用授权同源）。
        # 无 `$` 后缀按段边界前缀覆盖（api/user 仍覆盖 /api/user/1，但不粘连 /api/userfoo）；
        # 带 `$` 后缀（精确）语义不变；坏正则跳过该权限点。
        # 传入 view 时，正则主键型权限点只覆盖对象级详情动作：单段自定义 action
        # （/user/export-data）不能被详情正则当作 pk 段放行。
        action = getattr(view, "action", None) if view is not None else None
        for p_path, permission_item in permission_data.items():
            if permission_meta.pattern_covers_action(p_path, action, url) and permission_path_matches(p_path, url):
                return permission_item
    return p_data


def _shared_method_menu_pk(request: Any, view: Any, url: str) -> Any:
    """单 action 绑定多方法时的权限点回退：仅限声明的「读写同权」端点。

    DRF 路由会把同一个 action 的多个方法绑定到同一个 handler（如聊天室的
    ``members`` 同时服务 GET/POST），权限点生成器也只产出这一个权限码；运行时
    按 ``(method, path)`` 取权限，种子只登记了其中一个方法时另一个方法必然
    fail-closed（表现为「能看不能改」）。这里只回退到**同 handler** 的兄弟方法，
    并要求权限点 path 与当前请求地址尾部同段（``/members$``）——不做前缀放宽，
    避免把列表级权限放大成详情级写权限。

    回退必须以 app 声明（``declarations.py`` 的 ``shared_method_paths``）为前提：
    未声明的多方法 action（如 grants / thresholds / rules 的 GET+PUT）一律
    fail-closed——写方法必须持有自己的权限码，读权限码不得经回退提权为写权限。
    """
    action_map = getattr(view, "action_map", None) or {}
    method = (request.method or "").upper()
    handler = action_map.get(method.lower())
    if not handler:
        return None
    if not permission_meta.rw_shared_declared(url, method):
        return None
    tail = "/" + str(url).rstrip("/").rsplit("/", 1)[-1] + "$"
    for sibling_method, sibling_handler in action_map.items():
        if sibling_handler != handler or sibling_method.upper() == method:
            continue
        try:
            sibling_data = get_user_permission(request.user, sibling_method.upper())
        except Exception:  # noqa: BLE001 回退失败按无权限处理（主路径已 fail-closed）
            continue
        for path, value in sibling_data.items():
            if str(path).endswith(tail) and permission_path_matches(path, url):
                return value
    return None


def user_has_permission(user: Any, path: str, method: str = "GET") -> bool:
    """按权限点 path 判定用户是否具备该权限（与运行时访问控制同源）。

    用于「无独立路由、但需按权限点授权的功能开关」场景（如审批实例的
    ``scope=ongoing`` 管理视角）：权限点 path 与 menu.path 同格式（形如
    ``api/approval/approval-instances/ongoing$``），命中的是菜单-角色授权关系，
    与 ``get_user_permission`` 缓存同源（改授权后随缓存失效生效）。

    判定口径：带 ``$`` 后缀 = 精确权限点，只认精确持有——不能走覆盖匹配，
    否则详情类权限点（``.../(?P<pk>[^/.]+)$``）会把任意单段路径（如 ``all``）
    覆盖进来，功能开关被无权用户误命中；无 ``$`` 后缀按请求地址语义处理，
    回退到与运行时同口径的段边界前缀覆盖（供 URL 形态的预检复用）。
    """
    if not user or not getattr(user, "is_authenticated", False):
        return False
    # 超管豁免与 IsAuthenticated 的运行时口径一致（超管常无角色绑定，按角色查会漏判）
    if getattr(user, "is_superuser", False):
        return True
    normalized = path.lstrip("/")
    data = get_user_permission(user, (method or "GET").upper())
    if data.get(normalized):
        return True
    if normalized.endswith("$"):
        return False
    return bool(get_menu_pk(data, f"/{normalized}"))


def match_permission_white_url(method: str, path: str) -> bool:
    """「HTTP 方法 + 路径」是否命中访问白名单（``settings.PERMISSION_WHITE_URL``）。

    白名单端点不要求菜单权限点（登录/匿名即可访问，语义见 settings/custom.py 注释），
    是运行时访问控制（IsAuthenticated）与 AI 动作业务权限预检的公共口径——
    两边必须同源，否则「运行时能访问、AI 动作预检无权限」类缺口会出现
    （如 /api/system/dashboard/* 对普通用户的 dashboard.overview 动作）。
    """
    if not method or not path:
        return False
    method = "GET" if str(method).upper() == "HEAD" else method
    for w_url, methods in kernel_setting("PERMISSION_WHITE_URL").items():
        if re.match(w_url, path) and ("*" in methods or method.upper() in methods):
            return True
    return False


def user_can_update_menu(user: Any, url: Any) -> bool:
    """当前用户是否拥有该请求地址对应资源的更新权限（PUT / PATCH 任一命中）。

    供脱敏「原文通道」门禁使用：只有具备更新权限的用户才需要原文，否则编辑弹窗
    拿到的掩码值会被回写（见 BaseModelSerializer.to_internal_value 的守护）。

    **按请求地址匹配而非菜单主键**：同一 path 的 GET / PUT / PATCH 是三条独立菜单
    （主键互不相同），按主键比对时 GET 请求永远不可能命中更新权限菜单，原文通道
    会被无条件关死（前端不接线时不易察觉）。
    """
    if not user or not user.pk or not url:
        return False
    for method in ("PUT", "PATCH"):
        try:
            permission_data = get_user_permission(user, method)
        except Exception as e:  # noqa: BLE001 权限查询失败按无更新权限处理
            logger.warning(f"check update permission failed. user:{user} error:{e}")
            continue
        # 与 _resolve_menu_pk 同一套地址匹配口径（精确 path$ 优先，退化到段边界前缀）
        if permission_data and get_menu_pk(permission_data, url):
            return True
    return False


def enforce_auth_policy(request: Any, view: Any = None) -> None:
    """授权策略扩展点（``core.auth.policy``）：显式拒绝或策略评估失败即拒绝（fail-closed）。

    无贡献时直接返回（零额外开销，现有请求语义不变）；贡献超时 / 熔断 / 并发满 /
    异常由扩展点收集进 ``report.failures``（``degraded``），与显式 False / ``deny``
    同样拒绝；``hub.call`` 自身抛出异常也拒绝，不再静默放行。策略对超管与白名单
    请求同样生效；runtime 插件路由复用本函数，避免绕过授权策略。
    """
    from common.core.plugin.hub import get_extension_hub
    from common.core.plugin.standard_points import AUTH_POLICY_POINT

    hub = get_extension_hub()
    if not hub.registry.list_contributions(AUTH_POLICY_POINT):
        return
    try:
        report = hub.call(
            AUTH_POLICY_POINT,
            request.user,
            request.method,
            request.path,
            context={"request": request, "view": view},
        )
    except Exception:  # noqa: BLE001 策略评估入口故障：拒绝（fail-closed），不静默放行
        logger.warning("授权策略扩展点调用失败，按拒绝处理", exc_info=True)
        raise PermissionDenied(_("Permission denied")) from None
    failures = getattr(report, "failures", ())
    if failures or getattr(report, "degraded", False):
        logger.warning(
            "授权策略扩展点评估失败（fail-closed）：failures=%s skipped=%s",
            [getattr(failure, "error_type", type(failure).__name__) for failure in failures],
            getattr(report, "skipped", 0),
        )
        raise PermissionDenied(_("Permission denied"))
    for result in getattr(report, "results", ()):
        if result is False or (isinstance(result, str) and result.strip().lower() == "deny"):
            raise PermissionDenied(_("Permission denied"))


def _declared_codes_for_action(view: Any) -> tuple[str, ...] | None:
    """视图当前 action 的声明式权限码；未声明该 action 返回 None（继续走 URL 匹配轨道）。"""
    action = getattr(view, "action", None)
    if not action:
        return None
    permission_map = getattr(type(view), "permission_map", None)
    if not permission_map or action not in permission_map:
        return None
    declared = permission_map[action]
    if isinstance(declared, str):
        return (declared,) if declared else ()
    return tuple(str(code) for code in declared)


def _match_declared_menu_pk(menus: Any, codes: tuple[str, ...]) -> Any:
    """按声明顺序在用户权限点中匹配：同码多权限点按主键字符串排序取第一个。"""
    for code in codes:
        hits = [entry for entries in menus.values() for entry in entries if entry[1] == code]
        if hits:
            # get_user_permission_menus 已按请求方法归一过滤（HEAD→GET），命中条目方法一致
            return sorted(hits, key=lambda entry: str(entry[0]))[0][0]
    return None


def _declared_code_exists(code: str) -> bool:
    """数据库是否存在使用该权限码的启用权限点（缺失即种子/配置缺口，fail-closed）。"""
    try:
        return bool(Menu.objects.filter(name=code, menu_type=Menu.MenuChoices.PERMISSION, is_active=True).exists())
    except Exception:  # noqa: BLE001 菜单反查失败按缺失处理，fail-closed 不放行
        logger.warning("declared permission code lookup failed. code:%s", code, exc_info=True)
        return False


class IsAuthenticated(BasePermission):
    """
    Allows access only to authenticated users.
    """

    def has_permission(self, request: Any, view: Any) -> bool:
        if not (request.user and request.user.is_authenticated):
            raise NotAuthenticated(_("Unauthorized authentication"))

        request.request_uuid = getattr(get_current_request(), "request_uuid", uuid.uuid4())
        set_current_request(request)

        # PAT scope 统一校验：认证成功即校验，**不区分 JWT/PAT、也不区分默认链
        # 与显式 permission_classes 清单**——DRF 中 action 级 permission_classes
        # 会整体替换默认链，校验放在这里才不会被漏（scope 限制的是凭证本身，
        # 因此超管用 PAT 调接口同样受限）。
        if not check_pat_scope(request):
            raise PermissionDenied(_("PAT scope does not allow this path"))

        self._check_auth_policy(request, view)

        # 应用四级授权：应用凭证存在授权规则时走白名单（模型×动作×字段×行），
        # 无规则 = 兼容模式直接跳过。三个出口统一收敛（超管 / 白名单 URL 不豁免）。
        if request.user.is_superuser or self._match_white_url(request):
            request.ignore_field_permission = True
            # 无菜单上下文写哨兵：数据权限只应用通用授权，不退化到全部菜单授权并集
            request.user.menu = NO_MENU_SENTINEL
            self._check_application_grant(request, view)
            return True

        permission_data = self._load_user_permission(request)
        menu_pk = self._resolve_menu_pk(request, permission_data, view)
        request.user.menu = menu_pk
        self._load_field_permission(request, menu_pk)
        self._check_application_grant(request, view)
        return True

    @staticmethod
    def _check_auth_policy(request: Any, view: Any) -> None:
        """授权策略扩展（兼容入口）：任一贡献显式拒绝或评估失败即拒绝。"""
        enforce_auth_policy(request, view)

    @staticmethod
    def _check_application_grant(request: Any, view: Any) -> None:
        """应用四级授权校验（模型 × 动作级；字段/行级在各自消费点收敛）。

        白名单/超管出口的 ``request.user.menu`` 是无菜单哨兵（数据权限只走通用授权）；
        应用授权所需的菜单上下文由 ``enforce_application_grant`` 按请求路径解析，
        不能把哨兵改写成真实菜单，否则数据权限会退化为全部菜单授权并集。
        """
        enforce_application_grant(request, view)

    @staticmethod
    def _match_white_url(request: Any) -> Any:
        """命中白名单 URL（按 HTTP 方法匹配）时放行。"""
        return match_permission_white_url(request.method, request.path_info)

    @staticmethod
    def _load_user_permission(request: Any) -> Any:
        """加载用户权限菜单数据；依赖故障时 fail-closed（不放行、也不 500）。"""
        try:
            # 缓存基建修复后异常不再被吞掉（不再缓存空权限），此处 fail-closed
            # 兜底：依赖瞬时故障（如 DB 抖动）时不放行、也不 500，下一次请求自动重试
            return get_user_permission(request.user, request.method)
        except Exception as e:  # noqa: BLE001 权限查询异常 fail-closed（不放行、不 500，下次请求重试）
            logger.error(f"get user permission failed. user:{request.user} method:{request.method} error:{e}")
            raise PermissionDenied(_("Permission denied")) from None

    @staticmethod
    def _resolve_declared_menu_pk(request: Any, view: Any, codes: tuple[str, ...]) -> Any:
        """声明式权限码解析（声明是权威口径：未命中直接拒绝，绝不回退 URL 匹配）。"""
        method = "GET" if str(request.method).upper() == "HEAD" else request.method
        key = ("declared_permission_map", getattr(request.user, "pk", None), str(method).upper(), codes)
        menu_pk = request_memo(
            key, lambda: _match_declared_menu_pk(get_user_permission_menus(request.user, method), codes)
        )
        if menu_pk is not None:
            return menu_pk
        action = getattr(view, "action", None)
        joined = ",".join(codes)
        if any(_declared_code_exists(code) for code in codes):
            logger.info("declared permission denied. user:%s action:%s codes:%s", request.user, action, joined)
        else:
            logger.warning(
                "declared permission code missing in database. user:%s action:%s codes:%s",
                request.user,
                action,
                joined,
            )
        raise PermissionDenied(_("Permission denied"))

    @staticmethod
    def _resolve_menu_pk(request: Any, permission_data: Any, view: Any = None) -> Any:
        """解析当前请求命中的权限菜单主键（``permission_data[path] = (pk, model)``）。

        子 action 的权限口径为声明式元数据（common/core/permission_meta.py），
        核心类只消费注册表、不再硬编码后缀清单：
        1. ``shared_list``（search-columns / suggestions / available-forms /
           user-options 等）：剥掉 URL 尾部后缀，按父级 list 权限同口径解析；
        2. ``parent_fallback``（export|import 系）：优先按自身权限点解析，
           未单独绑定模型时回退到父级 list / create 菜单。
        3. ``shared_method``（单 action 绑定多方法，如 GET+POST 的群成员/大屏指令/
           IM 绑定）：同一 handler 只产出一个权限码，按声明回退到兄弟方法的权限点。
        二开新增同类子 action 时，在 ViewSet 声明处改用对应装饰器即可，无需改本类。
        """
        url = request.path_info
        declared_codes = _declared_codes_for_action(view)
        if declared_codes is not None:
            return IsAuthenticated._resolve_declared_menu_pk(request, view, declared_codes)
        shared = permission_meta.shared_list_pattern()
        if shared:
            url = shared.sub("", url, count=1)
        p_data = menu_data = get_menu_pk(permission_data, url, view)
        if not p_data:
            p_data = menu_data = _shared_method_menu_pk(request, view, url)
        if not p_data:
            raise PermissionDenied(_("Permission denied"))
        fallback = permission_meta.parent_fallback_pattern()
        if fallback:
            match_group = fallback.search(url)
            if match_group and p_data[1] is None:
                url = url[: match_group.start()]
                menu_data = get_menu_pk(permission_data, url)
        if not menu_data:
            menu_data = p_data
        return menu_data[0]

    @staticmethod
    def _resolve_field_menu_pks(request: Any, menu_pk: Any) -> list[Any]:
        """当前端点用户持有的全部权限点（字段权限按并集装载；单码端点即自身）。"""
        if menu_pk is None:
            return []
        try:
            menu_map = get_user_permission_menus(request.user, request.method)
        except Exception:  # noqa: BLE001 权限查询失败由主链 fail-closed，这里回退主权限点
            return [menu_pk]
        for entries in menu_map.values():
            menu_pks = [item[0] for item in entries]
            if menu_pk in menu_pks:
                return menu_pks
        return [menu_pk]

    @classmethod
    def _load_field_permission(cls, request: Any, menu_pk: Any) -> None:
        """装载字段级权限到 ``request.fields`` 与 ``request.readonly_fields``（未启用字段权限时跳过）。"""
        if not kernel_required_setting("PERMISSION_FIELD_ENABLED"):
            return
        try:
            menu_pks = cls._resolve_field_menu_pks(request, menu_pk)
            request.fields = get_user_field_queryset_for_menus(request.user, menu_pks)
            request.readonly_fields = get_user_readonly_fields_for_menus(request.user, menu_pks)
        except Exception as e:  # noqa: BLE001 字段权限查询异常 fail-closed
            logger.error(f"get user field permission failed. user:{request.user} menu:{menu_pk} error:{e}")
            raise PermissionDenied(_("Permission denied")) from None
