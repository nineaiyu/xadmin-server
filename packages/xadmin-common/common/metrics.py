#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Prometheus 指标采集（默认开启，端点令牌门控）。

设计取舍：
- 默认开启（``METRICS_ENABLED=true``，转正默认见守护测试）：端点仍要求
  ``METRICS_TOKEN``（空 = 拒访），未配令牌时不会泄露指标数据；
  显式关闭时中间件不挂载、端点返回 404；
- 依赖 ``prometheus-client`` 缺失时降级为 no-op，不影响服务启动与请求链路；
- 采集失败静默跳过：指标是旁路能力，任何异常都不得影响主流程。
"""

from collections.abc import Callable
from typing import Any

from common.settings_contract import kernel_setting
from common.utils import get_logger

logger = get_logger(__name__)

try:  # 依赖缺失时保持可用（降级为 no-op）
    from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

    _DEP_AVAILABLE = True
except Exception:  # noqa: BLE001 - 缺失依赖不应阻断启动
    _DEP_AVAILABLE = False

_REQUESTS = None
_DURATION = None
_TASKS = None
_TASK_DURATION = None
_CACHE_REQUESTS = None

if _DEP_AVAILABLE:
    _REQUESTS = Counter(
        "xadmin_http_requests_total",
        "HTTP 请求总数",
        ["method", "view", "status"],
    )
    _DURATION = Histogram(
        "xadmin_http_request_duration_seconds",
        "HTTP 请求耗时（秒）",
        ["method", "view"],
        buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
    )
    # 任务指标不注册进默认 registry：任务在 worker 进程执行，进程内计数器 web 的
    # /metrics 端点读不到（本地仅作单测/进程内观察用）。对外统一用 redis 跨进程
    # 聚合渲染（TASK_REDIS_KEY，见 record_task_result / _render_task_redis）。
    _TASKS = Counter(
        "xadmin_celery_tasks_total",
        "Celery 任务执行数（按任务名与终态）",
        ["task", "status"],
        registry=None,
    )
    _TASK_DURATION = Histogram(
        "xadmin_celery_task_duration_seconds",
        "Celery 任务耗时（秒）",
        ["task"],
        buckets=(0.1, 0.5, 1, 5, 30, 60, 300, 900, 3600),
        registry=None,
    )
    # 缓存命中率（观察项）：cache 用缓存名（{View}_{method} / 被装饰函数名）而非缓存键——
    # 键含用户/参数维度，基数不可控；进程内计数即可（缓存读写都在 web 进程）。
    _CACHE_REQUESTS = Counter(
        "xadmin_cache_requests_total",
        "缓存请求数（按缓存名与命中结果）",
        ["cache", "result"],
    )
    # 操作日志落库结果（审计旁路可观测）：写入在 web 进程，进程内计数即可被
    # /metrics 端点拉取；failed 标签即「审计链路静默丢失窗口」的告警数据源。
    _OLOG_WRITES = Counter(
        "xadmin_operation_log_writes_total",
        "操作日志落库结果（ok=落库成功 / failed=旁路失败被吞）",
        ["result"],
    )

# 任务指标跨进程聚合（redis hash："task|status" -> count，无 TTL）。
# worker 侧写入（record_task_result），web 端点渲染时附加（_render_task_redis）——
# SLO「任务成功率」的数据源（口径见 docs/ops/observability.md）。
TASK_REDIS_KEY = "xadmin:metrics:celery_tasks"
# 任务耗时 histogram 的跨进程聚合（redis hash："task|le:<bound>" / "task|count" / "task|sum"）
TASK_DURATION_REDIS_KEY = "xadmin:metrics:celery_task_durations"
# 耗时桶（与进程内 Histogram 一致；渲染按序输出，末尾补 "+Inf"=count）
_TASK_DURATION_BUCKETS = (0.1, 0.5, 1, 5, 30, 60, 300, 900, 3600)


def metrics_available() -> bool:
    """prometheus-client 是否可用（未安装时端点应返回 503 而非 500）。"""
    return _DEP_AVAILABLE


def record_http_request(method: str, view: str, status: int, duration: float) -> None:
    """记录一次 HTTP 请求；任何异常都不得影响主流程。"""
    if not _DEP_AVAILABLE:
        return
    assert _REQUESTS is not None and _DURATION is not None  # 依赖可用时已初始化
    try:
        view_name = view or "unknown"
        _REQUESTS.labels(method=method, view=view_name, status=str(status)).inc()
        _DURATION.labels(method=method, view=view_name).observe(duration)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"record http metrics failed: {e}")


def record_cache_request(cache_name: str, result: str) -> None:
    """记录一次缓存读取结果（hit / miss）；任何异常都不得影响主流程。

    标签只用缓存名（``{View}_{method}`` 或数据缓存被装饰函数名），**不得传缓存键**
    ——键含用户/参数维度，基数不可控。命中率 PromQL 见 docs/architecture/cache.md。
    """
    if not _DEP_AVAILABLE:
        return
    assert _CACHE_REQUESTS is not None  # 依赖可用时已初始化
    try:
        _CACHE_REQUESTS.labels(cache=cache_name or "unknown", result=result).inc()
    except Exception as e:  # noqa: BLE001
        logger.debug(f"record cache metrics failed: {e}")


def record_operation_log_write(result: str) -> None:
    """记录一次操作日志落库结果（ok / failed）；任何异常都不得影响主流程。

    操作日志是旁路能力（写入失败只告警不抛错，避免把响应打成 500）——旁路的
    代价必须可观测：failed 计数即审计链路「静默丢失窗口」的监控/告警数据源
    （告警口径见 docs/ops/observability.md）。
    """
    if not _DEP_AVAILABLE:
        return
    assert _OLOG_WRITES is not None  # 依赖可用时已初始化
    try:
        _OLOG_WRITES.labels(result=result or "unknown").inc()
    except Exception as e:  # noqa: BLE001
        logger.debug(f"record operation log metrics failed: {e}")


def record_task_result(task_name: str, status: str, duration: float | None = None) -> None:
    """记录一次 celery 任务终态与耗时（SLO：任务成功率 = SUCCESS / total）。

    信号接线见 common/celery/metrics.py；任何异常都不得影响任务执行。
    跨进程口径：进程内计数仅供本进程观察，另写 redis 聚合（TASK_REDIS_KEY）——
    worker 进程执行的任务由此可被 web 的 /metrics 端点拉取（SLO 数据源）。
    """
    if not _DEP_AVAILABLE:
        return
    assert _TASKS is not None and _TASK_DURATION is not None  # 依赖可用时已初始化
    name = task_name or "unknown"
    status_name = str(status or "UNKNOWN")
    try:
        _TASKS.labels(task=name, status=status_name).inc()
        if duration is not None:
            _TASK_DURATION.labels(task=name).observe(duration)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"record task metrics failed: {e}")
    _record_task_metrics_redis(name, status_name, duration)


def _record_task_metrics_redis(name: str, status_name: str, duration: float | None) -> None:
    """任务终态与耗时写入 redis 聚合（Prometheus histogram 语义：le >= duration 的桶 +1）。

    单次 pipeline 提交：历史实现逐项 hincrby（状态计数 1 次 + 最多 9 个耗时桶 +
    count/sum ≈ 12 次往返），高吞吐下是 worker 的 Redis 网络热点。
    """
    try:
        from django_redis import get_redis_connection

        conn = get_redis_connection("default")
        with conn.pipeline() as pipe:
            pipe.hincrby(TASK_REDIS_KEY, f"{name}|{status_name}", 1)
            if duration is not None:
                for bound in _TASK_DURATION_BUCKETS:
                    if duration <= bound:
                        pipe.hincrby(TASK_DURATION_REDIS_KEY, f"{name}|le:{bound}", 1)
                pipe.hincrby(TASK_DURATION_REDIS_KEY, f"{name}|count", 1)
                pipe.hincrbyfloat(TASK_DURATION_REDIS_KEY, f"{name}|sum", duration)
            pipe.execute()
    except Exception as e:  # noqa: BLE001 指标旁路：redis 不可用不影响任务执行
        logger.debug(f"record task metrics to redis failed: {e}")


def _escape_label(value: str) -> str:
    """Prometheus 文本 label 值转义（反斜杠 / 双引号 / 换行）。"""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _render_task_redis() -> bytes:
    """渲染 redis 聚合的 celery 任务指标（计数 + 耗时 histogram；无数据/redis 不可用返回空）。"""
    try:
        from django_redis import get_redis_connection

        conn = get_redis_connection("default")
        count_raw = conn.hgetall(TASK_REDIS_KEY)
        duration_raw = conn.hgetall(TASK_DURATION_REDIS_KEY)
    except Exception as e:  # noqa: BLE001 指标旁路：不影响端点其余指标
        logger.debug(f"render task metrics from redis failed: {e}")
        return b""
    lines = _render_task_counts(count_raw) + _render_task_durations(duration_raw)
    return ("\n".join(lines) + "\n").encode() if lines else b""


def _decode_text(value: Any) -> str:
    """原始连接（get_redis_connection）不做 decode，key/value 可能为 bytes。"""
    return value.decode() if isinstance(value, bytes) else str(value)


def _render_task_counts(raw: Any) -> list[Any]:
    if not raw:
        return []
    lines = [
        "# HELP xadmin_celery_tasks_total Celery 任务执行数（按任务名与终态，跨进程聚合）",
        "# TYPE xadmin_celery_tasks_total counter",
    ]
    for key, value in sorted(raw.items()):
        name, _, status = _decode_text(key).partition("|")
        if not name:
            continue
        try:
            count = int(value)
        except (TypeError, ValueError):
            continue
        lines.append(
            f'xadmin_celery_tasks_total{{task="{_escape_label(name)}",status="{_escape_label(status)}"}} {count}'
        )
    return lines


def _render_task_durations(raw: Any) -> list[Any]:
    """渲染耗时 histogram（累积桶 + sum/count；供任务 P95 计算）。"""
    if not raw:
        return []
    grouped: dict[str, Any] = {}
    for key, value in raw.items():
        name, _, field = _decode_text(key).partition("|")
        if not name:
            continue
        item = grouped.setdefault(name, {"buckets": {}, "count": 0, "sum": 0.0})
        try:
            if field.startswith("le:"):
                item["buckets"][field[3:]] = int(value)
            elif field == "count":
                item["count"] = int(value)
            elif field == "sum":
                item["sum"] = float(value)
        except (TypeError, ValueError):
            continue
    if not grouped:
        return []
    lines = [
        "# HELP xadmin_celery_task_duration_seconds Celery 任务耗时（秒，跨进程聚合）",
        "# TYPE xadmin_celery_task_duration_seconds histogram",
    ]
    for name in sorted(grouped):
        item = grouped[name]
        label = _escape_label(name)
        for bound in _TASK_DURATION_BUCKETS:
            # 零值桶也输出（Prometheus histogram 惯例：系列完整，histogram_quantile 直接可用）
            bucket_value = item["buckets"].get(f"{bound}", 0)
            lines.append(f'xadmin_celery_task_duration_seconds_bucket{{task="{label}",le="{bound}"}} {bucket_value}')
        lines.append(f'xadmin_celery_task_duration_seconds_bucket{{task="{label}",le="+Inf"}} {item["count"]}')
        lines.append(f'xadmin_celery_task_duration_seconds_sum{{task="{label}"}} {item["sum"]}')
        lines.append(f'xadmin_celery_task_duration_seconds_count{{task="{label}"}} {item["count"]}')
    return lines


#: 授权池缓存键（common/core/filter.py：``data_permission_grants_<版本>_<用户>_<部门>_<菜单>``）
GRANTS_CACHE_KEY_PATTERN = "*data_permission_grants_*"

#: 额外指标采集器（跨包登记出口：common 不反向依赖 devtools 等业务/插件包）
_METRICS_COLLECTORS: list[Callable[[], Any]] = []


def register_metrics_collector(collector: Callable[[], Any]) -> Callable[[], Any]:
    """登记额外 Prometheus 文本采集器（幂等；返回调用方传入的采集器）."""

    if collector not in _METRICS_COLLECTORS:
        _METRICS_COLLECTORS.append(collector)
    return collector


def reset_metrics_collectors() -> None:
    """清空额外采集器登记（测试隔离用）."""

    _METRICS_COLLECTORS.clear()


#: Celery 队列名（broker 内 list 键）：默认队列与重任务队列，
#: 与 worker 拉起参数同源（services/celery_default.py 的 "celery" / celery_heavy.py 的 "heavy"）
CELERY_QUEUE_NAMES = ("celery", "heavy")
#: kombu Redis 传输的优先级队列分隔符与档位（Redis.Channel.sep / priority_steps）
CELERY_PRIORITY_SEP = "\x06\x16"
CELERY_PRIORITY_STEPS = (3, 6, 9)


def _render_queue_depth() -> bytes:
    """队列积压（SLO「队列积压」的数据源）：broker 内待消费任务数。

    broker 与 cache 不是同一个 redis DB（CELERY_BROKER_CACHE_ID=3 vs DEFAULT_CACHE_ID=1），
    因此按 ``CELERY_BROKER_URL`` 直连取 ``LLEN``：短超时 + 用完即关（抓取周期 15-30s，
    连接成本可忽略）；redis 不可用/未配置时跳过并保持端点其余指标可用。
    """
    try:
        import redis

        url = str(kernel_setting("CELERY_BROKER_URL") or "")
        if not url:
            return b""
        client = redis.from_url(url, socket_connect_timeout=0.2, socket_timeout=0.5)
        try:
            # kombu 对 priority>0 使用独立 list 键（queue<sep><pri>）；只统计基础键会漏掉
            # 验证码/邮件等 priority=100 任务的积压
            depths = {}
            for name in CELERY_QUEUE_NAMES:
                keys = [name, *(f"{name}{CELERY_PRIORITY_SEP}{step}" for step in CELERY_PRIORITY_STEPS)]
                depths[name] = sum(int(client.llen(key)) for key in keys)
        finally:
            client.close()
    except Exception as e:  # noqa: BLE001 指标旁路：不影响端点其余指标
        logger.debug(f"render queue depth metrics failed: {e}")
        return b""
    lines = [
        "# HELP xadmin_celery_queue_length Celery 队列积压（broker 内待消费任务数）",
        "# TYPE xadmin_celery_queue_length gauge",
    ]
    lines.extend(f'xadmin_celery_queue_length{{queue="{name}"}} {depth}' for name, depth in depths.items())
    return ("\n".join(lines) + "\n").encode()


def _render_grants_cache() -> bytes:
    """授权池缓存存活键数（观察项）。

    键空间 = 用户 × 菜单（含部门维度），TTL 300s 兜底；本仓决策为「维持 + 监控」
    （不做键去 menu 维度、也不做版本分段淘汰，收敛预案见 docs/architecture/cache.md）：
    这里给出存活键数，供监控侧设阈值观察，超预期再评估收敛方案。
    SCAN 游标遍历（不用 KEYS，避免大 keyspace 阻塞）；redis 不可用返回空。
    """
    try:
        from django_redis import get_redis_connection

        conn = get_redis_connection("default")
        count = sum(1 for _ in conn.scan_iter(match=GRANTS_CACHE_KEY_PATTERN, count=1000))
    except Exception as e:  # noqa: BLE001 指标旁路：不影响端点其余指标
        logger.debug(f"render grants cache metrics failed: {e}")
        return b""
    lines = [
        "# HELP xadmin_authz_grants_cache_keys 授权池缓存存活键数（用户×菜单，TTL 300s）",
        "# TYPE xadmin_authz_grants_cache_keys gauge",
        f"xadmin_authz_grants_cache_keys {count}",
    ]
    return ("\n".join(lines) + "\n").encode()


def _append_payload(payload: bytes, extra: Any) -> bytes:
    if not extra:
        return payload
    if isinstance(extra, str):
        extra = extra.encode("utf-8")
    if not isinstance(extra, (bytes, bytearray)):
        return payload
    addition = bytes(extra)
    if payload and not payload.endswith(b"\n"):
        payload += b"\n"
    payload += addition
    if not payload.endswith(b"\n"):
        payload += b"\n"
    return payload


def render_metrics() -> Any:
    """返回 (payload, content_type)。

    celery 任务指标来自 redis 跨进程聚合（worker 写入，本端点附加渲染）——
    进程内 Counter/Histogram 未注册进 registry（见 _TASKS/_TASK_DURATION），
    避免与聚合口径在输出中重复；授权池缓存键基数为观察项 gauge（同源由 redis 直读）。
    额外采集器（如插件指标）异常隔离：单个失败只记 debug，不影响其余指标输出。
    """
    payload = generate_latest()
    for collector in list(_METRICS_COLLECTORS):
        try:
            extra = collector()
        except Exception as e:  # noqa: BLE001 指标旁路：采集器异常不得影响端点输出
            logger.debug(f"render extra metrics collector failed: {e}")
            continue
        payload = _append_payload(payload, extra)
    for extra in (_render_task_redis(), _render_grants_cache(), _render_queue_depth()):
        payload = _append_payload(payload, extra)
    return payload, CONTENT_TYPE_LATEST
