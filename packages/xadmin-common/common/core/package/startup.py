#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""启动期自检：已安装 app 与包入口点的 v2 ``xadmin.json`` 清单校验。

- 默认（宽松）：坏清单只返回并记录告警，不阻断宿主启动——插件坏了不该让
  宿主 ``manage.py`` 全线不可用；诊断入口是 ``manage.py doctor --plugin <id>``；
- ``XADMIN_PLUGIN_STRICT=1``：存在错误即抛 ``ImproperlyConfigured``（交付验收
  / CI 里把「插件与宿主不兼容」变成启动失败）。

发现口径与包注册表一致：已安装 app 目录内 ``xadmin.json`` + ``xadmin.packages``
entry points（按真实路径去重，坏入口点告警跳过）；不扫描官方包补全。
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Iterator
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from common.utils import get_logger

from .manifest import (
    MANIFEST_FILENAME,
    PACKAGE_ENTRY_POINT_GROUP,
    PackageManifestError,
    host_version,
    load_package_manifest,
    validate_package_manifest,
)

logger = get_logger(__name__)

#: 严格模式开关：置 1 / true / yes / on 时坏清单 fail-fast（默认只告警）
STRICT_ENV = "XADMIN_PLUGIN_STRICT"
_TRUE_VALUES = {"1", "true", "yes", "on"}
#: v1 清单文件名（6.0 起不再参与发现，仅用于给出可操作的迁移告警）
LEGACY_MANIFEST_FILENAME = "plugin.json"
#: v1 清单迁移告警码
LEGACY_MANIFEST_CODE = "XADM-PKG-LEGACY-V1"


def legacy_v1_manifest_notice(directory: Path) -> dict[str, str] | None:
    """目录里仅有 v1 ``plugin.json`` 且缺少 v2 ``xadmin.json`` 时返回结构化迁移告警。"""

    legacy = directory / LEGACY_MANIFEST_FILENAME
    current = directory / MANIFEST_FILENAME
    if current.is_file() or not legacy.is_file():
        return None
    migrate_command = (
        f"python manage.py xadmin package migrate-plugin {shlex.quote(str(legacy))} "
        f"--output {shlex.quote(str(current))}"
    )
    validate_command = f"python manage.py xadmin package validate {shlex.quote(str(current))}"
    message = (
        f"[{LEGACY_MANIFEST_CODE}] 检测到 v1 清单 {legacy} 但同目录缺少 {MANIFEST_FILENAME}："
        f"6.0 起不再发现 v1 plugin.json（该插件不会被加载）。"
        f"请执行 `{migrate_command}` 生成 v2 清单，"
        f"再用 `{validate_command}` 校验并重启；完整说明见 CHANGELOG 升级注意。"
    )
    return {
        "code": LEGACY_MANIFEST_CODE,
        "path": str(legacy),
        "manifest_path": str(current),
        "migrate_command": migrate_command,
        "validate_command": validate_command,
        "message": message,
    }


def legacy_v1_manifest_warning(directory: Path) -> str | None:
    """仅存在 v1 ``plugin.json`` 时返回可操作告警文本；否则返回 ``None``。"""

    notice = legacy_v1_manifest_notice(directory)
    return notice["message"] if notice is not None else None


def _installed_manifest_files() -> Iterator[tuple[str, Path]]:
    from django.apps import apps as django_apps

    for config in django_apps.get_app_configs():
        directory = getattr(config, "path", None)
        if not directory:
            continue
        candidate = Path(str(directory)) / MANIFEST_FILENAME
        if candidate.is_file():
            label = str(getattr(config, "label", "") or getattr(config, "name", "") or directory)
            yield label, candidate


def _entry_point_manifests(failures: list[str] | None = None) -> Iterator[tuple[str, Path]]:
    from importlib.metadata import entry_points

    for entry_point in entry_points(group=PACKAGE_ENTRY_POINT_GROUP):
        name = str(getattr(entry_point, "name", "") or "")
        try:
            provider = entry_point.load()
            value = provider() if callable(provider) else provider
        except Exception as exc:  # noqa: BLE001 单个第三方入口点异常隔离，记录为加载失败不拖垮启动自检
            logger.warning("包入口点 %s（%s）加载失败，已跳过：%s", name or entry_point, PACKAGE_ENTRY_POINT_GROUP, exc)
            if failures is not None:
                failures.append(
                    f"包入口点 {name or entry_point}（{PACKAGE_ENTRY_POINT_GROUP}）加载失败：[XADM-PKG-101] {exc}"
                )
            continue
        if not isinstance(value, (str, os.PathLike)):
            continue
        candidate = Path(value)
        if candidate.is_file():
            yield name, candidate


def iter_startup_manifest_files(failures: list[str] | None = None) -> Iterator[tuple[str, Path]]:
    """启动期自检的清单清单：已安装 app 优先，其次包入口点，按真实路径去重。"""

    seen: set[Path] = set()
    for label, path in (*_installed_manifest_files(), *_entry_point_manifests(failures)):
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        yield label, path


def _strict_enabled() -> bool:
    return os.environ.get(STRICT_ENV, "").strip().lower() in _TRUE_VALUES


def _sdk_backend_version() -> str:
    from common.plugin_sdk import PLUGIN_SDK_VERSION

    return PLUGIN_SDK_VERSION


def validate_installed_packages() -> list[str]:
    """启动期校验可发现 v2 清单，返回告警清单（已写日志）。"""

    warnings: list[str] = []
    current = host_version()
    if not current:
        warnings.append("宿主未提供 settings.VERSION：跳过插件清单的 host 版本校验")
    errors: list[str] = []
    sdk = _sdk_backend_version()
    entry_failures: list[str] = []
    for label, path in iter_startup_manifest_files(entry_failures):
        try:
            manifest = load_package_manifest(path)
        except PackageManifestError as exc:
            errors.append(f"包 {label}（{path}）：[{exc.code}] {exc}")
            continue
        problems = validate_package_manifest(manifest, host_version=current, sdk_backend_version=sdk)
        errors.extend(f"包 {manifest.id}：{problem.code} {problem.message}" for problem in problems)
    errors.extend(entry_failures)
    warnings.extend(_legacy_v1_manifest_warnings())
    if errors and _strict_enabled():
        raise ImproperlyConfigured(f"插件清单校验失败（{STRICT_ENV}=1 严格模式）：\n  - " + "\n  - ".join(errors))
    for problem in [*errors, *warnings]:
        logger.warning(problem)
    return [*errors, *warnings]


def _legacy_v1_manifest_warnings() -> list[str]:
    """扫描已安装 app 目录：仅有 v1 ``plugin.json`` 的包给出迁移告警，不静默消失。"""

    from django.apps import apps as django_apps

    notices: list[str] = []
    for config in django_apps.get_app_configs():
        directory = getattr(config, "path", None)
        if not directory:
            continue
        warning = legacy_v1_manifest_warning(Path(str(directory)))
        if warning:
            notices.append(warning)
    return notices
