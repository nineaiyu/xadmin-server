#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""环境自检（doctor）：一条命令给出「可启动 + 可扩展」所需的全部检查与修复命令。

检查项（只读，不修改任何数据）：
1. 配置与密钥：SECRET_KEY 来源（显式 / 自动生成）与自动密钥文件权限；2. 数据库连通；
3. 大表容量（操作 / 登录 / 文件访问日志与站内消息的行数与体积，对照分区评估阈值；实现在 utils/platform/capacity_doctor.py，非 PostgreSQL 自动跳过）；
4. Redis 缓存读写 + 持久化档位（appendonly，条目实现在 utils/platform/ops_doctor.py：该实例同时是 Celery broker，AOF 关闭时崩溃丢消息窗口为分钟级，只告警不判失败）；
5. 周期任务调度存活（同上模块：beat 停摆会让全部周期任务——含 Webhook 重试兜底扫描——静默停跑，最近一次调度超 1 小时或从未调度即告警）；
6. 语言包编译（locale/*/LC_MESSAGES/*.mo 缺失或过期 → 界面回退英文）；7. 权限点缺口（代码路由 ↔ 库内权限点，非超管 403 的根因）；
8. 内置种子（平台层 ``loadjson/`` + 各应用 ``seeds/``：清单/归属/引用，未注册应用告警）；
9. 包注册表（可发现包清单的注册表级校验：字段 / 冲突 / 依赖 / 契约 / 环；实现在 utils/platform/package_doctor.py，不访问数据库）；
10. 模块裁剪配置（config.yml 的 MODULE_PRESET / MODULE_ENABLE / MODULE_DISABLE 有效性，含停用模块的周期任务条目残留——重启后由启动期对账自动清理）；
11. 安全基线三态（CSRF_REQUIRE_ORIGIN / SECURITY_HTTPS_ENABLED / CSP_MODE：默认宽松档只告警）与运行时插件安全摘要（严格模式 / 签名策略 / worker 隔离；严格关闭且非测试环境时告警）；
12. 前端契约镜像（contract/schema ↔ docs/schema；单仓检出自动跳过）；13. 前后端版本一致性（server/const.py ↔ xadmin-client/package.json；单仓检出自动跳过）。
`--plugin <id>` 只跑第 14 项并退出：
14. 第三方插件清单（xadmin.json 可解析 / 字段与 host 兼容 / app 可导入 / 已进 settings.XADMIN_APPS / 迁移已应用 / 种子目录存在 / 前端扩展就位 / 契约声明一致；实现在 utils/platform/plugin_doctor.py）。
退出码：存在失败项返回 1（可用于 CI）；仅警告返回 0。

用法：
    python manage.py doctor
    python manage.py doctor --skip-permissions    # 跳过权限点扫描（大库提速）
    python manage.py doctor --plugin <id>         # 只跑指定插件的清单 / 注册 / 迁移 / 种子 / 前端检查
"""

import json
import stat
import time
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand

from common.core.package.availability import is_package_enabled
from system.utils.platform.capacity_doctor import report_table_capacity
from system.utils.platform.captcha_doctor import captcha_risk_findings
from system.utils.platform.ops_doctor import (
    report_beat_schedule,
    report_redis_persistence,
    report_stale_module_periodic_tasks,
)
from system.utils.platform.package_doctor import report_package_registry
from system.utils.platform.report_marks import FAIL, PASS, WARN
from system.utils.platform.security_doctor import report_security_posture

DETAIL_LIMIT = 8
# 官方示例 app：按需注册（XADMIN_APPS），未注册时其 seeds 被忽略是预期行为，
# 不在 doctor 里报「种子写了但没生效」的告警（二开 app 仍按未注册告警）；
# demo_seed 随 demo / DEBUG 条件装配，同理豁免。
OPTIONAL_UNREGISTERED_SEED_APPS = {"demo", "demo_seed"}
# 探针缓存键：仅本文件使用（缓存键审计门禁按「单文件前缀」判定）
CACHE_PROBE_KEY = "xadmin_doctor_probe"


class Command(BaseCommand):
    help = "Self-check the runtime environment (read-only) and print fix commands"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--skip-permissions", action="store_true", help="跳过权限点缺口扫描（大库提速）")
        parser.add_argument("--plugin", default=None, help="只检查指定插件（按插件 id / app label），检查完退出")

    def handle(self, *args: Any, **options: Any) -> None:
        self._passed = 0
        self._warnings = 0
        self._failures = 0
        if options.get("plugin"):
            from system.utils.platform.plugin_doctor import report_plugin

            self.stdout.write("")
            self.stdout.write(self.style.MIGRATE_HEADING(f"[xadmin doctor] 插件自检：{options['plugin']}"))
            self.stdout.write("-" * 64)
            report_plugin(self._report, options["plugin"])
            self._summary()
            return

        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("[xadmin doctor] 环境自检（只读，不会修改任何数据）"))
        self.stdout.write("-" * 64)

        self._check_secret_key()
        self._check_database()
        report_table_capacity(self._report)  # 大表容量：只读统计，非 PostgreSQL 自动跳过
        self._check_redis()
        report_redis_persistence(self._report)  # Redis 持久化档位：条目实现在 utils/platform/ops_doctor.py
        self._check_locale()
        if not options["skip_permissions"]:
            self._check_permissions()
        self._check_seeds()
        report_package_registry(self._report)  # 包注册表：清单/冲突/依赖/契约/环（只读，不访问数据库）
        self._check_modules()
        report_beat_schedule(self._report)  # 周期调度存活（beat 停摆可发现）：同上
        self._check_captcha_risk()
        report_security_posture(self._report)  # 安全基线三态：条目实现在 utils/platform/security_doctor.py
        try:
            from devtools.contracts import runtime_security_findings

            for item in runtime_security_findings():
                level = item["level"]
                mark = PASS if level == "pass" else FAIL if level == "fail" else WARN
                self._report(mark, item["name"], item["detail"], item.get("fix"))
        except Exception as exc:  # noqa: BLE001 自检：运行时插件安全摘要读取失败转告警
            self._report(WARN, "插件运行时安全", f"读取安全摘要失败（跳过）：{exc}")
        self._check_ai_declarations()
        self._check_frontend_contract()
        self._check_version_sync()

        self._summary()

    def _summary(self) -> None:
        self.stdout.write("-" * 64)
        summary = f"结果：通过 {self._passed} / 警告 {self._warnings} / 失败 {self._failures}"
        if self._failures:
            self.stdout.write(self.style.ERROR(summary))
            raise SystemExit(1)
        self.stdout.write(self.style.SUCCESS(summary))

    # ------------------------------------------------------------------ 输出

    def _report(self, mark: Any, name: Any, detail: Any, fix: Any = None) -> None:
        if mark == FAIL:
            self._failures += 1
        elif mark == WARN:
            self._warnings += 1
        else:
            self._passed += 1
        style = {PASS: self.style.SUCCESS, WARN: self.style.WARNING, FAIL: self.style.ERROR}[mark]
        self.stdout.write(style(f"[{mark}] {name}：{detail}"))
        if fix:
            self.stdout.write(f"       ↳ 修复：{fix}")

    # ------------------------------------------------------------------ 检查项

    def _check_secret_key(self) -> None:
        secret = settings.SECRET_KEY or ""
        auto_file = Path(settings.BASE_DIR) / "data" / ".secret_key"
        if not secret:
            self._report(
                FAIL,
                "配置与密钥",
                "SECRET_KEY 为空（JWT 签名与字段加密不可用）",
                "在 config.yml 或环境变量设置 SECRET_KEY",
            )
            return
        if auto_file.is_file() and auto_file.read_text(encoding="utf8").strip() == secret:
            mode = stat.S_IMODE(auto_file.stat().st_mode)
            detail = f"使用自动生成的开发密钥（{auto_file.relative_to(settings.BASE_DIR)}，权限 {oct(mode)}）"
            if mode != 0o600:
                self._report(WARN, "配置与密钥", f"{detail}；建议收紧权限", f"chmod 600 {auto_file}")
            else:
                self._report(
                    WARN, "配置与密钥", f"{detail}；仅限开发/体验", "生产：config.yml 或环境变量显式配置 SECRET_KEY"
                )
        else:
            self._report(PASS, "配置与密钥", "SECRET_KEY 已显式配置")

    def _check_database(self) -> None:
        from django.db import connection

        try:
            connection.ensure_connection()
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            self._report(PASS, "数据库", f"连接正常（{connection.vendor} / {connection.settings_dict.get('NAME')}）")
        except Exception as exc:  # noqa: BLE001 自检：连接失败转失败项
            self._report(FAIL, "数据库", f"连接失败：{exc}", "检查 config.yml 的 DB_* 与数据库服务状态")

    def _check_redis(self) -> None:
        from django.core.cache import cache

        try:
            token = str(time.time())
            cache.set(CACHE_PROBE_KEY, token, 10)
            value = cache.get(CACHE_PROBE_KEY)
            cache.delete(CACHE_PROBE_KEY)
            if value == token:
                self._report(PASS, "Redis", "缓存读写正常")
            else:
                self._report(
                    FAIL,
                    "Redis",
                    "缓存读回不一致（IGNORE_EXCEPTIONS 可能吞掉了连接错误）",
                    "检查 config.yml 的 REDIS_* 与 Redis 服务状态",
                )
        except Exception as exc:  # noqa: BLE001 自检：Redis 失败转失败项
            self._report(FAIL, "Redis", f"连接失败：{exc}", "检查 config.yml 的 REDIS_* 与 Redis 服务状态")

    def _check_locale(self) -> None:
        base = Path(settings.BASE_DIR)
        po_files = sorted(base.glob("locale/*/LC_MESSAGES/django.po"))
        if not po_files:
            self._report(PASS, "语言包", "未找到 locale/*/LC_MESSAGES/django.po（跳过）")
            return
        stale = []
        for po in po_files:
            mo = po.with_suffix(".mo")
            if not mo.is_file() or mo.stat().st_mtime < po.stat().st_mtime:
                # 语言码 = locale/<lang>/LC_MESSAGES/django.po 的 <lang> 段
                stale.append(po.parent.parent.name)
        if stale:
            self._report(
                WARN,
                "语言包",
                f"缺失或未更新：{', '.join(stale)}（界面文案将回退英文）",
                "python manage.py compilemessages",
            )
        else:
            self._report(PASS, "语言包", f"{len(po_files)} 个语言包已编译")

    def _check_permissions(self) -> None:
        try:
            from identity.models import UserInfo

            if not UserInfo.objects.exists():
                self._report(WARN, "权限点", "数据库尚未初始化（无用户）", "python ops/init_data.py")
                return
            from system.services import permission_sync as sync

            routes = sync.build_route_index()
            perms = sync.load_permission_menus()
            gaps = sync.scan_gaps(routes, perms)
            orphans, duplicates, _exempted, _known = sync.audit_permission_menus(routes, perms)
            if gaps:
                self._report(
                    WARN,
                    "权限点",
                    f"检测到 {len(gaps)} 条缺口（非超管将 403）",
                    "python manage.py sync_menu_permissions",
                )
                for route, method, _action in gaps[:DETAIL_LIMIT]:
                    self.stdout.write(f"        · {method:<6s} {route.url}")
                if len(gaps) > DETAIL_LIMIT:
                    self.stdout.write(f"        · ……其余 {len(gaps) - DETAIL_LIMIT} 条略")
            if orphans:
                self._report(
                    WARN,
                    "权限点",
                    f"检测到 {len(orphans)} 个库内孤儿权限点（种子已无对应端点）",
                    "python manage.py sync_menu_permissions --prune（建议先加 --dry-run 核对）",
                )
                for perm in orphans[:DETAIL_LIMIT]:
                    self.stdout.write(f"        · {perm.name} | {perm.path} | {perm.method or '-'}")
                if len(orphans) > DETAIL_LIMIT:
                    self.stdout.write(f"        · ……其余 {len(orphans) - DETAIL_LIMIT} 条略")
            if duplicates:
                self._report(
                    WARN,
                    "权限点",
                    f"检测到 {len(duplicates)} 个未登记的重复权限点（同 path+method）",
                    "确认是否为页签级独立权限位；是则登记 AUDIT_KNOWN_DUPLICATES，否则清理",
                )
            if not gaps and not orphans and not duplicates:
                self._report(PASS, "权限点", "代码路由与库内权限点一致")
        except Exception as exc:  # noqa: BLE001 自检：权限扫描失败转告警
            self._report(WARN, "权限点", f"扫描失败（跳过）：{exc}")

    def _check_seeds(self) -> None:
        """内置种子自检：分层清单可解析、归属/引用无错误、磁盘上的种子层没有被静默忽略。

        ``load_init_json`` 只发现 ``INSTALLED_APPS`` 里的应用——新应用写了 ``seeds/``
        但没进 ``XADMIN_APPS`` 时会被静默跳过（表现为「种子写了但没生效」）。
        """

        try:
            from system.services.seeding import build_plan, discover, validate_plan

            discovery = discover()
            # 与 `load_init_json --check` 同口径：展开示例层，否则 seeds/sample/ 的
            # 结构/引用错误在 doctor 里永远不可见
            plan = build_plan(discovery, include_sample=True)
            result = validate_plan(plan, manifests=discovery.manifests)
            problems = [*discovery.problems, *result.problems]
        except Exception as exc:  # noqa: BLE001 自检：种子校验失败转告警
            self._report(WARN, "内置种子", f"校验失败（跳过）：{exc}", "python manage.py load_init_json --list")
            return

        layers = len(discovery.manifests) + 1
        files = len(plan.all_specs())
        errors = [problem for problem in problems if problem.level == "error"]
        warnings = [problem for problem in problems if problem.level != "error"]
        if errors:
            self._report(
                FAIL,
                "内置种子",
                f"{layers} 层 / {files} 个文件，{len(errors)} 处错误（示例：{errors[0]}）",
                "python manage.py load_init_json --check 查看全部问题",
            )
            return

        ignored = self._ignored_seed_apps()
        if ignored:
            self._report(
                WARN,
                "内置种子",
                f"{layers} 层 / {files} 个文件；以下目录有 seeds/ 但应用未注册，装载时被忽略：{'、'.join(ignored)}",
                "config.yml 的 XADMIN_APPS 加入应用名后重启进程",
            )
            return
        self._report(PASS, "内置种子", f"{layers} 层 / {files} 个文件，0 error / {len(warnings)} warning")

    @staticmethod
    def _ignored_seed_apps() -> list[str]:
        """磁盘上有 ``seeds/manifest.json`` 但应用未注册的目录（按 app label 口径）。"""

        from django.apps import apps as django_apps

        root = Path(settings.PROJECT_DIR)
        registered = {config.label for config in django_apps.get_app_configs()}
        ignored: list[str] = []
        try:
            candidates = sorted(path for path in root.iterdir() if path.is_dir())
            candidates.extend(path for path in sorted(root.glob("packages/*/*")) if path.is_dir())
        except OSError:
            return ignored
        for candidate in candidates:
            if candidate.name in registered or candidate.name.startswith((".", "_")):
                continue
            if candidate.name in OPTIONAL_UNREGISTERED_SEED_APPS:
                continue
            if (candidate / "seeds" / "manifest.json").is_file():
                ignored.append(candidate.name)
        return ignored

    def _check_modules(self) -> None:
        try:
            from common.core.modules import modules_report, override_active, validate_deployment_config

            resolution = validate_deployment_config()
            report = modules_report(resolution)
            enabled = sum(1 for item in report if item["enabled"])
            detail = f"preset={resolution.preset}，启用 {enabled}/{len(report)} 个模块"
            # overrides 是「显式 MODULE_ENABLE/MODULE_DISABLE 条目」（可来自 config.yml /
            # 环境变量 / 后台覆盖行），本身是合法配置选择，不是问题；只有后台覆盖行
            # （DB 单行，会盖住 config.yml 基线）才需要提示清理命令。
            if resolution.overrides:
                detail += f"；显式增删 {len(resolution.overrides)} 条（{', '.join(resolution.overrides)}）"
            if override_active():
                self._report(
                    WARN,
                    "模块裁剪",
                    f"{detail}；存在后台覆盖行（当前生效组合来自覆盖行，非 config.yml 基线）",
                    "python manage.py xadmin module clear-override（清理覆盖，回到 config.yml 基线）",
                )
            else:
                self._report(PASS, "模块裁剪", detail)
            self._check_module_periodic_tasks()
        except Exception as exc:  # noqa: BLE001 自检：模块配置非法转失败项
            self._report(
                FAIL,
                "模块裁剪",
                f"配置非法：{exc}",
                "检查 config.yml 的 MODULE_PRESET / MODULE_ENABLE / MODULE_DISABLE",
            )

    def _check_module_periodic_tasks(self) -> None:
        """任务层切片自检（实现在 utils/platform/ops_doctor.py，按域归组）。"""
        report_stale_module_periodic_tasks(self._report, DETAIL_LIMIT)

    def _check_captcha_risk(self) -> None:
        """验证码风险档：反代信任、网段兜底与影子期样本检查。"""
        mode = str(getattr(settings, "CAPTCHA_RISK_MODE", "enforce") or "enforce").strip().lower()
        whitelist = list(getattr(settings, "SECURITY_LOGIN_IP_WHITE_LIST", []) or [])
        trust_private = bool(getattr(settings, "CAPTCHA_RISK_TRUST_PRIVATE_NETWORKS", True))
        trusted_proxies = list(getattr(settings, "TRUSTED_PROXY_IPS", []) or [])
        samples = days = 0
        if mode == "enforce":
            try:
                from captcha.models import CaptchaLog

                shadow = CaptchaLog.objects.filter(mode="shadow")
                samples, days = shadow.count(), shadow.values("ts__date").distinct().count()
            except Exception:  # noqa: BLE001 数据库不可用时由数据库自检项报告
                pass
        findings = captcha_risk_findings(
            mode=mode,
            whitelist=whitelist,
            trust_private=trust_private,
            trusted_proxies=trusted_proxies,
            samples=samples,
            days=days,
        )
        for item in findings:
            self._report(
                PASS if item["level"] == "pass" else WARN,
                item["name"],
                item["detail"],
                item.get("fix"),
            )

    def _check_ai_declarations(self) -> None:
        """AI 动作声明自检：发现结果与路由面对齐（各应用 ``ai_declarations.py``）。

        - 无声明：跳过（不是所有模块都需要 AI 化）；
        - 声明式动作 path / 内置动作权限点路径无法 resolve：失败（工具目录会指向
          不存在的端点，执行端静默降级为「动作不可用」）。
        """
        if not is_package_enabled("ai"):
            return self._report(PASS, "AI 动作声明", "AI 包已摘除，跳过（能力不可用）")
        from django.urls import Resolver404, resolve

        from ai.contracts import PATH_PLACEHOLDER, action_specs, build_action_url

        checked, broken = 0, []
        try:
            specs = action_specs()
        except Exception as exc:  # noqa: BLE001 声明合并失败（重复 key / 声明形状非法）即缺陷
            self._report(
                FAIL,
                "AI 动作声明",
                f"注册表构建失败：{exc}",
                "检查各应用 ai_declarations.py 的声明（key 唯一、形状合法）",
            )
            return
        for key, spec in specs.items():
            if hasattr(spec, "path"):
                url = build_action_url(spec, {m.group(1): "1" for m in PATH_PLACEHOLDER.finditer(spec.path)})
                if url is None:
                    broken.append(f"{key}: 存在未覆盖的 path 占位 {spec.path}")
                    continue
                checked += 1
                try:
                    resolve(url.split("?", 1)[0])
                except Resolver404:
                    broken.append(f"{key} -> {spec.path}")
                continue
            for _method, path in spec.required_visits:
                checked += 1
                try:
                    resolve(str(path).replace("<pk>", "1"))
                except Resolver404:
                    broken.append(f"{key} -> {path}")
        if broken:
            self._report(
                FAIL,
                "AI 动作声明",
                f"{len(broken)} 条声明对不上路由：{broken[:3]}",
                "修正所属应用 ai_declarations.py 的声明 path（口径见 ai/services/actions/ai_api_actions.py）",
            )
        elif checked:
            self._report(PASS, "AI 动作声明", f"{checked} 条声明路径可解析（动作 {len(specs)} 个）")
        else:
            self._report(PASS, "AI 动作声明", "无声明（非 AI 化模块，跳过）")

    def _check_frontend_contract(self) -> None:
        local = Path(settings.BASE_DIR) / "docs" / "schema"
        front = Path(settings.BASE_DIR).parent / "xadmin-client" / "contract" / "schema"
        if not front.is_dir():
            self._report(PASS, "契约镜像", "未检出前端仓库（xadmin-client），跳过")
            return
        local_files = {p.name: p for p in local.glob("*.json")}
        front_files = {p.name: p for p in front.glob("*.json")}
        common = sorted(set(local_files) & set(front_files))
        mismatched = []
        for name in common:
            try:
                if json.loads(local_files[name].read_text(encoding="utf8")) != json.loads(
                    front_files[name].read_text(encoding="utf8")
                ):
                    mismatched.append(name)
            except Exception as exc:  # noqa: BLE001 自检：前端契约文件解析失败仅记录差异
                mismatched.append(f"{name}（解析失败：{exc}）")
        missing = sorted(set(local_files) - set(front_files))
        if mismatched or missing:
            detail = "不一致：" + "、".join(mismatched) if mismatched else "前端缺少：" + "、".join(missing)
            self._report(
                WARN,
                "契约镜像",
                f"后端 docs/schema 与前端 contract/schema {detail}",
                "同步 schema 后运行 pnpm check:contract",
            )
        else:
            self._report(PASS, "契约镜像", f"{len(common)} 个 schema 与前端一致")

    def _check_version_sync(self) -> None:
        """前后端版本一致性（server/const.py VERSION ↔ xadmin-client/package.json）。

        单仓检出 / 容器内（同工作区无前端仓库）时跳过；不一致只告警不判失败
        （版本号可能在两仓 PR 之间短暂领先），发布侧另有 tag 门禁强制拦截
        （.github/workflows/build-image.yml 的 check-version）。
        """
        from server.const import VERSION

        client_pkg = Path(settings.BASE_DIR).parent / "xadmin-client" / "package.json"
        if not client_pkg.is_file():
            self._report(PASS, "版本一致", "未检出前端仓库（xadmin-client），跳过")
            return
        try:
            client_version = json.loads(client_pkg.read_text(encoding="utf8")).get("version", "")
        except Exception as exc:  # noqa: BLE001 自检项不因读取失败而中断
            self._report(WARN, "版本一致", f"前端 package.json 解析失败：{exc}")
            return
        if client_version == VERSION:
            self._report(PASS, "版本一致", f"前后端版本一致（{VERSION}）")
        else:
            self._report(
                WARN,
                "版本一致",
                f"后端 {VERSION} vs 前端 {client_version or '未知'}",
                "同步修改 server/const.py 与 xadmin-client/package.json（发布 tag 门禁会强校验）",
            )
