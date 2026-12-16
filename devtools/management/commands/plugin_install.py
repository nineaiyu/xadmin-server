#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件一键安装（plugin_install）：校验 → 安装 → 注册 → 迁移 → 种子 → 自检。

定位：把二开插件的手工五步（见 docs/guide/plugin-development.md 的「快速开始」）
收敛为一条幂等命令，每步失败都给下一步该敲的命令，不吞异常：

1. **校验**：读 ``xadmin.json``（v2，``common.core.package``）或 ``plugin.json``（v1，
   ``common.core.plugin_manifest``）并做宿主兼容校验（解析 / 校验实现由内核包提供，
   本命令不复刻清单解析）；错误逐条打印并非零退出。
2. **安装**：``uv pip install -e <插件根>``（无 uv 时退回 ``<python> -m pip``）；``--no-install`` 跳过。
3. **注册**：把清单的 ``apps`` 幂等写入宿主 ``config.yml`` 的 ``XADMIN_APPS``
   （实现见 ``devtools/services/config_registration.py``）；``--no-enable`` 跳过。
4. **迁移**：逐个 app 执行 ``migrate <app>``。
5. **种子**：``load_init_json`` 入库后跑 ``sync_menu_permissions --dry-run`` 报缺口。
6. **自检**：``doctor --plugin <id>``（旧宿主未支持该参数时退回提示全量 doctor）。
7. **收尾**：打印重启命令与回滚指引。

``--dry-run`` 只打印计划：不写 config、不装包、不迁移、不写库。

用法：
    python manage.py plugin_install /path/to/my-plugin
    python manage.py plugin_install my_plugin --dry-run
    python manage.py plugin_install /path/to/my-plugin --no-install --skip-seeds --json
"""

import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from common.core.package import (
    MANIFEST_FILENAME as PACKAGE_MANIFEST_FILENAME,
)
from common.core.package import (
    PackageManifestError,
    load_package_manifest,
    v2_manifest_path,
    v2_to_plugin_manifest,
    validate_package_manifest,
)
from common.core.plugin_manifest import (
    MANIFEST_FILENAME,
    PluginManifest,
    PluginManifestError,
    load_manifest,
    plugin_manifest_path,
    validate_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION
from devtools.services.config_registration import ConfigRegistrationError, register_apps

CONFIG_NAMES = ("config.yml", "config.yaml")
# 权限点扫描输出形如「缺口 3 条 → 计划新增 3 个」（system/management/commands/sync_menu_permissions.py）
GAP_RE = re.compile(r"缺口\s*(\d+)\s*条")
OUTPUT_TAIL = 20
RESTART_HINT = "docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy"


def install_command(root: Path) -> list[str]:
    """可编辑安装命令（uv 优先；无 uv 退回当前解释器的 pip）。"""

    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "-e", str(root)]
    return [sys.executable, "-m", "pip", "install", "-e", str(root)]


def _run_install(cmd: list[str]) -> tuple[int, str]:
    """执行安装命令，返回 (退出码, 合并输出)。"""

    result = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=None)
    return result.returncode, f"{result.stdout}\n{result.stderr}"


def _find_config() -> Path | None:
    """宿主用户配置（config.yml 优先于 config.yaml；缺失返回 None）。"""

    root = Path(settings.PROJECT_DIR)
    for name in CONFIG_NAMES:
        candidate = root / name
        if candidate.is_file():
            return candidate
    return None


class Command(BaseCommand):
    help = "Install a plugin in one step: manifest check, editable install, XADMIN_APPS registration, migrate, seeds, doctor"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("target", help="插件根目录（含 plugin.json）或已安装的 app label")
        parser.add_argument("--no-install", action="store_true", help="跳过可编辑安装（包已装好时）")
        parser.add_argument("--dry-run", action="store_true", help="只打印计划：不写 config / 不装包 / 不迁移 / 不写库")
        parser.add_argument("--skip-migrate", action="store_true", help="跳过 migrate <app>")
        parser.add_argument("--skip-seeds", action="store_true", help="跳过 load_init_json 与权限点缺口扫描")
        parser.add_argument("--no-enable", action="store_true", help="不改 config.yml 的 XADMIN_APPS（只装包）")
        parser.add_argument("--json", action="store_true", dest="json_output", help="以 JSON 输出各步结果（机器可读）")

    # ------------------------------------------------------------------ 入口

    def handle(self, *args: Any, **options: Any) -> None:
        self.stderr.write(
            "[deprecated] 请改用 python manage.py xadmin <group> <action>（本命令为兼容别名，后续版本移除）"
        )
        self._json_mode = bool(options["json_output"])
        self._steps: list[dict[str, str]] = []
        self._failed = False

        manifest, manifest_path = self._prepare_manifest(options["target"])
        self._say(self.style.MIGRATE_HEADING(f"[plugin_install] {manifest.id} {manifest.version}"))
        self._say(f"  清单：{manifest_path}")
        self._say(f"  宿主：{settings.VERSION}（config.yml 的 XADMIN_APPS）")

        self._install_step(manifest, manifest_path, options)
        config_changed = self._enable_step(manifest, options)
        self._migrate_step(manifest, options)
        self._seed_step(manifest, options)
        self._doctor_step(manifest, options)
        self._footer(manifest, options, config_changed)
        if self._json_mode:
            self._emit_json(manifest, options)
        if self._failed:
            raise SystemExit(1)

    # ------------------------------------------------------------------ 各步

    def _prepare_manifest(self, target: str) -> tuple[PluginManifest, Path]:
        """解析并校验清单；校验错误逐条打印后非零退出。"""

        manifest_path = self._manifest_path(target)
        if manifest_path.name == PACKAGE_MANIFEST_FILENAME:
            return self._prepare_package_manifest(manifest_path)
        try:
            manifest = load_manifest(manifest_path)
        except (OSError, PluginManifestError) as exc:
            raise CommandError(
                f"读取插件清单失败：{manifest_path}\n  原因：{exc}\n"
                f"  下一步：修正 {MANIFEST_FILENAME}（必填字段见 docs/guide/plugin-development.md）后重跑"
            ) from exc

        errors = validate_manifest(manifest, str(settings.VERSION))
        for error in errors:
            self._say(self.style.ERROR(f"  ! {error}"))
        if errors:
            raise CommandError(
                f"插件清单校验未通过（{len(errors)} 条）：{manifest_path}\n"
                f"  下一步：按上方逐条修正 {MANIFEST_FILENAME} 后重跑本命令（--dry-run 可先预演）"
            )
        return manifest, manifest_path

    def _prepare_package_manifest(self, manifest_path: Path) -> tuple[PluginManifest, Path]:
        """读取并校验 v2 ``xadmin.json``，再适配为现有流程消费的清单视图。"""

        try:
            package = load_package_manifest(manifest_path)
        except PackageManifestError as exc:
            self._say(self.style.ERROR(f"  ! [{exc.code}] {exc}"))
            raise CommandError(
                f"读取插件清单失败：{manifest_path}\n  原因：[{exc.code}] {exc}\n"
                f"  下一步：修正 {PACKAGE_MANIFEST_FILENAME}（schemaVersion 2 清单）后重跑"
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
                f"插件清单校验未通过（{len(problems)} 条，问题码：{codes}）：{manifest_path}\n"
                f"  下一步：按上方逐条修正 {PACKAGE_MANIFEST_FILENAME} 后重跑本命令（--dry-run 可先预演）"
            )
        return v2_to_plugin_manifest(package), manifest_path

    def _manifest_path(self, target: str) -> Path:
        """target 是目录/清单文件则直接用，否则按已安装 app label 定位清单。"""

        candidate = Path(target).expanduser()
        if candidate.is_dir():
            return self._manifest_path_in_dir(candidate)
        if candidate.is_file():
            return candidate
        installed = v2_manifest_path(target) or plugin_manifest_path(target)
        if installed is None:
            raise CommandError(
                f"既不是已存在的目录/文件，也不是已安装的插件 app：{target}\n"
                "  下一步：传入插件根目录（含 plugin.json），或先完成装包；"
                "环境诊断用 python manage.py doctor --plugin <id>"
            )
        return installed

    def _manifest_path_in_dir(self, candidate: Path) -> Path:
        """目录内定位清单：``xadmin.json`` 优先（含唯一一层嵌套），其次 ``plugin.json``。"""

        package_file = candidate / PACKAGE_MANIFEST_FILENAME
        if package_file.is_file():
            return package_file
        nested_package = sorted(candidate.glob(f"*/{PACKAGE_MANIFEST_FILENAME}"))
        if len(nested_package) == 1:
            return nested_package[0]
        manifest_file = candidate / MANIFEST_FILENAME
        if manifest_file.is_file():
            return manifest_file
        # 同时兼容「清单在包目录、pyproject 在插件根」的生成布局：
        # 根目录下唯一一层子包的 plugin.json 视为该插件的清单。
        nested = sorted(candidate.glob(f"*/{MANIFEST_FILENAME}"))
        if len(nested) == 1:
            return nested[0]
        if len(nested_package) > 1:
            names = "、".join(item.parent.name for item in nested_package)
            raise CommandError(
                f"目录下存在多个 {PACKAGE_MANIFEST_FILENAME}：{candidate}（候选：{names}）\n"
                f"  下一步：传入包含 {PACKAGE_MANIFEST_FILENAME} 的包目录"
            )
        hint = "或传入包含 plugin.json 的包目录" if len(nested) > 1 else ""
        raise CommandError(
            f"目录下没有 {MANIFEST_FILENAME}：{candidate}\n"
            f"  下一步：传入插件根或包目录{hint}（字段见 docs/guide/plugin-development.md）"
        )

    def _install_step(self, manifest: PluginManifest, manifest_path: Path, options: dict[str, Any]) -> None:
        root = self._plugin_root(manifest, manifest_path)
        cmd = install_command(root)
        command_text = " ".join(cmd)
        if options["no_install"]:
            self._record("install", "skipped", f"--no-install：跳过可编辑安装（{command_text}）")
            return
        if options["dry_run"]:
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

    def _enable_step(self, manifest: PluginManifest, options: dict[str, Any]) -> bool:
        """写入 XADMIN_APPS；返回本次是否实际改动了配置。"""

        apps = self._apps(manifest)
        if options["no_enable"]:
            self._record("enable", "skipped", f"--no-enable：跳过 XADMIN_APPS 注册（{', '.join(apps) or '无 apps'}）")
            return False
        if not apps:
            self._record("enable", "skipped", "清单未声明 apps，无可注册的 app label")
            return False

        config_path = _find_config()
        if config_path is None:
            raise CommandError(
                f"未找到 config.yml（{Path(settings.PROJECT_DIR)}）\n"
                "  下一步：cp config_example.yml config.yml，再重跑本命令"
            )
        if options["dry_run"]:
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

    def _migrate_step(self, manifest: PluginManifest, options: dict[str, Any]) -> None:
        apps = self._apps(manifest)
        if not apps:
            self._record("migrate", "skipped", "清单未声明 apps，无需迁移")
            return
        if options["skip_migrate"]:
            self._record("migrate", "skipped", "--skip-migrate：跳过迁移")
            return
        if options["dry_run"]:
            self._record("migrate", "preview", f"将执行：python manage.py migrate {' / '.join(apps)}")
            return
        for app in apps:
            try:
                call_command("migrate", app, interactive=False)
            except CommandError as exc:
                raise CommandError(
                    f"迁移失败（{app}）：{exc}\n  下一步：python manage.py migrate {app} 后按报错修复迁移文件"
                ) from exc
        self._record("migrate", "done", f"已迁移：{', '.join(apps)}")

    def _seed_step(self, manifest: PluginManifest, options: dict[str, Any]) -> None:
        if options["skip_seeds"]:
            self._record("seeds", "skipped", "--skip-seeds：跳过种子与权限点扫描")
            return
        if options["dry_run"]:
            self._record(
                "seeds", "preview", "将执行：python manage.py load_init_json → sync_menu_permissions --dry-run"
            )
            return
        try:
            call_command("load_init_json")
        except CommandError as exc:
            raise CommandError(
                f"种子装载失败：{exc}\n  下一步：python manage.py load_init_json --check 查看 0 error 的结构问题"
            ) from exc
        buffer = io.StringIO()
        call_command("sync_menu_permissions", "--dry-run", stdout=buffer)
        gaps = self._gap_count(buffer.getvalue())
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

    def _doctor_step(self, manifest: PluginManifest, options: dict[str, Any]) -> None:
        if options["dry_run"]:
            self._record("selfcheck", "preview", f"将执行：python manage.py doctor --plugin {manifest.id}")
            return
        try:
            call_command("doctor", "--plugin", manifest.id)
        except TypeError as exc:
            # 旧宿主 doctor 还没有 --plugin：退回全量自检（不阻断安装结果）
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

    def _footer(self, manifest: PluginManifest, options: dict[str, Any], config_changed: bool) -> None:
        apps = self._apps(manifest)
        self._say("")
        if config_changed:
            self._say(f"重启进程使路由 / 迁移 / 种子生效：\n  {RESTART_HINT}")
        elif not options["dry_run"]:
            self._say(f"若已改动插件代码，重启进程生效：\n  {RESTART_HINT}")
        labels = ", ".join(apps) or "（清单未声明 apps）"
        self._say(f"回滚：从 config.yml 的 XADMIN_APPS 移除 {labels}，再重启进程。")
        if apps:
            self._say(
                f"      插件自有表与数据默认保留；确需清理：python manage.py migrate {apps[0]} zero"
                "（不可逆，先备份数据）"
            )
        else:
            self._say("      插件自有表与数据默认保留。")
        warned = any(step["status"] in {"warn", "failed"} for step in self._steps)
        if warned:
            self._say(self.style.WARNING("流程完成（有警告，见上方）"))
        else:
            self._say(self.style.SUCCESS("流程完成"))

    # ------------------------------------------------------------------ 输出

    def _say(self, message: str) -> None:
        """人类可读输出：``--json`` 时走 stderr，保证 stdout 只有 JSON。"""

        target = self.stderr if self._json_mode else self.stdout
        target.write(message)

    def _record(self, step: str, status: str, detail: str) -> None:
        self._steps.append({"step": step, "status": status, "detail": detail})
        label = f"[{step}] {detail}"
        if status == "done":
            self._say(self.style.SUCCESS(label))
        elif status == "warn":
            self._say(self.style.WARNING(label))
        elif status == "failed":
            self._failed = True
            self._say(self.style.ERROR(label))
        else:
            self._say(label)

    def _emit_json(self, manifest: PluginManifest, options: dict[str, Any]) -> None:
        payload = {
            "plugin": {
                "id": manifest.id,
                "name": manifest.name,
                "version": manifest.version,
                "apps": self._apps(manifest),
            },
            "host_version": str(settings.VERSION),
            "dry_run": bool(options["dry_run"]),
            "steps": self._steps,
            "ok": not self._failed,
        }
        self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))

    # ------------------------------------------------------------------ 小工具

    @staticmethod
    def _apps(manifest: PluginManifest) -> list[str]:
        return [str(app) for app in manifest.apps]

    @staticmethod
    def _plugin_root(manifest: PluginManifest, manifest_path: Path) -> Path:
        """可编辑安装的工程根：优先含 pyproject.toml 的目录（兼容清单在包目录的布局）。"""

        manifest_dir = Path(manifest.root or manifest_path.parent)
        for candidate in (manifest_dir, manifest_dir.parent):
            if (candidate / "pyproject.toml").is_file():
                return candidate
        return manifest_dir

    @staticmethod
    def _gap_count(output: str) -> int:
        match = GAP_RE.search(output)
        return int(match.group(1)) if match else 0

    @staticmethod
    def _tail(output: str) -> str:
        lines = [line for line in output.splitlines() if line.strip()]
        return "\n".join(lines[-OUTPUT_TAIL:])
