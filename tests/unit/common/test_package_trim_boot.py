# -*- coding: utf-8 -*-
"""摘包启动守护：官方可摘包被 ``PACKAGE_DISABLE`` 摘除后，宿主必须仍可启动。

探针 ``tests/package_trim_probe.py`` 在子进程里把启动链跑一遍（settings → django.setup →
路由 / asgi → 模块与包校验 → 契约入口点 → check → 迁移漂移），这里按官方清单参数化：

1. 不摘包（baseline）全绿，且装配条数与 ``build_installed_apps`` 一致（清单读取与参数化来源良构）；
2. 逐个摘除每个可单摘的 optional 官方包全绿，且该包确实离开了 ``INSTALLED_APPS``；被默认装配包
   ``requires`` 依赖的 optional 包（如 approval ← dataset）单摘须在装配期 fail-fast，连同依赖方
   闭包一起摘除则全绿；
3. 全部 optional 包一起摘除全绿；
4. 非法名单（摘除非 optional 装配的包）在 settings 导入期 fail-fast，后续阶段不再执行。

用例不加 slow 标记：随全量 pytest 进 CI。子进程继承当前环境（数据库 / Redis 连接参数由
CI 或 compose.test.yml 注入）；探针只读不写，摘除生效与否由配置系统负责，探针与用例都不手工
过滤 ``INSTALLED_APPS``。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PROBE_MODULE = "tests.package_trim_probe"
PROBE_TIMEOUT = 300
#: optional 装配的清单取值（官方包可被 PACKAGE_DISABLE 摘除的前提）
OPTIONAL_ASSEMBLY = "optional"
#: 探针阶段（顺序即执行顺序）；缺阶段或任一阶段失败都算启动失败
PROBE_PHASES = (
    "settings",
    "django.setup",
    "urlconf",
    "asgi",
    "module.validate_deployment_config",
    "package.validate_installed_packages",
    "contracts.entry_points",
    "check",
    "makemigrations --check --dry-run",
)
#: 非法名单样本：当前为非 optional 装配、不可摘除的内核官方包
NON_OPTIONAL_PACKAGE = "system"


def _official_packages() -> dict[str, str]:
    """仓库官方清单：包 id → 装配语义。"""

    from common.core.package.assembly import load_official_packages

    return {package.id: package.backend.assembly for package in load_official_packages(REPO_ROOT)}


def _optional_package_ids() -> list[str]:
    return sorted(package_id for package_id, assembly in _official_packages().items() if assembly == OPTIONAL_ASSEMBLY)


def _requires_map() -> dict[str, tuple[str, ...]]:
    """仓库官方清单：包 id → ``requires``。"""

    from common.core.package.assembly import load_official_packages

    return {package.id: tuple(package.requires) for package in load_official_packages(REPO_ROOT)}


def _default_assembled_ids() -> set[str]:
    """默认（不摘包、无 demo）会装配的官方包：``core`` 与 ``optional`` 同段。"""

    from common.core.package.assembly import ASSEMBLY_CORE, load_official_packages

    return {
        package.id
        for package in load_official_packages(REPO_ROOT)
        if package.backend.assembly in (ASSEMBLY_CORE, OPTIONAL_ASSEMBLY)
    }


def _blocking_dependents(package_id: str) -> tuple[str, ...]:
    """默认装配下 ``requires`` 依赖 package_id 的其余包：单摘它会被装配期 fail-fast 拒绝。"""

    requires = _requires_map()
    return tuple(
        sorted(other for other in _default_assembled_ids() if other != package_id and package_id in requires[other])
    )


def _disable_closure(package_id: str) -> tuple[str, ...]:
    """摘除 package_id 及其默认装配下的 ``requires`` 依赖方闭包（如 approval → dataset）。"""

    requires = _requires_map()
    assembled = _default_assembled_ids()
    pending, closure = [package_id], set()
    while pending:
        current = pending.pop()
        if current in closure:
            continue
        closure.add(current)
        pending.extend(p for p in assembled if p != current and current in requires[p] and p not in closure)
    return tuple(sorted(closure))


#: 参数化来源（收集期读取官方清单）：可单摘的 / 被默认装配包 requires 依赖、必须连同依赖方一起摘的
OPTIONAL_PACKAGES = _optional_package_ids()
SINGLE_REMOVABLE_PACKAGES = [package_id for package_id in OPTIONAL_PACKAGES if not _blocking_dependents(package_id)]
REQUIRES_COUPLED_PACKAGES = [package_id for package_id in OPTIONAL_PACKAGES if _blocking_dependents(package_id)]


def _tail(text: str | None, limit: int = 2000) -> str:
    return (text or "")[-limit:]


def _run_probe(package_disable: str | None) -> dict[str, Any]:
    """在子进程里跑探针并解析其唯一一行 JSON；解析不了直接判失败并附子进程输出尾部。"""

    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "tests.settings_real",
        "XADMIN_TEST_XADMIN_APPS": "",
        "XADMIN_PROCESS_ROLE": "cli",
    }
    if package_disable is None:
        env.pop("PACKAGE_DISABLE", None)
    else:
        env["PACKAGE_DISABLE"] = package_disable
    try:
        proc = subprocess.run(
            [sys.executable, "-m", PROBE_MODULE, package_disable or "baseline"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            cwd=REPO_ROOT,
            env=env,
            timeout=PROBE_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"探针超时（{PROBE_TIMEOUT}s）：PACKAGE_DISABLE={package_disable!r}\n{_tail(exc.stderr)}")
    stdout, stderr = proc.stdout, proc.stderr
    context = f"PACKAGE_DISABLE={package_disable!r} 退出码={proc.returncode}\n--- stdout 尾部 ---\n{_tail(stdout)}\n--- stderr 尾部 ---\n{_tail(stderr)}"
    lines = [line for line in stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        pytest.fail(f"探针应只向 stdout 输出一行 JSON，实际 {len(lines)} 行：\n{context}")
    try:
        return json.loads(lines[0])
    except ValueError:
        pytest.fail(f"探针 stdout 不是合法 JSON：\n{context}")


def _assert_all_phases_ok(result: dict[str, Any], package_disable: str | None) -> None:
    phases = result.get("phases")
    assert isinstance(phases, dict), f"探针缺少 phases：{_tail(json.dumps(result, ensure_ascii=False))}"
    assert list(phases) == list(PROBE_PHASES), (
        f"探针阶段与约定不一致：PACKAGE_DISABLE={package_disable!r}\n{json.dumps(phases, ensure_ascii=False)}"
    )
    failed = {name: detail for name, detail in phases.items() if not detail.get("ok")}
    assert result.get("ok") is True and not failed, (
        f"摘包后启动失败：PACKAGE_DISABLE={package_disable!r}\n{json.dumps(failed, ensure_ascii=False, indent=2)}"
    )


@pytest.fixture(scope="module")
def baseline() -> dict[str, Any]:
    """不摘包的启动结果（模块内共享，供摘除用例对照装配条数）。"""

    return _run_probe(None)


def test_baseline_boots(baseline: dict[str, Any]) -> None:
    assert baseline.get("removed") == []
    _assert_all_phases_ok(baseline, None)


def test_baseline_assembly_matches_build_installed_apps(baseline: dict[str, Any]) -> None:
    """清单读取与参数化来源良构：探针的装配条数 = 无 demo、不摘包时 ``build_installed_apps`` 的结果长度。"""

    from server.settings.apps import build_installed_apps

    assert baseline.get("installed") == len(build_installed_apps([]))


def test_optional_source_is_well_formed() -> None:
    """参数化来源只认官方清单里的 optional 装配，且样本包确实不可摘。"""

    packages = _official_packages()
    assert packages, "官方清单读取为空"
    assert all(package_id in packages for package_id in OPTIONAL_PACKAGES)
    assert packages.get(NON_OPTIONAL_PACKAGE, OPTIONAL_ASSEMBLY) != OPTIONAL_ASSEMBLY, (
        f"非法名单样本 {NON_OPTIONAL_PACKAGE!r} 已改为 optional 装配，需更换样本"
    )


@pytest.mark.parametrize("package_id", SINGLE_REMOVABLE_PACKAGES)
def test_single_optional_package_removed_boots(baseline: dict[str, Any], package_id: str) -> None:
    result = _run_probe(package_id)
    _assert_all_phases_ok(result, package_id)
    assert result.get("removed") == [package_id]
    assert isinstance(result.get("installed"), int) and result["installed"] < baseline["installed"], (
        f"{package_id} 的 AppConfig 仍留在 INSTALLED_APPS，摘除未生效：installed={result.get('installed')} "
        f"baseline={baseline['installed']}"
    )


@pytest.mark.parametrize("package_id", REQUIRES_COUPLED_PACKAGES)
def test_requires_coupled_package_alone_fails_fast(package_id: str) -> None:
    """被默认装配包 ``requires`` 依赖的 optional 包：单摘会在装配期 fail-fast（提示依赖方）。"""

    blockers = _blocking_dependents(package_id)
    result = _run_probe(package_id)
    phases = result.get("phases") or {}
    assert result.get("ok") is False
    settings_phase = phases.get("settings") or {}
    assert settings_phase.get("ok") is False
    error = str(settings_phase.get("error"))
    assert "PACKAGE_DISABLE" in error and "requires" in error and blockers[0] in error, settings_phase
    assert phases.get("django.setup") == {"ok": False, "error": "skipped: settings failed"}


@pytest.mark.parametrize("package_id", REQUIRES_COUPLED_PACKAGES)
def test_requires_coupled_closure_removed_together_boots(baseline: dict[str, Any], package_id: str) -> None:
    """连同 ``requires`` 依赖方闭包一起摘除（如 approval + dataset）则正常启动。"""

    closure = _disable_closure(package_id)
    package_disable = ",".join(closure)
    result = _run_probe(package_disable)
    _assert_all_phases_ok(result, package_disable)
    assert result.get("removed") == list(closure)
    assert isinstance(result.get("installed"), int) and result["installed"] < baseline["installed"]


@pytest.mark.skipif(not OPTIONAL_PACKAGES, reason="官方清单当前没有 optional 装配的包，无组合可演练")
def test_all_optional_packages_removed_boots(baseline: dict[str, Any]) -> None:
    package_disable = ",".join(OPTIONAL_PACKAGES)
    result = _run_probe(package_disable)
    _assert_all_phases_ok(result, package_disable)
    assert result.get("removed") == OPTIONAL_PACKAGES
    assert isinstance(result.get("installed"), int) and result["installed"] < baseline["installed"]


def test_non_optional_package_in_disable_list_fails_fast() -> None:
    """非法名单在 settings 导入期 fail-fast：不许带着非法摘除名单继续启动。"""

    result = _run_probe(NON_OPTIONAL_PACKAGE)
    phases = result.get("phases") or {}
    assert result.get("ok") is False
    settings_phase = phases.get("settings") or {}
    assert settings_phase.get("ok") is False
    assert "optional" in str(settings_phase.get("error")), settings_phase
    assert phases.get("django.setup") == {"ok": False, "error": "skipped: settings failed"}
