#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package install``：校验 → 安装 → 注册 → 迁移 → 种子 → 自检。

流程：校验 v2 ``xadmin.json``（宿主 / SDK 兼容）→ ``uv pip install -e``（缺 uv 退回 pip）→
写 ``XADMIN_APPS``（``--no-enable`` 跳过）→ 逐个 app ``migrate`` → ``load_init_json`` +
权限缺口扫描 → ``doctor --plugin`` → 重启提示与回滚指引。
``--dry-run`` 只打印计划：不写 config、不装包、不迁移、不写库。
"""

import io
import json
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management import call_command, load_command_class
from django.core.management.base import CommandError

from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifest,
    PackageManifestError,
    load_package_manifest,
    v2_manifest_path,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION
from devtools.services.config_registration import ConfigRegistrationError, register_apps
from devtools.services.plugin_runtime_control import (
    ControlPlaneBusyError,
    control_plane_lock,
    control_plane_problem,
)
from devtools.services.plugin_runtime_store import problem_dict

from .package_config import find_default_config as find_config
from .package_install_notice import (
    UV_SYNC_NOTICE,
    install_error_payload,
    module_notice,
    notice_lines,
    restart_hint,
    style_or_plain,
)
from .package_install_rerun import (
    child_env,
    missing_installed_apps,
    rerun_guarded,
    run_rerun_command,
    self_command,
    write_child_output,
)
from .package_install_runtime import app_has_no_migrations, install_command
from .package_install_runtime import run_install as _run_install

OUTPUT_TAIL = 20


def permission_gap_count() -> int:
    """直接取 ``sync_menu_permissions --dry-run`` 返回的结构化缺口数据（不解析中文输出文案）。"""

    command = load_command_class("system", "sync_menu_permissions")
    call_command(command, "--dry-run", stdout=io.StringIO())
    summary = getattr(command, "summary", None)
    return int(summary.get("permission_gaps", 0)) if isinstance(summary, dict) else 0


class PackageInstallRunner:
    """执行安装流程并把人类可读输出写到 stdout（JSON 模式下改走 stderr）。"""

    def __init__(self, options: dict[str, Any], stdout: Any, stderr: Any, style: Any = None) -> None:
        self.options = options
        self.stdout = stdout
        self.stderr = stderr
        self.style = style_or_plain(style)
        self.json_mode = bool(options.get("json_output"))
        self.steps: list[dict[str, str]] = []
        self.problems: list[dict[str, str]] = []
        self.failed = False
        self.pending_restart = False
        self.pending_apps: list[str] = []
        self.handoff_code: int | None = None
        self.modules_notice: dict[str, Any] | None = None

    # ------------------------------------------------------------------ 入口

    def run(self) -> int:
        manifest, manifest_path = self._prepare_manifest(str(self.options["target"]))
        self.modules_notice = module_notice(manifest)
        self._say(self.style.MIGRATE_HEADING(f"[xadmin package install] {manifest.id} {manifest.version}"))
        self._say(f"  清单：{manifest_path}")
        self._say(f"  宿主：{settings.VERSION}（config.yml 的 XADMIN_APPS）")

        config_changed = self._run_steps(manifest, manifest_path)
        if self.handoff_code is not None:
            return self.handoff_code
        self._footer(manifest, config_changed)
        if self.json_mode:
            self._emit_json(manifest)
        return 1 if self.failed else 0

    def _call_command(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """统一管理命令输出路由：JSON 模式下人类可读日志改走 stderr，保持 stdout 单一 JSON。"""
        stream = self.stderr if self.json_mode else self.stdout
        kwargs.setdefault("stdout", stream)
        kwargs.setdefault("stderr", stream)
        return call_command(name, *args, **kwargs)

    def _run_steps(self, manifest: PackageManifest, manifest_path: Path) -> bool:
        """执行各步骤；非 dry-run 时外层持有控制面单写者锁，忙时转 409 结构化错误。"""

        if self.options["dry_run"]:
            return self._run_steps_locked(manifest, manifest_path)
        try:
            with control_plane_lock(owner=f"package-install:{manifest.id}"):
                return self._run_steps_locked(manifest, manifest_path)
        except ControlPlaneBusyError as exc:
            problem = control_plane_problem(exc, manifest.id)
            self.problems.append(problem_dict(problem))
            self._record("lock", "failed", f"[{problem.code}] {problem.message}")
            return False

    def _run_steps_locked(self, manifest: PackageManifest, manifest_path: Path) -> bool:
        self._install_step(manifest, manifest_path)
        config_changed = self._enable_step(manifest)
        if not self.options["dry_run"] and not self.options["no_enable"]:
            pending = missing_installed_apps(self._apps(manifest))
            if pending and self._handoff_rerun(pending):
                return config_changed
            if pending:
                self._pending_restart_steps(manifest, pending)
                return config_changed
        self._migrate_step(manifest)
        self._seed_step()
        self._doctor_step(manifest)
        return config_changed

    def _handoff_rerun(self, pending: list[str]) -> bool:
        """首次安装后 app 未进当前进程 INSTALLED_APPS：子进程续跑自身并透传输出 / 退出码。"""

        if rerun_guarded():
            return False
        cmd = self_command(options=self.options)
        if not cmd:
            return False
        self._say(f"  {', '.join(pending)} 尚未进入当前进程 INSTALLED_APPS，启动子进程续跑本命令")
        try:
            code, out, err = run_rerun_command(cmd, child_env())
        except OSError as exc:
            self._say(f"  ! 无法启动子进程续跑（{exc}）")
            return False
        write_child_output(self.stdout, self.stderr, out, err)
        self.handoff_code = code
        return True

    def _pending_restart_steps(self, manifest: PackageManifest, pending: list[str]) -> None:
        apps = self._apps(manifest)
        reason = f"app {', '.join(pending)} 尚未进入当前进程 INSTALLED_APPS；重启宿主后重跑本命令"
        self.pending_restart = True
        self.pending_apps = list(pending)
        self.failed = True
        if not apps:
            self._record("migrate", "skipped", "清单未声明 apps，无需迁移")
        elif self.options["skip_migrate"]:
            self._record("migrate", "skipped", "--skip-migrate：跳过迁移")
        else:
            self._record("migrate", "pending-restart", reason)
        if self.options["skip_seeds"]:
            self._record("seeds", "skipped", "--skip-seeds：跳过种子与权限点扫描")
        else:
            self._record("seeds", "pending-restart", reason)
        self._record("selfcheck", "pending-restart", reason)

    # ------------------------------------------------------------------ 各步

    def _prepare_manifest(self, target: str) -> tuple[PackageManifest, Path]:
        manifest_path = self._manifest_path(target)
        try:
            package = load_package_manifest(manifest_path)
        except PackageManifestError as exc:
            self._say(self.style.ERROR(f"  ! [{exc.code}] {exc}"))
            raise CommandError(
                f"读取包清单失败：{manifest_path}\n  原因：[{exc.code}] {exc}\n"
                f"  下一步：修正 {MANIFEST_FILENAME}（schemaVersion 2 清单）后重跑"
            ) from exc
        problems = validate_package_manifest(
            package,
            host_version=str(settings.VERSION),
            sdk_backend_version=PLUGIN_SDK_VERSION,
        )
        for problem in problems:
            self._say(self.style.ERROR(f"  ! [{problem.code}] {problem.message}"))
        if problems:
            codes = "、".join(sorted({problem.code for problem in problems}))
            raise CommandError(
                f"包清单校验未通过（{len(problems)} 条，问题码：{codes}）：{manifest_path}\n"
                f"  下一步：按上方逐条修正 {MANIFEST_FILENAME} 后重跑本命令（--dry-run 可先预演）"
            )
        return package, manifest_path

    def _manifest_path(self, target: str) -> Path:
        candidate = Path(target).expanduser()
        if candidate.is_dir():
            return self._manifest_path_in_dir(candidate)
        if candidate.is_file():
            return candidate
        installed = v2_manifest_path(target)
        if installed is None:
            raise CommandError(
                f"既不是已存在的目录/文件，也不是已安装的插件 app：{target}\n"
                f"  下一步：传入包含 {MANIFEST_FILENAME} 的包目录，或先完成装包；"
                "环境诊断用 python manage.py doctor --plugin <id>"
            )
        return installed

    def _manifest_path_in_dir(self, candidate: Path) -> Path:
        package_file = candidate / MANIFEST_FILENAME
        if package_file.is_file():
            return package_file
        nested = sorted(candidate.glob(f"*/{MANIFEST_FILENAME}"))
        if len(nested) == 1:
            return nested[0]
        if len(nested) > 1:
            names = "、".join(item.parent.name for item in nested)
            raise CommandError(
                f"目录下存在多个 {MANIFEST_FILENAME}：{candidate}（候选：{names}）\n"
                f"  下一步：传入包含 {MANIFEST_FILENAME} 的包目录"
            )
        raise CommandError(
            f"目录下没有 {MANIFEST_FILENAME}：{candidate}\n"
            f"  下一步：传入包根或包目录（字段见 docs/guide/plugin-development.md）"
        )

    def _install_step(self, manifest: PackageManifest, manifest_path: Path) -> None:
        root = self._package_root(manifest, manifest_path)
        cmd = install_command(root)
        command_text = " ".join(cmd)
        if self.options["no_install"]:
            self._record("install", "skipped", f"--no-install：跳过可编辑安装（{command_text}）")
            return
        if self.options["dry_run"]:
            self._record("install", "preview", f"将执行：{command_text}")
            return
        self._say(f"[install] {command_text}")
        code, output = _run_install(cmd)
        if code != 0:
            raise CommandError(
                f"安装失败（退出码 {code}）：{command_text}\n{self._tail(output)}\n"
                f"  下一步：手工执行 `{command_text}` 查看完整输出并修复依赖/网络问题后重跑"
            )
        self._record("install", "done", f"已可编辑安装：{root}")

    def _enable_step(self, manifest: PackageManifest) -> bool:
        apps = self._apps(manifest)
        if self.options["no_enable"]:
            self._record("enable", "skipped", f"--no-enable：跳过 XADMIN_APPS 注册（{', '.join(apps) or '无 apps'}）")
            return False
        if not apps:
            self._record("enable", "skipped", "清单未声明 apps，无可注册的 app label")
            return False

        config_path = find_config()
        if config_path is None:
            raise CommandError(
                f"未找到 config.yml（{Path(settings.PROJECT_DIR)}）\n"
                "  下一步：cp config_example.yml config.yml，再重跑本命令"
            )
        if self.options["dry_run"]:
            self._record("enable", "preview", f"将把 {', '.join(apps)} 写入 {config_path} 的 XADMIN_APPS")
            return False
        try:
            added = register_apps(config_path, apps)
        except ConfigRegistrationError as exc:
            raise CommandError(
                f"写入 {config_path.name} 失败：{exc}\n"
                f"  下一步：手工把 {', '.join(apps)} 加入 {config_path.name} 的 XADMIN_APPS 后重跑"
            ) from exc
        if not added:
            self._record("enable", "skipped", f"{', '.join(apps)} 已在 {config_path.name} 的 XADMIN_APPS 中，跳过")
            return False
        self._record("enable", "done", f"已写入 {config_path.name}：+{', '.join(added)}")
        return True

    def _migrate_step(self, manifest: PackageManifest) -> None:
        apps = self._apps(manifest)
        if not apps:
            self._record("migrate", "skipped", "清单未声明 apps，无需迁移")
            return
        if self.options["skip_migrate"]:
            self._record("migrate", "skipped", "--skip-migrate：跳过迁移")
            return
        if self.options["dry_run"]:
            self._record("migrate", "preview", f"将执行：python manage.py migrate {' / '.join(apps)}")
            return
        migrated: list[str] = []
        skipped: list[str] = []
        for app in apps:
            if app_has_no_migrations(app):
                skipped.append(app)
                continue
            try:
                self._call_command("migrate", app, interactive=False)
            except CommandError as exc:
                raise CommandError(
                    f"迁移失败（{app}）：{exc}\n  下一步：python manage.py migrate {app} 后按报错修复迁移文件"
                ) from exc
            migrated.append(app)
        if migrated:
            detail = f"已迁移：{', '.join(migrated)}"
            if skipped:
                detail += f"（无自有迁移跳过：{', '.join(skipped)}）"
            self._record("migrate", "done", detail)
        else:
            self._record("migrate", "skipped", f"无自有迁移，已跳过：{', '.join(skipped)}")

    def _seed_step(self) -> None:
        if self.options["skip_seeds"]:
            self._record("seeds", "skipped", "--skip-seeds：跳过种子与权限点扫描")
            return
        if self.options["dry_run"]:
            self._record(
                "seeds", "preview", "将执行：python manage.py load_init_json → sync_menu_permissions --dry-run"
            )
            return
        try:
            self._call_command("load_init_json")
        except CommandError as exc:
            raise CommandError(
                f"种子装载失败：{exc}\n  下一步：python manage.py load_init_json --check 查看 0 error 的结构问题"
            ) from exc
        try:
            gaps = permission_gap_count()
        except Exception as exc:  # noqa: BLE001 权限缺口扫描失败转为警告，不中断安装流程
            self._record(
                "seeds",
                "warn",
                f"权限点缺口扫描失败：{exc}\n  下一步：python manage.py sync_menu_permissions --dry-run 查看明细",
            )
            return
        if gaps:
            self._record(
                "seeds",
                "warn",
                f"种子已入库，但权限点仍有 {gaps} 条缺口（非超管将 403）\n"
                "  下一步：python manage.py sync_menu_permissions --update-seed && "
                "python manage.py load_init_json（复灌种子）",
            )
            return
        self._record("seeds", "done", "已执行 load_init_json；权限点缺口 0 条")

    def _doctor_step(self, manifest: PackageManifest) -> None:
        if self.options["dry_run"]:
            self._record("selfcheck", "preview", f"将执行：python manage.py doctor --plugin {manifest.id}")
            return
        try:
            self._call_command("doctor", "--plugin", manifest.id)
        except TypeError as exc:
            self._record(
                "selfcheck",
                "warn",
                f"当前 doctor 未支持 --plugin（{exc}）\n  下一步：python manage.py doctor（全量自检）",
            )
            return
        except SystemExit as exc:
            self._record(
                "selfcheck",
                "warn",
                f"doctor 报告失败项（退出码 {exc.code}，明细见上方）\n  下一步：按 doctor 的提示修复后重跑 doctor",
            )
            return
        self._record("selfcheck", "done", f"doctor --plugin {manifest.id} 通过")

    def _footer(self, manifest: PackageManifest, config_changed: bool) -> None:
        apps = self._apps(manifest)
        self._say("")
        if self.pending_restart:
            self._say(
                self.style.WARNING(
                    f"尚未完成（pending-restart）：app {', '.join(self.pending_apps)} 尚未进入当前进程 INSTALLED_APPS。"
                    "请重启宿主进程后重跑本命令。"
                )
            )
        hint = restart_hint()
        if config_changed:
            self._say(f"重启进程使路由 / 迁移 / 种子生效：\n  {hint}")
        elif not self.options["dry_run"]:
            self._say(f"若已改动插件代码，重启进程生效：\n  {hint}")
        if not self.options["dry_run"]:
            for line in notice_lines(self.modules_notice):
                self._say(self.style.WARNING(line))
            self._say(UV_SYNC_NOTICE)
        labels = ", ".join(apps) or "（清单未声明 apps）"
        self._say(f"回滚：从 config.yml 的 XADMIN_APPS 移除 {labels}，再重启进程。")
        if apps:
            self._say(
                f"      插件自有表与数据默认保留；确需清理：python manage.py migrate {apps[0]} zero"
                "（不可逆，先备份数据）"
            )
        else:
            self._say("      插件自有表与数据默认保留。")
        warned = self.pending_restart or any(step["status"] in {"warn", "failed"} for step in self.steps)
        if warned:
            self._say(self.style.WARNING("流程完成（有警告，见上方）"))
        else:
            self._say(self.style.SUCCESS("流程完成"))

    # ------------------------------------------------------------------ 输出

    def _say(self, message: str) -> None:
        target = self.stderr if self.json_mode else self.stdout
        target.write(message)

    def _record(self, step: str, status: str, detail: str) -> None:
        self.steps.append({"step": step, "status": status, "detail": detail})
        label = f"[{step}] {detail}"
        if status == "done":
            self._say(self.style.SUCCESS(label))
        elif status == "warn":
            self._say(self.style.WARNING(label))
        elif status == "failed":
            self.failed = True
            self._say(self.style.ERROR(label))
        else:
            self._say(label)

    def _emit_json(self, manifest: PackageManifest) -> None:
        payload = {
            "plugin": {
                "id": manifest.id,
                "name": manifest.name,
                "version": manifest.version,
                "apps": self.apps_of(manifest),
            },
            "host_version": str(settings.VERSION),
            "dry_run": bool(self.options["dry_run"]),
            "steps": self.steps,
            "problems": self.problems,
            "ok": not self.failed,
            "pending_restart": self.pending_restart,
            "pending_apps": self.pending_apps,
            "modules_notice": self.modules_notice,
            "disabled_modules": [item["id"] for item in (self.modules_notice or {}).get("disabled", [])],
        }
        self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))

    def emit_command_error(self, exc: CommandError) -> None:
        """``--json`` 下命令失败也输出标准 JSON 载荷（``ok:false`` + ``error`` / ``problems``）。"""

        payload = install_error_payload(
            str(exc),
            steps=self.steps,
            pending_restart=self.pending_restart,
            pending_apps=self.pending_apps,
            modules_notice=self.modules_notice,
        )
        self._say(self.style.ERROR(str(exc)))
        self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))

    # ------------------------------------------------------------------ 小工具

    @staticmethod
    def apps_of(manifest: PackageManifest) -> list[str]:
        return [str(app) for app in manifest.backend.apps]

    def _apps(self, manifest: PackageManifest) -> list[str]:
        return self.apps_of(manifest)

    @staticmethod
    def _package_root(manifest: PackageManifest, manifest_path: Path) -> Path:
        """可编辑安装的工程根：优先含 pyproject.toml 的目录（兼容清单在包目录的布局）。"""

        manifest_dir = Path(manifest.root or manifest_path.parent)
        for candidate in (manifest_dir, manifest_dir.parent):
            if (candidate / "pyproject.toml").is_file():
                return candidate
        return manifest_dir

    @staticmethod
    def _tail(output: str) -> str:
        lines = [line for line in output.splitlines() if line.strip()]
        return "\n".join(lines[-OUTPUT_TAIL:])


def run_package_install_command(options: dict[str, Any], stdout: Any, stderr: Any, style: Any = None) -> int:
    """``xadmin package install`` 入口：返回退出码；``--json`` 下失败也输出 JSON 载荷。"""

    runner = PackageInstallRunner(options, stdout, stderr, style=style)
    try:
        return runner.run()
    except CommandError as exc:
        if not runner.json_mode:
            raise
        runner.emit_command_error(exc)
        return 1
