#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件自检条目（doctor --plugin 消费；口径与 security_doctor / ops_doctor 同构）。

第三方插件的「装上了却不生效」有多条独立断点，逐条体检而不是只看清单：
1. 清单（``xadmin.json``，schemaVersion 2）：可解析、字段合法、``host`` 兼容当前宿主版本、
   ``sdk.backend`` 兼容后端 SDK、``contracts`` 合法、``frontend.extensions`` 是安全相对路径；
2. 应用可导入：``backend.apps`` 声明的包真的能 import（install 失败 / 名字写错的典型现场）；
3. 注册：app 已写入 ``settings.XADMIN_APPS``——否则路由 / WS / 周期任务 / 种子
   全部静默忽略（表现为「代码在、页面没有」）；
4. 迁移：插件自有表是否已 ``migrate``（未应用时接口 500，而不是 403）；
5. 种子：``seeds/manifest.json`` 是否就位（缺了菜单与权限点不入库，非超管恒 403）；
6. 前端：``src/extensions/<path>`` 是否存在（单仓检出 / 未检出前端仓只提示不失败）；
7. 契约：清单 ``contracts.provides`` 与 entry point / ready 注入声明一致。

严重度口径：清单 / 注册 / 迁移 / 可导入为失败项（插件不可用），种子 / 前端 /
契约差异为告警项（插件仍可用，只是缺配套）。
"""

import os
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from django.conf import settings

from common.contracts import ENTRY_POINT_GROUP
from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifest,
    PackageManifestError,
    host_version,
    load_package_manifest,
    v2_manifest_path,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION
from system.utils.platform.report_marks import FAIL, PASS, WARN


def report_plugin(report: Any, plugin_id: str) -> None:
    """按插件 id（或 app label）逐项体检，经 ``report`` 输出 PASS/WARN/FAIL 行。"""
    target = plugin_id.strip()
    _report_xadmin_apps_importable(report, target)
    path = v2_manifest_path(target)
    if path is None:
        report(
            FAIL,
            "插件清单",
            f"未找到 {target} 的 {MANIFEST_FILENAME}（清单须与插件 apps.py 同级，且插件包可导入）",
            f"在插件包根目录新增 {MANIFEST_FILENAME}；若插件尚未安装，先 "
            f"`python manage.py xadmin package install <插件目录>`（或 `uv pip install -e <插件目录>`）",
        )
        return
    try:
        package = load_package_manifest(path)
    except PackageManifestError as exc:
        report(
            FAIL,
            "插件清单",
            f"无法解析：[{exc.code}] {exc}",
            f"修正 {path} 的 JSON 语法与必填字段（schemaVersion / id / name / version）",
        )
        return
    report(PASS, "插件清单", f"{package.name} {package.version}（{path}）")
    _report_fields(report, package)
    _report_execution_isolation(report, package)
    _report_apps(report, package)
    _report_registration(report, package)
    _report_migrations(report, package)
    _report_seeds(report, package)
    _report_frontend(report, package)
    _report_contracts(report, package)


def _report_fields(report: Any, package: PackageManifest) -> None:
    current = host_version()
    if not current:
        report(WARN, "插件版本", "宿主未提供 settings.VERSION：跳过 host 版本区间比对")
    problems = validate_package_manifest(
        package,
        host_version=current,
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    if problems:
        detail = "；".join(f"[{problem.code}] {problem.message}" for problem in problems)
        report(FAIL, "插件清单字段", detail, "按提示修正 xadmin.json 后重启进程（严格模式会直接拒绝启动）")
        return
    report(
        PASS,
        "插件清单字段",
        f"id / apps / version / host 合法（host {package.host or '未声明'}，宿主 {current or '未知'}）",
    )


def _report_execution_isolation(report: Any, package: PackageManifest) -> None:
    """严格模式 + 第三方 subprocess 运行时插件的隔离前提阻断项（PM-41部署形态）."""
    sandbox = getattr(package, "sandbox", None)
    mode = str(getattr(sandbox, "mode", "inprocess") or "inprocess")
    if mode != "subprocess":
        return
    try:
        from common.core.package.trust import TrustLevel, default_trust_resolver

        if default_trust_resolver().resolve(package) is TrustLevel.BUILTIN:
            return
    except Exception:  # noqa: BLE001 信任解析失败按第三方保守处理
        pass
    try:
        from devtools.contracts import runtime_strict_security_enabled

        strict = bool(runtime_strict_security_enabled())
    except Exception:  # noqa: BLE001 安全开关读取失败按非严格处理，不阻断损坏环境下的其他检查
        strict = False
    if not strict:
        return
    try:
        from common.core.plugin.lifecycle_worker_env import worker_isolation_status

        status = worker_isolation_status()
    except Exception as exc:  # noqa: BLE001 隔离探测失败按未生效处理
        status = {"effective": "none", "probe_error": str(exc)}
    effective = str(status.get("effective") or "none")
    package_id = str(getattr(package, "id", "") or "<unknown>")
    if effective != "none":
        report(
            PASS,
            "插件隔离前提",
            f"严格模式下第三方 subprocess 插件 {package_id} 的 worker 隔离已实测生效（effective={effective}）",
        )
        return
    probe_error = str(status.get("probe_error") or "").strip()
    suffix = f"（探测原因：{probe_error}）" if probe_error else ""
    report(
        FAIL,
        "插件隔离前提",
        (
            f"严格模式已开启，第三方 subprocess 插件 {package_id} 需要实测生效的 OS 隔离，"
            f"但当前 worker 隔离 effective=none{suffix}；严格模式下该插件会被拒绝加载"
        ),
        (
            "按环境已知事实任选满足前提："
            "（1）宿主机/容器允许非特权 user namespace（Ubuntu 24.04 检查 / 调整 "
            "kernel.apparmor_restrict_unprivileged_userns、kernel.unprivileged_userns_clone 等，"
            "修改后复测 bwrap）；"
            "（2）配置经实测生效的隔离 wrapper（XADMIN_PLUGIN_WORKER_WRAPPER）；"
            f"（3）管理员逐包执行 `xadmin package inprocess-opt-in {package_id}` 走 inprocess（隔离更弱，不推荐作为默认）；"
            "不要以 --privileged 或关闭 XADMIN_PLUGIN_STRICT_SECURITY 作为默认方案；"
            f"处理后可运行 `python manage.py doctor --plugin {package_id}` 复检"
        ),
    )


def _report_xadmin_apps_importable(report: Any, target: str) -> None:
    """``XADMIN_APPS`` 中的 app 无法导入（可编辑安装被 uv sync 卸载等）时给出恢复路径。"""

    entries = [str(item).strip() for item in (getattr(settings, "XADMIN_APPS", None) or []) if str(item).strip()]
    missing = [entry for entry in entries if not _importable(entry.split(".", 1)[0])]
    if not missing:
        return
    for entry in missing:
        label = entry.split(".", 1)[0]
        id_hint = target if target and (label == target or entry == target) else label
        report(
            FAIL,
            "插件应用可导入",
            f"XADMIN_APPS 中的 app 无法导入：{entry}（可编辑安装缺失或已被 uv sync 卸载）",
            (
                f"重跑 `python manage.py xadmin package install <插件目录>` 或 `uv pip install -e <插件目录>`；"
                f"不再需要该插件则 `python manage.py xadmin package remove {id_hint} --confirm {id_hint}`"
            ),
        )


def _report_apps(report: Any, package: PackageManifest) -> None:
    apps = tuple(package.backend.apps)
    missing = [app for app in apps if not _importable(app)]
    if missing:
        report(
            FAIL,
            "插件应用",
            f"app 无法导入：{'、'.join(missing)}",
            "确认插件已安装（重跑 `python manage.py xadmin package install <插件目录>` 或 "
            "`uv pip install -e <插件目录>`）且 xadmin.json 的 backend.apps 与包名一致；"
            "不再需要则 `python manage.py xadmin package remove <id> --confirm <id>`",
        )
        return
    report(PASS, "插件应用", f"{len(apps)} 个 app 可导入（{'、'.join(apps)}）")


def _report_registration(report: Any, package: PackageManifest) -> None:
    apps = tuple(package.backend.apps)
    registered = {str(item).split(".", 1)[0] for item in (getattr(settings, "XADMIN_APPS", None) or [])}
    from django.apps import apps as django_apps

    registered.update(str(getattr(config, "label", "") or "") for config in django_apps.get_app_configs())
    missing = [app for app in apps if app.split(".", 1)[0] not in registered]
    if missing:
        report(
            FAIL,
            "插件注册",
            f"未写入 settings.XADMIN_APPS：{'、'.join(missing)}（路由 / WS / 周期任务 / 种子会被静默忽略）",
            f"config.yml 的 XADMIN_APPS 追加 {' '.join(missing)}，然后重启进程",
        )
        return
    report(PASS, "插件注册", f"已注册进 XADMIN_APPS / INSTALLED_APPS（{'、'.join(apps)}）")


def _report_migrations(report: Any, package: PackageManifest) -> None:
    try:
        from django.db import connection
        from django.db.migrations.recorder import MigrationRecorder

        applied = set(MigrationRecorder(connection).applied_migrations())
    except Exception as exc:  # noqa: BLE001 自检：数据库不可用时由数据库自检项报告
        report(WARN, "插件迁移", f"无法读取迁移记录（跳过）：{exc}")
        return
    checked: list[str] = []
    unapplied: list[str] = []
    for app in package.backend.apps:
        directory = _module_dir(app)
        if directory is None or not (directory / "migrations").is_dir():
            continue
        checked.append(app)
        if not any(label == app for label, _name in applied):
            unapplied.append(app)
    if unapplied:
        report(
            FAIL,
            "插件迁移",
            f"迁移未应用：{'、'.join(unapplied)}（插件自有表不存在，接口会 500）",
            f"python manage.py migrate {' '.join(unapplied)}",
        )
    elif checked:
        report(PASS, "插件迁移", f"{len(checked)} 个 app 的迁移已应用（{'、'.join(checked)}）")
    else:
        report(PASS, "插件迁移", "插件未提供迁移目录（无需迁移）")


def _report_seeds(report: Any, package: PackageManifest) -> None:
    paths = tuple(package.seeds) or ("seeds",)
    seeds = package.root / paths[0]
    if not seeds.is_dir():
        if paths == ("seeds",):
            detail = "插件未提供 seeds/ 目录（其菜单与权限点不会入库，非超管看不到入口）"
        else:
            detail = f"未找到声明的种子目录：{'、'.join(paths)}（其菜单与权限点不会入库，非超管看不到入口）"
        report(
            WARN,
            "插件种子",
            detail,
            "按应用层种子约定新增 seeds/manifest.json + menu.json + menumeta.json",
        )
        return
    missing = [path for path in paths if not (package.root / path / "manifest.json").is_file()]
    if missing:
        report(
            WARN,
            "插件种子",
            f"{missing[0]}/ 缺少 manifest.json（装载时该层会被跳过）",
            "补齐 seeds/manifest.json（声明 version / app / files）",
        )
        return
    report(PASS, "插件种子", f"{paths[0]}/manifest.json 就位（{seeds}）")


def _report_frontend(report: Any, package: PackageManifest) -> None:
    extensions = package.frontend.extensions
    if not extensions:
        report(PASS, "插件前端", "未声明前端扩展（跳过）")
        return
    client = _client_dir()
    if client is None:
        report(
            WARN,
            "插件前端",
            f"未检出前端仓库（xadmin-client），跳过 src/extensions/{extensions} 检查",
            "设置环境变量 XADMIN_CLIENT_DIR 指向前端仓库根目录后重跑",
        )
        return
    relative = f"src/extensions/{extensions}"
    if (client / relative).exists():
        report(PASS, "插件前端", f"{relative} 已就位")
    else:
        report(
            WARN,
            "插件前端",
            f"前端扩展目录不存在：{client / relative}",
            f"把页面放到 {relative}/（约定见 docs/guide/plugin-development.md 的前端配套章节）",
        )


def _report_contracts(report: Any, package: PackageManifest) -> None:
    declared = {ref.name for ref in package.contracts.provides}
    exposed = _exposed_contracts(package)
    if not declared and not exposed:
        report(PASS, "插件契约", "未声明契约提供方（跳过）")
        return
    only_manifest = sorted(declared - exposed)
    only_provided = sorted(exposed - declared)
    if not only_manifest and not only_provided:
        report(PASS, "插件契约", f"{len(declared)} 个契约已提供（{'、'.join(sorted(declared))}）")
        return
    details: list[str] = []
    if only_manifest:
        details.append(f"清单声明但未检测到提供方（entry point 或 ready 注入）：{'、'.join(only_manifest)}")
    if only_provided:
        details.append(f"已提供但清单未登记：{'、'.join(only_provided)}")
    report(
        WARN,
        "插件契约",
        "；".join(details),
        f'pyproject.toml 的 [project.entry-points."{ENTRY_POINT_GROUP}"]、AppConfig.ready() 注入'
        "与 xadmin.json 的 contracts.provides 保持一致",
    )


# ------------------------------------------------------------------ 辅助


def _importable(module: str) -> bool:
    try:
        return find_spec(module) is not None
    except (ImportError, ValueError):  # 非法模块名 / 父包不可导入
        return False


def _module_dir(module: str) -> Path | None:
    try:
        spec = find_spec(module)
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    locations = list(spec.submodule_search_locations or ())
    if locations:
        return Path(locations[0])
    return Path(spec.origin).parent if spec.origin else None


def _client_dir() -> Path | None:
    """前端仓库根目录：``XADMIN_CLIENT_DIR`` 优先，其次与后端同级的 ``xadmin-client``。"""
    candidates = []
    configured = os.environ.get("XADMIN_CLIENT_DIR", "").strip()
    if configured:
        candidates.append(Path(configured))
    candidates.append(Path(settings.BASE_DIR).parent / "xadmin-client")
    for candidate in candidates:
        if (candidate / "src" / "extensions").is_dir():
            return candidate
    return None


def _exposed_contracts(package: PackageManifest) -> set[str]:
    """该插件已提供的契约名：entry point 声明 + 当前进程 ``AppConfig.ready()`` 注入覆盖。

    两条注入路径按契约拆分（同一契约不可双路径），只看 entry point 会把 ready() 注入
    判成「清单写了、宿主没提供」——按提供方模块归属把已生效覆盖一并计入。
    """
    from importlib.metadata import entry_points

    from common.contracts import _CONTRACT_PROVIDERS, injected_contracts

    app_labels = tuple(package.backend.apps)
    if not app_labels:
        return set()
    prefixes = tuple(f"{app}." for app in app_labels)
    exposed = {
        point.name
        for point in entry_points(group=ENTRY_POINT_GROUP)
        if str(getattr(point, "value", "")).startswith(prefixes)
    }
    for name, (provider_module, _reason) in _CONTRACT_PROVIDERS.items():
        if provider_module in app_labels or provider_module.startswith(prefixes):
            exposed.add(name)
    for name, provider in injected_contracts().items():
        module = getattr(provider, "__module__", "") or ""
        if module in app_labels or module.startswith(prefixes):
            exposed.add(name)
    return exposed
