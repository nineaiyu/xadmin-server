#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""升级后数据补全（幂等）：一条命令替代「手动四件套」。

背景：升级后漏执行以下动作会造成静默故障——URL 前缀未平移（四域路由 404/403）、
种子/权限点未入库（非超管 403）、语言包未编译（中文界面回退英文）、配置缓存
陈旧（开关不生效）。

动作（按序，均可重复执行）：
1. ``upgrade_ledger --apply`` —— 迁移账本认领，**仅作兼容保留**：迁移链重建后它不再是任何存量库的
   升级路径（对真实库为 no-op，不执行 DDL），保留调用只为兼容可能调用它的三方代码；存量库的
   升级路径以 ``upgrade_check`` 的判定为准；
2. ``migrate_api_prefixes --apply`` —— 存量库里的旧 API 前缀路径平移（四域路由
   独立前缀化；全新库为 0 命中 no-op）；
3. ``load_init_json``     —— 内置种子与新增权限点入库（含页面重组/拆分后的角色页面授权回填，
   以及已下线权限点的残留清理——旧库结构对齐路径不执行本仓库数据迁移）；
4. AI 会话存量消息归集 —— 旧库结构对齐路径不执行迁移里的数据操作，升级收尾按
   ``(creator, feature)`` 把无会话归属的消息归入「历史对话」（幂等）；
5. ``compilemessages``    —— 编译语言包（缺 gettext 时降级为警告）；
6. ``expire_caches config_*`` —— 失效配置缓存；
7. 权限点缺口扫描（只报告，不修改数据；修复命令 sync_menu_permissions）。

用法：
    python manage.py post_upgrade
    python manage.py post_upgrade --skip-seed --skip-compile
"""

from typing import Any

from django.core import management
from django.core.management.base import BaseCommand

from common.core.package.availability import is_package_enabled


class Command(BaseCommand):
    help = "Post-upgrade tasks: API prefix migration + seed sync + compilemessages + cache invalidation"

    #: 页面重组/拆分：被迁移权限点 → (旧页面, 新页面)。升级时按「旧页面 + 被迁移权限点」
    #: 延续自定义角色授权，避免新页面在导航中消失（幂等，只增不删）。
    #: 运行时插件/扩展管理从「代码生成」页拆出：权限码改名但 pk 未变，存量权限授权自动延续；
    #: 旧页面不再能代表插件管理入口，故按旧页面 + 任一被迁移权限点回填新页面。
    REGROUPED_PAGE_GRANTS = (
        (
            "SettingMessage",
            "SettingChannel",
            (
                "retrieve:EmailServerSetting",
                "partialUpdate:EmailServerSetting",
                "create:EmailServerSetting",
                "retrieve:ImNotifySetting",
                "partialUpdate:ImNotifySetting",
                "create:ImNotifySetting",
                "retrieve:WebhookNotifySetting",
                "partialUpdate:WebhookNotifySetting",
                "create:WebhookNotifySetting",
            ),
        ),
        (
            "SettingSecurity",
            "SettingAccountSecurity",
            (
                "retrieve:SecurityRegisterAuth",
                "partialUpdate:SecurityRegisterAuth",
                "retrieve:SecurityResetPasswordAuth",
                "partialUpdate:SecurityResetPasswordAuth",
                "retrieve:SecurityBindEmailAuth",
                "partialUpdate:SecurityBindEmailAuth",
                "retrieve:SecurityBindPhoneAuth",
                "partialUpdate:SecurityBindPhoneAuth",
                "retrieve:SecurityVerifyCode",
                "partialUpdate:SecurityVerifyCode",
                "retrieve:SecurityPasswordRule",
                "partialUpdate:SecurityPasswordRule",
            ),
        ),
        (
            "SettingSecurity",
            "SettingCaptcha",
            (
                "retrieve:SecurityCaptchaCode",
                "partialUpdate:SecurityCaptchaCode",
            ),
        ),
        (
            "SystemCodeGen",
            "SystemPlugin",
            (
                "list:SystemPlugin",
                "retrieve:SystemPlugin",
                "health:SystemPlugin",
                "enable:SystemPlugin",
                "disable:SystemPlugin",
                "reload:SystemPlugin",
                "install:SystemPlugin",
                "upgrade:SystemPlugin",
                "rollback:SystemPlugin",
                "remove:SystemPlugin",
                "routes:SystemPlugin",
                "list:ExtensionAdmin",
                "install:ExtensionAdmin",
                "remove:ExtensionAdmin",
            ),
        ),
    )

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--skip-seed", action="store_true", help="跳过 load_init_json（仅编译语言包与缓存）")
        parser.add_argument("--skip-compile", action="store_true", help="跳过 compilemessages（无 gettext 环境）")
        parser.add_argument("--skip-permissions", action="store_true", help="跳过权限点缺口扫描")
        parser.add_argument(
            "--skip-field-permissions",
            action="store_true",
            help="跳过字段白名单补齐（默认自动补齐：只补「无行/空行/脱节」，不改管理员已配置的裁剪）",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write("[1/7] 迁移账本认领（兼容保留：对存量库为 no-op，不执行 DDL）…")
        try:
            management.call_command("upgrade_ledger", apply=True)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 未知链路只告警，migrate 会给出硬失败
            self.stdout.write(self.style.WARNING(f"      账本认领失败（若库来自更早版本请先 upgrade_check）：{exc}"))

        self.stdout.write("[2/7] API 前缀平移（存量库 /api/system/<四域> → 独立前缀，幂等）…")
        try:
            management.call_command("migrate_api_prefixes", "--apply")
        except Exception as exc:  # noqa: BLE001 升级补全：前缀平移失败仅告警不阻断
            self.stdout.write(self.style.WARNING(f"      前缀平移失败：{exc}"))

        if options["skip_seed"]:
            self.stdout.write("[3/7] 跳过种子导入（--skip-seed）")
        else:
            self.stdout.write("[3/7] 导入内置种子（load_init_json，幂等）…")
            management.call_command("load_init_json")
            granted = self._backfill_regrouped_page_grants()
            if granted:
                self.stdout.write(self.style.SUCCESS(f"      页面重组授权回填：{granted} 个角色"))

        self._remove_dead_permissions()

        # 存量库可能缺默认风险规则行：补齐后设置页才能看到并调整（幂等，不覆盖已改行）
        try:
            management.call_command("captcha_ensure_rules", verbosity=0)
        except Exception as exc:  # noqa: BLE001 规则补齐失败不阻断升级，风险层仍走代码默认值
            self.stdout.write(self.style.WARNING(f"      验证码风险规则补齐失败（跳过）：{exc}"))

        self.stdout.write("[4/7] AI 会话存量消息归集（结构对齐路径的数据迁移补偿）…")
        self._backfill_legacy_conversations()

        if options["skip_compile"]:
            self.stdout.write("[5/7] 跳过语言包编译（--skip-compile）")
        else:
            self.stdout.write("[5/7] 编译语言包（compilemessages）…")
            try:
                management.call_command("compilemessages", verbosity=0)
            except Exception as exc:  # noqa: BLE001 升级补全：词条编译失败仅告警
                self.stdout.write(self.style.WARNING(f"      编译失败（界面文案可能回退英文）：{exc}"))

        self.stdout.write("[6/7] 失效配置缓存…")
        try:
            # 配置缓存键形态是 ``config_{px}_{CONFIG_KEY}``（px 为 system / user），
            # 按 ``config_*`` 通配一次覆盖两类命名空间；该命令的 args 是必填项
            management.call_command("expire_caches", "config_*")
        except Exception as exc:  # noqa: BLE001 升级补全：缓存失效失败仅告警
            self.stdout.write(self.style.WARNING(f"      缓存失效失败：{exc}"))

        if options["skip_permissions"]:
            self.stdout.write("[7/7] 跳过权限点扫描（--skip-permissions）")
        else:
            self._scan_permissions(skip_field_permissions=options["skip_field_permissions"])

        self.stdout.write(self.style.SUCCESS("post_upgrade 完成"))

    def _remove_dead_permissions(self) -> None:
        """清理已下线权限点残留（旧库结构对齐路径不执行本仓库数据迁移）。"""
        try:
            from system.services.dead_permissions import remove_dead_permissions

            removed = remove_dead_permissions()
        except Exception as exc:  # noqa: BLE001 升级补全：权限点清理失败仅告警
            self.stdout.write(self.style.WARNING(f"      下线权限点清理失败（跳过）：{exc}"))
            return
        if removed:
            self.stdout.write(self.style.SUCCESS(f"      已清理下线权限点：{removed} 条"))

    def _backfill_legacy_conversations(self) -> None:
        """把无会话归属的存量 AI 消息归入「历史对话」。

        多会话上线前的消息没有 ``conversation``：常规 ``migrate`` 由迁移里的数据操作
        归组，旧库结构对齐路径不执行该操作，故升级收尾兜底；归组本身幂等，失败不阻断。
        """
        if not is_package_enabled("ai"):
            self.stdout.write("      跳过 AI 历史消息归组（AI 包已摘除）")
            return
        try:
            from ai.contracts import backfill_legacy_conversations

            grouped = backfill_legacy_conversations()
        except Exception as exc:  # noqa: BLE001 归组失败不阻断升级收尾
            self.stdout.write(self.style.WARNING(f"      AI 历史消息归组失败（跳过）：{exc}"))
            return
        if grouped:
            self.stdout.write(self.style.SUCCESS(f"      归组存量消息：{grouped} 条"))

    def _scan_permissions(self, skip_field_permissions: bool = False) -> None:
        self.stdout.write("[7/7] 权限点与字段白名单…")
        try:
            from identity.models import UserInfo

            if not UserInfo.objects.exists():
                self.stdout.write("      数据库尚未初始化，跳过（先执行 python ops/init_data.py）")
                return
            from system.services import permission_sync as sync

            gaps = sync.scan_permission_gaps()
            if gaps:
                self.stdout.write(
                    self.style.WARNING(
                        f"      检测到 {len(gaps)} 条权限点缺口（非超管将 403）：python manage.py sync_menu_permissions"
                    )
                )
            else:
                self.stdout.write(self.style.SUCCESS("      权限点完整覆盖"))
            self._fix_field_permissions(sync, skip=skip_field_permissions)
        except Exception as exc:  # noqa: BLE001 升级补全：字段权限扫描失败仅告警
            self.stdout.write(self.style.WARNING(f"      扫描失败（跳过）：{exc}"))

    def _fix_field_permissions(self, sync: Any, skip: bool = False) -> None:
        """补齐字段白名单并清缓存。

        字段权限是 fail-closed 的零字段口径：某「角色 × 权限点」的白名单为空或与
        绑定模型脱节时，列表/详情输出空对象、``search-columns`` 返回空数组，表现为
        「有菜单、没有列」。4.x 没有这道门，升级后的存量角色极易命中（种子只静态列举
        部分模型），因此在收尾阶段**自动补齐**：先补菜单→模型绑定，再按接口自身模型
        逐行补白名单（只加不减，见 ``_complete_field_whitelists``）。
        """
        if skip:
            self.stdout.write("[7/7] 跳过字段白名单补齐（--skip-field-permissions）")
            return
        bound = self._bind_legacy_menu_models()
        if bound:
            self.stdout.write(
                self.style.SUCCESS(f"      权限菜单补模型绑定：{bound} 个（升级库的老菜单缺 model 绑定）")
            )
        completed = self._complete_field_whitelists()
        if completed:
            self.stdout.write(self.style.SUCCESS(f"      字段白名单补齐：{completed} 个（角色, 权限点）"))
        if bound or completed:
            self._clear_metadata_cache()
        gaps = sync.audit_field_permissions()
        if gaps:
            self.stdout.write(
                self.style.WARNING(
                    f"      仍有 {len(gaps)} 个（角色, 权限点）字段白名单缺口："
                    "python manage.py sync_menu_permissions --fix-field-permissions --update-seed"
                )
            )
        else:
            self.stdout.write(self.style.SUCCESS("      字段白名单完整覆盖"))

    def _backfill_regrouped_page_grants(self) -> int:
        """页面重组/拆分后延续存量角色授权：持有被迁移权限点的角色补授新页面。"""
        from identity.models import UserRole
        from system.models import Menu

        granted = 0
        for old_name, new_name, permission_names in self.REGROUPED_PAGE_GRANTS:
            old_page = Menu.objects.filter(name=old_name, menu_type=Menu.MenuChoices.MENU).first()
            new_page = Menu.objects.filter(name=new_name, menu_type=Menu.MenuChoices.MENU).first()
            if old_page is None or new_page is None:
                continue
            roles = UserRole.objects.filter(menu=old_page).filter(menu__name__in=permission_names).distinct()
            for role in roles:
                if role.menu.filter(pk=new_page.pk).exists():
                    continue
                role.menu.add(new_page)
                granted += 1
        return granted

    def _bind_legacy_menu_models(self) -> int:
        """把「接口自己的模型」补进权限菜单的 model 绑定（并集，不删已有绑定）。

        4.x 的权限菜单没有「模型」概念；5.x 的字段白名单、角色页字段权限都以
        ``menu.model`` 为准（``permission_sync.model_field_nodes`` 读它）。升级库上这些
        菜单要么没有绑定，要么只绑了**关联模型**（`identity.userinfo` 等）而缺**接口自己的
        模型**——于是白名单补出来的是错模型的字段，页面自己的列仍然是空（fail-closed 零字段）。

        这里按「菜单 API 路径 → 视图 → 序列化器 → 模型」把接口自己的模型**并入**绑定。
        """
        from django.urls import Resolver404, resolve

        from system.models import Menu, ModelLabelField

        bound = 0
        for menu in Menu.objects.filter(menu_type=Menu.MenuChoices.PERMISSION).exclude(path=""):
            path = (menu.path or "").strip()
            if not path.startswith("api/") or "(" in path or "?" in path:
                continue
            url = "/" + path.rstrip("$").replace("$", "")
            try:
                matched = resolve(url)
            except Resolver404:
                continue
            view_class = getattr(matched.func, "cls", None) or getattr(matched.func, "view_class", None)
            serializer_class = getattr(view_class, "serializer_class", None)
            model = getattr(getattr(serializer_class, "Meta", None), "model", None)
            if model is None:
                continue
            roots = list(
                ModelLabelField.objects.filter(
                    parent__isnull=True,
                    name=model._meta.label_lower,
                    field_type=ModelLabelField.FieldChoices.ROLE,
                )
            )
            if not roots:
                continue
            existing = set(menu.model.values_list("pk", flat=True))
            missing = [root for root in roots if root.pk not in existing]
            if missing:
                menu.model.add(*missing)
                bound += 1
        return bound

    def _complete_field_whitelists(self) -> int:
        """按权限点绑定模型补齐白名单（**只加不减**，含新增字段）。

        与 ``sync_field_permissions`` 共用 ``complete_field_permissions``：按
        「权限点绑定模型下全部 ROLE 字段节点」补缺，不删除管理员已收敛的字段。
        """
        from system.services.permission_sync import complete_field_permissions

        return len(complete_field_permissions())

    def _clear_metadata_cache(self) -> None:
        """失效列/字段元数据缓存（不做整库 FLUSH：会话/权限/分布式锁与元数据共用 Redis）。"""
        try:
            from common.core.modelset.metadata import invalidate_metadata_payload_cache

            invalidate_metadata_payload_cache()
            self.stdout.write("      已失效元数据缓存（列/字段）")
        except Exception as exc:  # noqa: BLE001 升级补全：清缓存失败仅告警
            self.stdout.write(self.style.WARNING(f"      清缓存失败（可能短暂显示旧列）：{exc}"))
