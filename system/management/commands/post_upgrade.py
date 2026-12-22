#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""升级后数据补全（幂等）：种子 / 语言包 / 缓存 / 权限点与字段白名单。

动作（按序，均可重复执行）：
1. ``load_init_json``     —— 内置种子与新增权限点入库；
2. ``compilemessages``    —— 编译语言包（缺 gettext 时降级为警告）；
3. ``expire_caches config_*`` —— 失效配置缓存；
4. 权限点缺口扫描与字段白名单补齐（只报告缺口，不删除已有裁剪）。

用法：
    python manage.py post_upgrade
    python manage.py post_upgrade --skip-seed --skip-compile
"""

from typing import Any

from django.core import management
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Post-upgrade tasks: seed sync + compilemessages + cache invalidation + permission scan"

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
        if options["skip_seed"]:
            self.stdout.write("[1/4] 跳过种子导入（--skip-seed）")
        else:
            self.stdout.write("[1/4] 导入内置种子（load_init_json，幂等）…")
            management.call_command("load_init_json")

        if options["skip_compile"]:
            self.stdout.write("[2/4] 跳过语言包编译（--skip-compile）")
        else:
            self.stdout.write("[2/4] 编译语言包（compilemessages）…")
            try:
                management.call_command("compilemessages", verbosity=0)
            except Exception as exc:  # noqa: BLE001 升级补全：词条编译失败仅告警
                self.stdout.write(self.style.WARNING(f"      编译失败（界面文案可能回退英文）：{exc}"))

        self.stdout.write("[3/4] 失效配置缓存…")
        try:
            # 配置缓存键形态是 ``config_{px}_{CONFIG_KEY}``（px 为 system / user），
            # 按 ``config_*`` 通配一次覆盖两类命名空间；该命令的 args 是必填项
            management.call_command("expire_caches", "config_*")
        except Exception as exc:  # noqa: BLE001 升级补全：缓存失效失败仅告警
            self.stdout.write(self.style.WARNING(f"      缓存失效失败：{exc}"))

        if options["skip_permissions"]:
            self.stdout.write("[4/4] 跳过权限点扫描（--skip-permissions）")
        else:
            self._scan_permissions(skip_field_permissions=options["skip_field_permissions"])

        self.stdout.write(self.style.SUCCESS("post_upgrade 完成"))

    def _scan_permissions(self, skip_field_permissions: bool = False) -> None:
        self.stdout.write("[4/4] 权限点与字段白名单…")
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
        """补齐字段白名单并清缓存（只加不减，不覆盖管理员已配置的裁剪）。"""
        if skip:
            self.stdout.write("[4/4] 跳过字段白名单补齐（--skip-field-permissions）")
            return
        completed = self._complete_field_whitelists()
        if completed:
            self.stdout.write(self.style.SUCCESS(f"      字段白名单补齐：{completed} 个（角色, 权限点）"))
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

    def _complete_field_whitelists(self) -> int:
        """按权限点绑定模型补齐白名单（**只加不减**，含新增字段）。"""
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
