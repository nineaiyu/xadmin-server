#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""列表端点重复 SQL 门禁：同一归一化 SQL 在单次请求内重复出现即候选 N+1。

口径：

- 探针面：URLconf 中**无路径参数**的 GET 端点（ViewSet ``list`` action 优先，
  也含 ``search-fields`` / ``options`` 一类只读元数据 action）；带 pk 的详情、
  导出 / 下载 / 流式 / 导入 / 长任务端点按 action 名与路径子串跳过；
- 身份：库里已存在的超管（``is_superuser``），不依赖演示数据；无超管时
  ``--create-user`` 才会在（建议一次性的）库里构造一个；
- 观测：``CaptureQueriesContext`` 统计一次请求的 SQL，先预热一次避开冷缓存噪声，
  再按「字面量归一 → 同一文本重复次数」计数；框架语句（SAVEPOINT / 事务控制 /
  ``SET`` / ``pg_advisory*``）不计入；
- 只看重复：同一归一化 SQL 重复次数 ≥ ``--threshold``（缺省 2）即候选；命中即退出码 1；
- 探测失败（非 200 / 异常）单独归类输出，**不混进重复 SQL**，也不决定退出码；
  但若整轮**没有任何端点返回 200**（库连错 / 身份不对），退出码 2 防假绿；
- 只读：只发 GET，带最小分页参数 ``?page=1&size=<n>``，不触发生成 / 导出 / 任务；
- 豁免（``--baseline <json>``）：按「**端点 + 允许的最大重复次数**」登记已知常量型重复
  （``{"endpoint": ..., "max_repeat": N, "reason": ..., "sql_hint": 可选子串}``）——命中端点
  （给了 ``sql_hint`` 还要求归一化 SQL 含该子串）后该端点允许 ≤ ``max_repeat``，**超过仍报**；
  以整条归一化 SQL 文本为键在数据状态变化（WHERE / ORDER BY 文本漂移）时会失配，故不采用。

用法::

    # 对着开发栈 / 任意已配置的库跑（settings 缺省 server.settings，与 manage.py 一致）
    python scripts/check_query_counts.py --max-endpoints 40
    # 收窄 / 机械化：--only system --threshold 3 --json /tmp/qc.json

    # 宿主没有直连开发库时：用测试栈（PG 55433 / Redis 56379）建一次性测试库
    DJANGO_SETTINGS_MODULE=tests.settings_real uv run python scripts/check_query_counts.py \\
        --prepare-db --seed --create-user --max-endpoints 40

    # --list-endpoints 只打印发现的端点清单（发请求前收窄 --only / 评估覆盖面）
退出码：0 = 无超阈值重复；1 = 存在未豁免的重复 SQL；2 = 环境 / 参数不可用。
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))  # 允许以脚本方式直跑（import tests.settings_real 等）
sys.path.insert(0, str(SCRIPT_DIR))  # 同目录伴生模块（query_count_rules / sql_sampling_seeds）

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "server.settings")

import django  # noqa: E402

django.setup()

from django.db import OperationalError, connection  # noqa: E402
from django.test.utils import CaptureQueriesContext, setup_test_environment  # noqa: E402
from query_count_rules import (  # noqa: E402  判定规则见伴生模块：归一 / 框架语句 / 豁免基线
    BaselineEntry,
    allowed_repeat,
    count_repeats,
    is_infra_sql,  # noqa: F401  再导出：守护测试按本模块名取判定函数
    load_baseline,
    normalize_sql,  # noqa: F401  同上
    one_line,
)

DEFAULT_THRESHOLD = 2
DEFAULT_MAX_ENDPOINTS = 40
DEFAULT_PAGE_SIZE = 10

# 造成副作用 / 长耗时 / 非列表语义的 action 与路径片段：一律先跳过再探测
SKIP_ACTION_TOKENS = (
    "export",
    "download",
    "stream",
    "upload",
    "import",
    "backup",
    "restore",
    "dump",
    "sync",
    "execute",
    "trigger",
    "run_task",
    "generate",
)
SKIP_PATH_TOKENS = (
    "export",
    "download",
    "stream",
    "/openapi",
    "/api-docs",
    "/schema",
    "/health",
    "/metrics",
    "/flower",
)


@dataclass(frozen=True)
class Endpoint:
    """一个待探测的 GET 端点。"""

    path: str
    action: str
    view: str


@dataclass
class Measurement:
    """单个端点的探测结果（失败与重复分开存放）。"""

    endpoint: Endpoint
    status: int = 0
    queries: int = 0
    repeats: list[tuple[int, str]] = field(default_factory=list)
    error: str = ""


@dataclass(frozen=True)
class Finding:
    """一处超阈值的重复 SQL。"""

    endpoint: str
    action: str
    count: int
    sql: str
    exempt: bool
    allowed: int = 0


def is_skipped_action(action: str) -> bool:
    low = action.lower()
    return any(token in low for token in SKIP_ACTION_TOKENS)


def is_skipped_path(path: str) -> bool:
    low = path.lower()
    return any(token in low for token in SKIP_PATH_TOKENS)


def _static_path(prefix: str, pattern: object) -> str | None:
    """pattern 的静态路径文本；含动态段（``<int:pk>`` / 正则分组 / 可选段）返回 None。"""
    text = str(getattr(pattern, "pattern", pattern)).lstrip("^").rstrip("$")
    if any(char in text for char in "<([?|\\"):
        return None
    return prefix + text


def discover_endpoints(resolver: object = None) -> tuple[list[Endpoint], list[str]]:
    """遍历 URLconf，返回 ``(待探测端点, 跳过说明)``；只收无路径参数的 GET 端点。"""
    if resolver is None:
        from django.urls import get_resolver

        resolver = get_resolver()
    found: list[Endpoint] = []
    skipped: list[str] = []
    seen: set[str] = set()

    def walk(patterns: object, prefix: str) -> None:
        for pattern in patterns or []:
            path = _static_path(prefix, pattern)
            if path is None:
                continue
            children = getattr(pattern, "url_patterns", None)
            if children is not None:
                walk(children, path)
                continue
            callback = getattr(pattern, "callback", None)
            actions = getattr(callback, "actions", None) or {}
            action = actions.get("get")
            if not action:
                continue  # 非 ViewSet 路由（功能视图 / 文档页 / 健康检查）不扫描
            url = f"/{path}"
            if is_skipped_action(action) or is_skipped_path(url):
                skipped.append(f"{url} ({action})")
                continue
            if url in seen:
                continue
            seen.add(url)
            view_cls = getattr(callback, "cls", None)
            view = f"{view_cls.__module__}.{view_cls.__name__}" if view_cls is not None else ""
            found.append(Endpoint(url, action, view))

    walk(getattr(resolver, "url_patterns", []), "")
    found.sort(key=lambda e: (e.action != "list", e.path))
    skipped.sort()
    return found, skipped


def _failure_reason(response: object) -> str:
    """取响应体摘要（不含任何凭据）用于「探测失败」归类。"""
    data = getattr(response, "data", None)
    if data is not None:
        try:
            text = json.dumps(data, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(data)
    else:
        text = repr(getattr(response, "content", b""))
    return one_line(text)[:200]


def measure(client: object, endpoint: Endpoint, page_size: int = DEFAULT_PAGE_SIZE) -> Measurement:
    """单端点探测：先预热一次，再捕获一次请求的 SQL 并统计重复。"""
    result = Measurement(endpoint=endpoint)
    params = {"page": "1", "size": str(page_size)}
    try:
        warm = client.get(endpoint.path, params)
        result.status = warm.status_code
        if warm.status_code != 200:
            result.error = _failure_reason(warm)
            return result
        with CaptureQueriesContext(connection) as captured:
            response = client.get(endpoint.path, params)
    except Exception as exc:  # noqa: BLE001 单端点异常只记探测失败，不阻断整轮扫描
        result.status = 0
        result.error = f"{type(exc).__name__}: {exc}"[:200]
        return result
    result.status = response.status_code
    if response.status_code != 200:
        result.error = _failure_reason(response)
        return result
    result.queries = len(captured.captured_queries)
    result.repeats = count_repeats([q["sql"] for q in captured.captured_queries])
    return result


def collect_findings(measurements: list[Measurement], baseline: list[BaselineEntry]) -> list[Finding]:
    """把探测结果摊平成按次数降序的发现列表；命中基线且在允许次数内标记豁免。"""
    findings: list[Finding] = []
    for item in measurements:
        for count, sql in item.repeats:
            allowed = allowed_repeat(item.endpoint.path, sql, baseline)
            findings.append(
                Finding(
                    endpoint=item.endpoint.path,
                    action=item.endpoint.action,
                    count=count,
                    sql=sql,
                    exempt=count <= allowed,
                    allowed=allowed,
                )
            )
    findings.sort(key=lambda f: (-f.count, f.endpoint))
    return findings


def has_blocking(findings: list[Finding]) -> bool:
    """是否存在未豁免的重复（门禁用）。"""
    return any(not finding.exempt for finding in findings)


def unused_baseline_entries(findings: list[Finding], baseline: list[BaselineEntry]) -> list[BaselineEntry]:
    """本轮未命中的基线条目（该端点重复次数已降为 0 或未触发）：提示复核，不阻断。"""
    used = {finding.endpoint for finding in findings if finding.exempt}
    return [entry for entry in baseline if entry.endpoint not in used]


def _resolve_superuser(create: bool) -> object | None:
    from django.contrib.auth import get_user_model

    user_model = get_user_model()
    user = user_model.objects.filter(is_superuser=True, is_active=True).order_by("pk").first()
    if user is not None or not create:
        return user
    return user_model.objects.create_superuser(
        username="query-count-guard",
        email="query-count-guard@example.com",
        password=secrets.token_urlsafe(24),
    )


def _prepare_database(seed: bool) -> None:
    """在测试栈上建（复用）一次性测试库；--seed 补代表量数据（不碰开发库）。

    ``keepdb`` 复跑时先清表再播种：否则上一轮残留的角色 / 菜单会撞唯一约束，
    ``--prepare-db --seed`` 就不具备幂等性（与 ``sql_sampling.py`` 同口径）。
    """
    from django.core.cache import cache

    connection.creation.create_test_db(verbosity=0, keepdb=True)
    cache.clear()
    if seed:
        from sql_sampling_seeds import reset_tables  # 同目录伴生模块
        from sql_sampling_seeds import seed as seed_samples

        reset_tables()
        print(f"种子：{seed_samples()}")


def _render_report(
    measurements: list[Measurement],
    findings: list[Finding],
    failures: list[Measurement],
    skipped: list[str],
    threshold: int,
    elapsed: float,
) -> None:
    blocking = [finding for finding in findings if not finding.exempt]
    print(f"\n重复项（同一归一化 SQL 次数 ≥ {threshold}，按次数 × 端点降序）：")
    if not findings:
        print("  （无）")
    for finding in findings:
        mark = f"豁免≤{finding.allowed}" if finding.exempt else "候选"
        print(f"  ×{finding.count:<3} [{mark}] {finding.endpoint} ({finding.action})")
        print(f"        {finding.sql[:220]}")
    print(f"\n探测失败（{len(failures)}，不计入重复 SQL）：")
    for item in failures[:20]:
        print(f"  [{item.status or 'ERR'}] {item.endpoint.path}: {item.error}")
    if len(failures) > 20:
        print(f"  …… 另有 {len(failures) - 20} 个")
    print(
        f"\n汇总：扫描 {len(measurements)} 个端点，重复 {len(blocking)} 处（豁免 "
        f"{len(findings) - len(blocking)}），探测失败 {len(failures)}，跳过 {len(skipped)}，耗时 {elapsed:.1f}s"
    )
    if blocking:
        print("结论：存在重复 SQL（疑似 N+1），按上面端点定位取数路径。")
    else:
        print("结论：未见超阈值重复 SQL。")


def _build_payload(
    args: argparse.Namespace,
    endpoints: list[Endpoint],
    measurements: list[Measurement],
    findings: list[Finding],
    failures: list[Measurement],
    skipped: list[str],
    elapsed: float,
) -> dict:
    return {
        "settings": os.environ.get("DJANGO_SETTINGS_MODULE", ""),
        "database": connection.settings_dict.get("NAME", ""),
        "threshold": args.threshold,
        "page_size": args.page_size,
        "elapsed_seconds": round(elapsed, 2),
        "endpoints_discovered": len(endpoints),
        "endpoints_scanned": len(measurements),
        "skipped": skipped,
        "findings": [
            {
                "endpoint": finding.endpoint,
                "action": finding.action,
                "count": finding.count,
                "allowed": finding.allowed,
                "sql": finding.sql,
                "exempt": finding.exempt,
            }
            for finding in findings
        ],
        "probe_failures": [
            {"endpoint": item.endpoint.path, "action": item.endpoint.action, "status": item.status, "error": item.error}
            for item in failures
        ],
        "measurements": [
            {
                "endpoint": item.endpoint.path,
                "action": item.endpoint.action,
                "status": item.status,
                "queries": item.queries,
                "max_repeat": item.repeats[0][0] if item.repeats else 0,
            }
            for item in measurements
        ],
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="列表端点重复 SQL 门禁（本地 / 夜间档，需真库）")
    parser.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD, help="同一 SQL 重复次数阈值（缺省 2）")
    parser.add_argument("--max-endpoints", type=int, default=DEFAULT_MAX_ENDPOINTS, help="单轮最多探测端点数")
    parser.add_argument("--only", default="", help="只扫描路径含该子串的端点（可多次用逗号分隔）")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE, help="探测用分页大小（缺省 10）")
    parser.add_argument("--list-only", action="store_true", help="只扫描 list action，跳过元数据类 GET action")
    parser.add_argument("--json", default="", help="结果写入该 JSON 路径")
    parser.add_argument("--baseline", default="", help="豁免基线 JSON 路径（缺省无豁免）")
    parser.add_argument("--create-user", action="store_true", help="库里无超管时构造一个（仅建议一次性库）")
    parser.add_argument("--prepare-db", action="store_true", help="建（复用）测试库，配合 tests.settings_real 使用")
    parser.add_argument("--seed", action="store_true", help="配合 --prepare-db 播代表量数据")
    parser.add_argument("--list-endpoints", action="store_true", help="只打印发现的端点清单后退出")
    args = parser.parse_args(argv)
    if args.threshold < 2:
        parser.error("--threshold 至少为 2（重复 1 次不构成重复）")
    if args.seed and not args.prepare_db:
        parser.error("--seed 必须与 --prepare-db 一起使用")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    started = time.monotonic()
    setup_test_environment()  # ALLOWED_HOSTS += testserver（与 pytest-django 同款注入）
    if args.prepare_db:
        _prepare_database(seed=args.seed)

    endpoints, skipped = discover_endpoints()
    only_tokens = [token.strip() for token in args.only.split(",") if token.strip()]
    if only_tokens:
        endpoints = [e for e in endpoints if any(token in e.path for token in only_tokens)]
    if args.list_only:
        endpoints = [e for e in endpoints if e.action == "list"]
    if args.list_endpoints:
        print(f"发现 {len(endpoints)} 个端点（跳过 {len(skipped)}）：")
        for endpoint in endpoints:
            print(f"  {endpoint.path}  ({endpoint.action})")
        for note in skipped:
            print(f"  [skip] {note}")
        return 0

    baseline: list[BaselineEntry] = []
    if args.baseline:
        baseline = load_baseline(Path(args.baseline))

    try:
        user = _resolve_superuser(create=args.create_user)
    except OperationalError as exc:
        print(f"[error] 数据库不可达：{exc}\n  起库后重试，或用 tests.settings_real + --prepare-db 走测试栈")
        return 2
    if user is None:
        print("[error] 库里没有可用的超管：先 load_init_json / seed_demo_all，或用 --create-user（一次性库）")
        return 2

    from rest_framework.test import APIClient

    client = APIClient(HTTP_USER_AGENT="query-count-guard")
    client.force_authenticate(user=user)

    scanned = endpoints[: max(args.max_endpoints, 0)]
    print("== 重复 SQL 扫描 ==")
    print(
        f"设定：{os.environ.get('DJANGO_SETTINGS_MODULE', '')}  库：{connection.settings_dict.get('NAME', '')}  "
        f"超管：{getattr(user, 'username', '?')}  端点：{len(scanned)}/{len(endpoints)}  阈值：≥{args.threshold}"
    )

    measurements: list[Measurement] = []
    for endpoint in scanned:
        item = measure(client, endpoint, page_size=args.page_size)
        measurements.append(item)
        if item.error:
            print(f"  [失败] {endpoint.path} ({endpoint.action}) status={item.status} {item.error[:120]}")
        else:
            top = item.repeats[0][0] if item.repeats else 0
            print(f"  [ ok ] {endpoint.path} ({endpoint.action}) sql={item.queries} max_repeat={top}")

    findings = collect_findings(measurements, baseline)
    failures = [item for item in measurements if item.error]
    elapsed = time.monotonic() - started
    _render_report(measurements, findings, failures, skipped, args.threshold, elapsed)
    unused = unused_baseline_entries(findings, baseline)
    if unused:
        print(f"基线条目未命中 {len(unused)} 条（该端点重复次数已降为 0 或未触发，可复核后删除）：")
        for entry in unused[:10]:
            print(f"  - {entry.endpoint}（允许 ≤{entry.max_repeat}）")

    if args.json:
        payload = _build_payload(args, endpoints, measurements, findings, failures, skipped, elapsed)
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON 已写入 {args.json}")

    if not any(item.status == 200 for item in measurements):
        print("[error] 没有任何端点返回 200：库 / 身份 / 参数不可用，本结果不可当绿")
        return 2
    return 1 if has_blocking(findings) else 0


if __name__ == "__main__":
    sys.exit(main())
