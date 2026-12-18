# -*- coding: utf-8 -*-
"""doctor / post_upgrade 管理命令守护测试。

doctor 是「只读自检 + 修复命令提示」，本文件钉死：
1. 在可用的测试环境（sqlite + FakeRedis）下能完整跑通、无失败项（不抛 SystemExit）；
2. 关键检查项出现在输出（配置与密钥 / 数据库 / Redis / 语言包 / 模块裁剪 / 契约镜像）；
3. --skip-permissions 生效；
4. post_upgrade 的参数分支可跑通且输出完成标记。

注意：doctor 的失败项（❌）会触发 SystemExit(1)——测试环境 DB/Redis 均可用，
不应出现失败项；此处用「不抛异常」作为跨环境稳定的断言口径。
"""

import json
import shutil
import sys
from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command

# doctor 会连数据库（连通性检查 / 权限点扫描），必须允许 DB 访问
pytestmark = pytest.mark.django_db


def _run(cmd, *args, **kwargs):
    out = StringIO()
    call_command(cmd, *args, stdout=out, **kwargs)
    return out.getvalue()


class TestDoctor:
    def test_full_run_outputs_all_sections(self):
        output = _run("doctor")
        for section in (
            "环境自检",
            "配置与密钥",
            "数据库",
            "大表容量",
            "Redis",
            "语言包",
            "包注册表",
            "模块裁剪",
            "契约镜像",
            "版本一致",
            "结果：",
        ):
            assert section in output, f"缺少检查项输出：{section}"

    def test_skip_permissions_section_absent(self):
        output = _run("doctor", "--skip-permissions")
        assert "权限点：" not in output
        assert "结果：" in output

    def test_no_failure_exit_in_test_env(self):
        # 测试环境 DB（sqlite）与缓存（FakeRedis）均可用：不应有任何 ❌ 导致退出
        output = _run("doctor")
        assert "失败 0" in output

    def test_seeds_section_passes(self):
        """内置种子自检：分层清单/归属可解析时通过（仓库种子应保持 0 error）。"""

        output = _run("doctor")
        assert "内置种子" in output
        assert "0 error" in output


class TestSeedCheck:
    """种子层被静默忽略是「写了种子不生效」的典型现场，doctor 必须点出来。"""

    def test_unregistered_seed_dir_warns(self, monkeypatch, tmp_path):
        # 平台层要一起搬进临时目录：种子校验需要 userrole/grants 等平台行
        shutil.copytree(Path(settings.PROJECT_DIR) / "loadjson", tmp_path / "loadjson")
        seed_dir = tmp_path / "orphanapp" / "seeds"
        seed_dir.mkdir(parents=True)
        (seed_dir / "manifest.json").write_text(
            json.dumps({"version": 1, "app": "orphanapp", "files": []}), encoding="utf-8"
        )
        monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))

        output = _run("doctor")

        assert "未注册" in output
        assert "orphanapp" in output
        assert "失败 0" in output  # 只是告警，不判失败

    def test_official_demo_seed_dir_is_not_warned(self, monkeypatch, tmp_path):
        """官方 demo 是可选示例 app：未注册时 seeds 忽略是预期，不应告警。"""

        shutil.copytree(Path(settings.PROJECT_DIR) / "loadjson", tmp_path / "loadjson")
        seed_dir = tmp_path / "demo" / "seeds"
        seed_dir.mkdir(parents=True)
        (seed_dir / "manifest.json").write_text(
            json.dumps({"version": 1, "app": "demo", "files": []}), encoding="utf-8"
        )
        monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))

        output = _run("doctor")

        assert "未注册" not in output
        assert "失败 0" in output

    def test_demo_seed_dir_is_not_warned_when_unregistered(self, monkeypatch, tmp_path):
        """demo_seed 随 demo 条件装配：未注册时其 seeds 忽略是预期，不应告警。"""

        shutil.copytree(Path(settings.PROJECT_DIR) / "loadjson", tmp_path / "loadjson")
        seed_dir = tmp_path / "demo_seed" / "seeds"
        seed_dir.mkdir(parents=True)
        (seed_dir / "manifest.json").write_text(
            json.dumps({"version": 1, "app": "demo_seed", "files": []}), encoding="utf-8"
        )
        monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))

        output = _run("doctor")

        assert "未注册" not in output
        assert "失败 0" in output


class TestLocaleCheck:
    """语言包检查：缺失 .mo 时报出**语言码**（zh/en），而不是父目录名 locale。"""

    def _prepare(self, tmp_path, *, stale_lang):
        base = tmp_path / "server"
        for lang in ("zh", "en"):
            target = base / "locale" / lang / "LC_MESSAGES"
            target.mkdir(parents=True)
            (target / "django.po").write_text("", encoding="utf-8")
            if lang != stale_lang:
                (target / "django.mo").write_text("", encoding="utf-8")
        return base

    def test_reports_language_code(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "BASE_DIR", str(self._prepare(tmp_path, stale_lang="zh")))
        output = _run("doctor")
        assert "缺失或未更新：zh" in output
        assert "缺失或未更新：locale" not in output

    def test_compiled_locale_passes(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "BASE_DIR", str(self._prepare(tmp_path, stale_lang="")))
        output = _run("doctor")
        assert "2 个语言包已编译" in output


class TestModuleCheck:
    """模块裁剪检查：区分「显式增删（合法配置）」与「后台覆盖行（盖住基线，需清理）」。"""

    class _Resolution:
        preset = "full"
        enabled = frozenset({"a"})
        disabled = frozenset({"b"})
        overrides = ("chat-",)

    def _patch(self, monkeypatch, *, override_row: bool):
        from common.core import modules as mod

        monkeypatch.setattr(mod, "validate_deployment_config", lambda: self._Resolution())
        monkeypatch.setattr(mod, "modules_report", lambda resolution=None: [{"enabled": True}, {"enabled": False}])
        monkeypatch.setattr(mod, "override_active", lambda: override_row)

    def test_explicit_entries_are_pass_without_clear_fix(self, monkeypatch):
        self._patch(monkeypatch, override_row=False)
        output = _run("doctor")
        assert "显式增删 1 条（chat-）" in output
        assert "后台覆盖行" not in output
        assert "xadmin module clear-override" not in output

    def test_db_override_row_warns_with_clear_fix(self, monkeypatch):
        self._patch(monkeypatch, override_row=True)
        output = _run("doctor")
        assert "后台覆盖行" in output
        assert "xadmin module clear-override" in output
        assert "失败 0" in output  # 覆盖行只是告警，不判失败

    def test_invalid_config_reports_fail_with_fix(self, monkeypatch):
        """非法模块名必须由 doctor 报出（FAIL + 修复命令），而不是 setup 阶段的裸 traceback。"""
        from django.core.exceptions import ImproperlyConfigured

        from common.core import modules as mod

        def _boom():
            raise ImproperlyConfigured("MODULE_ENABLE/MODULE_DISABLE 中存在未知模块：not_exist")

        monkeypatch.setattr(mod, "validate_deployment_config", _boom)
        out = StringIO()
        with pytest.raises(SystemExit):
            call_command("doctor", stdout=out)
        output = out.getvalue()
        assert "配置非法" in output
        assert "not_exist" in output
        assert "MODULE_PRESET / MODULE_ENABLE / MODULE_DISABLE" in output


class TestReadyExcludesDoctor:
    """doctor 是诊断入口：模块配置非法时也必须能跑起来（ready() 不得先行 fail-fast）。"""

    def test_ready_skips_module_validation_for_doctor(self, monkeypatch):
        from django.apps import apps as django_apps

        from common.core import modules as mod

        calls = []
        monkeypatch.setattr(mod, "validate_deployment_config", lambda: calls.append(1))
        monkeypatch.setattr(sys, "argv", ["manage.py", "doctor"])

        django_apps.get_app_config("common").ready()

        assert calls == [], "doctor 命令下 ready() 不应做模块配置校验（否则 doctor 无法诊断非法配置）"


class TestSecurityPostureCheck:
    """安全基线三态自检（审查修复 SEC-L1/L2/L3 的 doctor 落实项）。

    三态设计「默认取兼容口径、部署按风险面收紧」——doctor 的职责是把默认宽松档
    点名告警（不判失败），并对已收紧的部署给出通过。
    """

    def test_default_loose_mode_reports_advisories(self):
        """默认宽松档（非 DEBUG）：CSRF / HTTPS / CSP 三条各给告警与收紧指引。"""
        output = _run("doctor")
        assert "安全基线" in output
        assert "CSRF_REQUIRE_ORIGIN 未开启" in output
        assert "SECURITY_HTTPS_ENABLED 未开启" in output
        assert "CSP 运行期档位：report-only" in output
        assert "失败 0" in output  # 只告警，不判失败

    def test_tightened_flags_report_pass(self, settings):
        """已收紧部署：三项均通过（CSRF / HTTPS 开启 + CSP 切 enforce）。"""
        from system.models import SystemConfig

        settings.DEBUG = False
        settings.CSRF_REQUIRE_ORIGIN = True
        settings.SECURITY_HTTPS_ENABLED = True
        SystemConfig.objects.create(key="CSP_MODE", value="enforce", is_active=True)

        output = _run("doctor")

        assert "CSRF Origin 兜底已开启" in output
        assert "HTTPS 安全头已开启" in output
        assert "CSP 运行期档位：enforce" in output

    def test_debug_env_exempted(self, settings):
        """开发态（DEBUG）豁免：三条基线不告警。"""
        settings.DEBUG = True
        output = _run("doctor")
        assert "开发态（DEBUG）豁免" in output
        assert "CSRF_REQUIRE_ORIGIN 未开启" not in output
        assert "SECURITY_HTTPS_ENABLED 未开启" not in output


class TestPluginRuntimeSecurityCheck:
    """运行时插件安全摘要：严格关闭且非测试环境时告警并给生产配置命令，严格开启通过。"""

    @staticmethod
    def _patch(monkeypatch, summary):
        from devtools.services import plugin_trust_policy

        monkeypatch.setattr(plugin_trust_policy, "security_posture_summary", lambda: summary)

    def test_strict_enabled_reports_pass(self, monkeypatch):
        self._patch(
            monkeypatch,
            {
                "strict": True,
                "strict_reason": "env:XADMIN_PLUGIN_STRICT_SECURITY",
                "signature_policy": "signed-only",
                "worker_isolation": "bwrap",
            },
        )
        output = _run("doctor")
        assert "[✅] 插件运行时安全" in output
        assert "strict=on" in output
        assert "signed-only" in output
        assert "bwrap" in output
        assert "失败 0" in output

    def test_strict_disabled_outside_pytest_warns_with_fix(self, monkeypatch):
        self._patch(
            monkeypatch,
            {
                "strict": False,
                "strict_reason": "debug",
                "signature_policy": "allow-unsigned",
                "worker_isolation": "off",
            },
        )
        output = _run("doctor")
        assert "[⚠️] 插件运行时安全" in output
        assert "strict=off" in output
        assert "原因：debug" in output
        assert "XADMIN_PLUGIN_STRICT_SECURITY=1" in output
        assert "DEBUG=false" in output
        assert "失败 0" in output

    def test_pytest_reason_is_exempted(self, monkeypatch):
        self._patch(
            monkeypatch,
            {
                "strict": False,
                "strict_reason": "pytest",
                "signature_policy": "allow-unsigned",
                "worker_isolation": "off",
            },
        )
        output = _run("doctor")
        assert "[✅] 插件运行时安全" in output
        assert "测试环境豁免" in output

    def test_strict_without_effective_isolation_fails(self, monkeypatch):
        self._patch(
            monkeypatch,
            {
                "strict": True,
                "strict_reason": "env:XADMIN_PLUGIN_STRICT_SECURITY",
                "signature_policy": "signed-only",
                "worker_isolation": "none",
                "isolation": {"configured": "auto", "effective": "none", "available": False},
            },
        )
        out = StringIO()
        with pytest.raises(SystemExit):
            call_command("doctor", stdout=out)
        output = out.getvalue()
        assert "[❌] 插件运行时安全" in output
        assert "available=no" in output
        assert "拒绝加载" in output


class TestPackageRegistryCheck:
    """包注册表自检：doctor 输出 0 问题 PASS；有问题时 FAIL 并点名问题码与修复入口。"""

    def test_clean_registry_passes(self):
        output = _run("doctor")
        assert "[✅] 包注册表" in output
        assert "失败 0" in output

    def test_problems_fail_with_problem_codes(self, monkeypatch):
        from common.core.package import Problem
        from system.utils.platform import package_doctor

        monkeypatch.setattr(
            package_doctor,
            "package_registry_summary",
            lambda: (3, [Problem(code="XADM-PKG-206", message="host 不兼容", package="my_package")]),
        )
        out = StringIO()

        with pytest.raises(SystemExit):
            call_command("doctor", stdout=out)

        output = out.getvalue()
        assert "[❌] 包注册表" in output
        assert "XADM-PKG-206" in output
        assert "xadmin package validate" in output


class TestVersionSyncCheck:
    """前后端版本一致性（doctor 第 8 项）：同工作区检出前端时比对，缺失跳过、不一致告警。"""

    @staticmethod
    def _prepare(tmp_path, client_version):
        """构造隔离的 BASE_DIR 与同级 xadmin-client/package.json。"""
        base = tmp_path / "xadmin-server"
        base.mkdir()
        client = tmp_path / "xadmin-client"
        client.mkdir()
        (client / "package.json").write_text(json.dumps({"version": client_version}), encoding="utf-8")
        return base

    def test_skips_without_client_repo(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "BASE_DIR", str(tmp_path / "xadmin-server-none"))
        output = _run("doctor")
        assert "未检出前端仓库" in output

    def test_match_passes(self, monkeypatch, tmp_path):
        from server.const import VERSION

        monkeypatch.setattr(settings, "BASE_DIR", str(self._prepare(tmp_path, VERSION)))
        output = _run("doctor")
        assert f"前后端版本一致（{VERSION}）" in output

    def test_mismatch_warns_with_fix(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "BASE_DIR", str(self._prepare(tmp_path, "0.0.1")))
        output = _run("doctor")
        assert "0.0.1" in output
        assert "同步修改 server/const.py" in output
        assert "失败 0" in output  # 版本不一致只告警，不判失败

    def test_broken_package_json_warns(self, monkeypatch, tmp_path):
        base = self._prepare(tmp_path, "0.0.1")
        (tmp_path / "xadmin-client" / "package.json").write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(settings, "BASE_DIR", str(base))
        output = _run("doctor")
        assert "解析失败" in output


class TestPostUpgrade:
    def test_skip_branches_run_through(self):
        output = _run("post_upgrade", "--skip-seed", "--skip-compile", "--skip-permissions")
        assert "跳过种子导入" in output
        assert "跳过语言包编译" in output
        assert "跳过权限点扫描" in output
        assert "post_upgrade 完成" in output

    def test_permission_scan_branch(self):
        output = _run("post_upgrade", "--skip-seed", "--skip-compile")
        assert "权限点与字段白名单" in output
        assert "post_upgrade 完成" in output

    def test_field_permission_gap_is_auto_filled(self, superuser):
        """升级收尾**自动**补齐字段白名单。

        字段权限是 fail-closed 的零字段口径：白名单为空/脱节时列表输出空对象、
        ``search-columns`` 返回空数组，表现为「有菜单、没有列」。4.x 没有这道门，
        存量角色升级后极易命中，因此收尾阶段自动补齐（只补缺口，不改已配置的裁剪）。
        """
        from identity.models import UserRole
        from system.models import Menu, MenuMeta, ModelLabelField

        root = ModelLabelField.objects.create(
            name="notifications.messagecontent", label="消息中心", field_type=ModelLabelField.FieldChoices.ROLE
        )
        child = ModelLabelField.objects.create(
            name="title", label="通知标题", field_type=ModelLabelField.FieldChoices.ROLE, parent=root
        )
        meta = MenuMeta.objects.create(title="消息通知列表")
        menu = Menu.objects.create(
            name="list:GapNotice",
            path="api/notifications/notice-messages$",
            menu_type=Menu.MenuChoices.PERMISSION,
            method="GET",
            meta=meta,
        )
        role = UserRole.objects.create(name="升级字段缺口角色", code="upgrade_field_gap_role")
        role.menu.add(menu)

        output = _run("post_upgrade", "--skip-seed", "--skip-compile")

        from system.models import FieldPermission

        assert "字段白名单补齐：1 个（角色, 权限点）" in output
        assert "字段白名单完整覆盖" in output
        permission = FieldPermission.objects.get(role=role, menu=menu)
        assert permission.field.filter(pk=child.pk).exists(), "应把缺失的模型字段节点补进白名单"

    def test_legacy_menu_model_binding_is_backfilled(self, superuser):
        """升级库的老权限菜单没有 model 绑定 → 按 API 路径回填，白名单才补得出来。

        4.x 的权限菜单行没有「模型」概念，5.x 的字段白名单以 ``menu.model`` 为准；
        不回填就出现「审计看不到缺口、白名单补不出来、页面没有列」。
        """
        from identity.models import UserRole
        from system.models import Menu, MenuMeta, ModelLabelField

        root = ModelLabelField.objects.create(
            name="notifications.messagecontent", label="消息中心", field_type=ModelLabelField.FieldChoices.ROLE
        )
        child = ModelLabelField.objects.create(
            name="title", label="通知标题", field_type=ModelLabelField.FieldChoices.ROLE, parent=root
        )
        meta = MenuMeta.objects.create(title="消息通知列表")
        menu = Menu.objects.create(
            name="list:LegacyNotice",
            path="api/notifications/notice-messages$",
            menu_type=Menu.MenuChoices.PERMISSION,
            method="GET",
            meta=meta,
        )
        role = UserRole.objects.create(name="老库角色", code="legacy_menu_role")
        role.menu.add(menu)
        assert not menu.model.exists(), "前置：老菜单没有 model 绑定"

        # 升级库的典型形态：行里只绑了「关联模型」，缺接口自己的模型（部分脱节）
        from system.models import FieldPermission

        wrong_root = ModelLabelField.objects.create(
            name="identity.userinfo", label="用户", field_type=ModelLabelField.FieldChoices.ROLE
        )
        wrong_child = ModelLabelField.objects.create(
            name="username", label="账号", field_type=ModelLabelField.FieldChoices.ROLE, parent=wrong_root
        )
        permission = FieldPermission.objects.create(role=role, menu=menu)
        permission.field.set([wrong_child])

        output = _run("post_upgrade", "--skip-seed", "--skip-compile")

        menu.refresh_from_db()
        assert menu.model.filter(pk=root.pk).exists(), "应按 API 路径回填模型绑定"
        assert "权限菜单补模型绑定：1 个" in output
        permission.refresh_from_db()
        assert permission.field.filter(pk=child.pk).exists(), "应把接口自身模型的字段补进白名单"
        assert permission.field.filter(pk=wrong_child.pk).exists(), "行内原有配置不能被删"

    def test_field_permission_fix_can_be_skipped(self, superuser):
        """--skip-field-permissions：只报告不写库（排查/演练时用）。"""
        from identity.models import UserRole
        from system.models import FieldPermission, Menu, MenuMeta, ModelLabelField

        root = ModelLabelField.objects.create(
            name="demo.upgrade_skip", label="跳过示例", field_type=ModelLabelField.FieldChoices.ROLE
        )
        ModelLabelField.objects.create(
            name="title", label="标题", field_type=ModelLabelField.FieldChoices.ROLE, parent=root
        )
        meta = MenuMeta.objects.create(title="跳过示例列表")
        menu = Menu.objects.create(
            name="list:UpgradeSkip",
            path="api/demo/upgrade-skip$",
            menu_type=Menu.MenuChoices.PERMISSION,
            method="GET",
            meta=meta,
        )
        menu.model.set([root])
        role = UserRole.objects.create(name="跳过字段角色", code="upgrade_field_skip_role")
        role.menu.add(menu)

        output = _run("post_upgrade", "--skip-seed", "--skip-compile", "--skip-field-permissions")

        assert "跳过字段白名单补齐" in output
        assert not FieldPermission.objects.filter(role=role, menu=menu).exists()


class _FakeRoute:
    url = "api/demo/book$"


class TestStartupPermissionCheck:
    """启动自检（hands.check_permission_gaps）：仅 DEV 告警、不阻塞启动。"""

    def _hands(self, monkeypatch, debug: bool):
        from common.management.commands.services import hands

        monkeypatch.setattr(hands, "DEBUG", debug)
        return hands

    def test_disabled_when_debug_off(self, monkeypatch):
        from system.services import permission_sync

        hands = self._hands(monkeypatch, debug=False)
        called = []
        monkeypatch.setattr(permission_sync, "scan_permission_gaps", lambda: called.append(1) or [])

        hands.check_permission_gaps()

        assert called == [], "生产（DEBUG=false）不应执行启动期权限点扫描"

    def test_warns_when_gaps_found(self, monkeypatch):
        from system.services import permission_sync

        hands = self._hands(monkeypatch, debug=True)
        warnings = []
        monkeypatch.setattr(permission_sync, "scan_permission_gaps", lambda: [(_FakeRoute(), "POST", "create")])
        monkeypatch.setattr(hands.logger, "warning", lambda msg: warnings.append(msg))

        hands.check_permission_gaps()

        assert warnings and "权限点缺口" in warnings[0]

    def test_swallows_scan_errors(self, monkeypatch):
        from system.services import permission_sync

        hands = self._hands(monkeypatch, debug=True)
        warnings = []

        def _boom():
            raise RuntimeError("boom")

        monkeypatch.setattr(permission_sync, "scan_permission_gaps", _boom)
        monkeypatch.setattr(hands.logger, "warning", lambda msg: warnings.append(msg))

        hands.check_permission_gaps()  # 不应抛出（自检失败不得阻塞启动）

        assert warnings and "跳过" in warnings[0]


class TestRedisPersistenceCheck:
    """Redis AOF 持久化自检（BE-L6 部署校验）：compose 默认开启、自管关闭要点名。"""

    @staticmethod
    def _patch_conn(monkeypatch, appendonly: str):
        from types import SimpleNamespace

        import django_redis

        monkeypatch.setattr(
            django_redis,
            "get_redis_connection",
            lambda _alias: SimpleNamespace(config_get=lambda _key: {"appendonly": appendonly}),
        )

    def test_aof_enabled_passes(self, monkeypatch):
        self._patch_conn(monkeypatch, "yes")
        output = _run("doctor")
        assert "AOF 已开启" in output

    def test_aof_disabled_warns_with_fix(self, monkeypatch):
        self._patch_conn(monkeypatch, "no")
        output = _run("doctor")
        assert "AOF 未开启" in output
        assert "Celery broker" in output
        assert "appendonly yes" in output
        assert "失败 0" in output  # 只告警不判失败

    def test_unsupported_backend_skips(self, monkeypatch):
        import django_redis

        def boom(_alias):
            raise RuntimeError("FakeRedis has no CONFIG GET")

        monkeypatch.setattr(django_redis, "get_redis_connection", boom)
        output = _run("doctor")
        assert "无法读取 appendonly 配置" in output


class TestBeatScheduleCheck:
    """周期调度存活自检（BE-M2 根因治理：beat 停摆要能被发现）。"""

    @staticmethod
    def _make_task(name: str, last_run_at):
        from django_celery_beat.models import IntervalSchedule, PeriodicTask

        interval, _ = IntervalSchedule.objects.get_or_create(every=300, period=IntervalSchedule.SECONDS)
        return PeriodicTask.objects.create(
            name=name, task="system.tasks." + name, enabled=True, last_run_at=last_run_at, interval=interval
        )

    def test_no_enabled_tasks_skips(self):
        output = _run("doctor")
        assert "无启用的周期任务" in output

    def test_fresh_schedule_passes(self):
        from django.utils import timezone

        self._make_task("fresh_job", timezone.now())
        try:
            output = _run("doctor")
            assert "周期任务调度正常" in output
        finally:
            from django_celery_beat.models import PeriodicTask

            PeriodicTask.objects.all().delete()

    def test_stale_schedule_warns(self):
        import datetime

        from django.utils import timezone

        self._make_task("stale_job", timezone.now() - datetime.timedelta(hours=3))
        try:
            output = _run("doctor")
            assert "beat 疑似停摆" in output
            assert "xadmin-celery-beat" in output
            assert "失败 0" in output  # 只告警不判失败
        finally:
            from django_celery_beat.models import PeriodicTask

            PeriodicTask.objects.all().delete()

    def test_never_scheduled_warns(self):
        self._make_task("idle_job", None)
        try:
            output = _run("doctor")
            assert "从未运行" in output
            assert "beat 疑似从未调度" in output
        finally:
            from django_celery_beat.models import PeriodicTask

            PeriodicTask.objects.all().delete()
