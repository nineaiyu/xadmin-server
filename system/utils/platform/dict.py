#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""数据字典消费端工具：get_dict_items 带缓存，字典变更信号失效。"""

import threading
import time
from typing import Any, cast

from django.apps import apps
from django.core.cache import cache
from django.utils import timezone, translation

from common.local import get_current_request
from common.utils import get_logger

logger = get_logger(__name__)

DICT_CACHE_PREFIX = "data_dict_"
DICT_CACHE_TIMEOUT = 300
DICT_USAGE_PREFIX = "data_dict_usage_"
DICT_USAGE_TIMEOUT = 7 * 24 * 3600
#: usage 观测回写间隔（秒）：字典消费发生在序列化器字段绑定这类逐请求热路径上，
#: 逐次回写 Redis 的观测成本高于被观测的读取本身，改为进程内累计 + 按间隔批量回写；
#: ``dict_usage`` 取值前先回写，因此对外读数不因批量而少计。
DICT_USAGE_FLUSH_INTERVAL = 5.0
#: 请求级读取 memo 的进程内代际：字典缓存失效时自增，旧代际条目立即作废——
#: memo 挂在请求对象上（生命周期 = 一次请求），代际保证失效信号对它同样生效。
_dict_memo_generation = 0

_usage_lock = threading.Lock()
_usage_pending: dict[str, int] = {}
_usage_failed_pending: dict[str, int] = {}
_usage_last_flush: dict[str, float] = {}


def _usage_keys(code: str) -> tuple[str, str, str]:
    return (
        f"{DICT_USAGE_PREFIX}count_{code}",
        f"{DICT_USAGE_PREFIX}last_{code}",
        f"{DICT_USAGE_PREFIX}failed_{code}",
    )


def _take_usage_pending(code: str) -> tuple[int, int]:
    """取出并清空某字典待回写的累计增量。"""
    with _usage_lock:
        return _usage_pending.pop(code, 0), _usage_failed_pending.pop(code, 0)


def _restore_usage_pending(code: str, count_delta: int, failed_delta: int) -> None:
    """回写失败时把增量放回队列，下次回写补齐（观测不丢计数）。"""
    with _usage_lock:
        if count_delta:
            _usage_pending[code] = _usage_pending.get(code, 0) + count_delta
        if failed_delta:
            _usage_failed_pending[code] = _usage_failed_pending.get(code, 0) + failed_delta


def _flush_dict_usage(code: str) -> None:
    """把进程内累计的消费/失败增量回写 Redis（失败不影响字典消费）。"""
    count_delta, failed_delta = _take_usage_pending(code)
    if not count_delta and not failed_delta:
        return
    count_key, last_key, failed_key = _usage_keys(code)
    try:
        if count_delta:
            # add 成功即首次写入（带 TTL），否则累加；incr 时键恰好过期抛 ValueError 由外层兜底
            if cache.add(count_key, count_delta, DICT_USAGE_TIMEOUT) is False:
                cache.incr(count_key, count_delta)
        if failed_delta:
            if cache.add(failed_key, failed_delta, DICT_USAGE_TIMEOUT) is False:
                cache.incr(failed_key, failed_delta)
        cache.set(last_key, timezone.now().isoformat(), DICT_USAGE_TIMEOUT)
    except Exception:  # noqa: BLE001 观测失败不得影响字典消费
        _restore_usage_pending(code, count_delta, failed_delta)
        logger.debug("record dict usage failed: %s", code, exc_info=True)


def record_dict_usage(code: str, failed: bool = False) -> None:
    """记录字典消费次数/最近使用/加载失败次数（观测用，失败不影响消费）。

    写去重 + 采样：消费增量在进程内累计，每 ``DICT_USAGE_FLUSH_INTERVAL`` 秒（或加载
    失败这一稀疏事件发生时）批量回写一次 Redis。累计值不丢——``dict_usage`` 读取前
    会先回写，因此观测口径与逐次回写一致，只是内部 Redis 状态最多滞后一个间隔。
    """
    if not code:
        return
    with _usage_lock:
        _usage_pending[code] = _usage_pending.get(code, 0) + 1
        if failed:
            _usage_failed_pending[code] = _usage_failed_pending.get(code, 0) + 1
        now = time.monotonic()
        if not failed and now - _usage_last_flush.get(code, float("-inf")) < DICT_USAGE_FLUSH_INTERVAL:
            return
        _usage_last_flush[code] = now
    _flush_dict_usage(code)


def dict_usage(code: str) -> dict[str, Any]:
    # 先回写本进程累计值：批量回写不能让观测读数变少
    _flush_dict_usage(code)
    count_key, last_key, failed_key = _usage_keys(code)
    try:
        return {
            "usage_count": int(cache.get(count_key) or 0),
            "last_used_at": cache.get(last_key) or "",
            "load_failure_count": int(cache.get(failed_key) or 0),
        }
    except Exception:  # noqa: BLE001 缓存不可用按无观测数据处理
        return {"usage_count": 0, "last_used_at": "", "load_failure_count": 0}


def _request_dict_memo() -> dict[str, tuple[Any, int]] | None:
    """当前请求的字典读取 memo；无请求上下文返回 None（行为与逐次读缓存一致）。

    字典读取位于 `DictChoiceField.bind → resolve_choices` 这条逐请求热路径上：
    同一请求内（列表 + 内联元数据 + 多序列化器实例化）同字典只读一次 Redis。
    memo 挂在请求对象上，随请求结束回收；无请求上下文（celery 任务 / WS 消费 /
    脚本 / 管理命令）不启用 memo，仍逐次走缓存（语义不变）。
    """
    request = get_current_request()
    if request is None:
        return None
    memo = getattr(request, "_dict_items_memo", None)
    if memo is None:
        memo = {}
        try:
            request._dict_items_memo = memo
        except AttributeError:  # 只读请求对象（测试桩）兜底：不启用 memo
            return None
    return memo


def _memo_lookup(memo: dict[str, tuple[Any, int]] | None, key: str) -> Any:
    """命中返回 ``(True, 值)``（代际一致才算命中），否则 ``(False, None)``。"""
    if memo is None:
        return False, None
    entry = memo.get(key)
    if entry is None or entry[1] != _dict_memo_generation:
        return False, None
    return True, entry[0]


def _memo_store(memo: dict[str, tuple[Any, int]] | None, key: str, items: Any) -> None:
    if memo is not None:
        memo[key] = (items, _dict_memo_generation)


def get_dict_items(code: str) -> list[dict[str, Any]]:
    """取某字典类型下的启用字典项 [{label, value, color}]，5 分钟缓存。

    供业务表单 / 前端下拉消费；缓存由 DataDict 的 post_save/pre_delete 信号失效
    （invalid_dict_cache）。缓存存语言无关的原始行，返回时按当前语言本地化：
    en 环境优先 label_en（未维护英文标签时回落 label）。

    同一请求内同字典（同语言）只读一次缓存：结果按请求 memo 复用，调用方不得就地
    改写返回的列表/字典（序列化器侧只读，`resolve_choices` 会基于它重建 choices）。

    容错（2026-09-18 真丢包演练修复）：DB 故障（丢包/池超时）时字典读取**降级为空列表**
    而非抛异常——读取点位于 serializer 字段绑定（`DictChoiceField.bind → resolve_choices`）
    与请求路径上（URLconf 加载/缓存过期后的首个请求），异常会冒泡为 500；且失败结果不写
    缓存，故障持续期间每个请求都会重试（曾实测每请求 5s 池超时后 500）。降级保证请求可用，
    故障恢复后下一个未缓存请求立即重试。
    """
    language = translation.get_language() or ""
    memo = _request_dict_memo()
    memo_key = f"{code}|{language}"
    hit, cached_items = _memo_lookup(memo, memo_key)
    if hit:
        return cast(list[dict[str, Any]], cached_items)

    data_dict_model = apps.get_model("system", "DataDict")
    cache_key = f"{DICT_CACHE_PREFIX}{code}"

    def _load() -> list[dict[str, Any]]:
        return [
            {"label": item.label, "label_en": item.label_en, "value": item.value, "color": item.color}
            for item in data_dict_model.objects.filter(
                parent__code=code, parent__is_active=True, is_active=True
            ).order_by("sort", "created_time")
        ]

    rows = cache.get(cache_key)
    if rows is None:
        try:
            rows = _load()
        except Exception:  # noqa: BLE001 字典读取失败降级：不阻断请求，恢复后自动重试
            logger.warning("data dict load failed, degrade to empty: %s", code, exc_info=True)
            record_dict_usage(code, failed=True)
            degraded: list[dict[str, Any]] = []
            # 降级结果同样按请求 memo：一个请求内不重复触发池超时重试（下一个请求仍会重试）
            _memo_store(memo, memo_key, degraded)
            return degraded
        cache.set(cache_key, rows, DICT_CACHE_TIMEOUT)

    record_dict_usage(code)
    use_en = language.startswith("en")
    items = [
        {
            "label": (row["label_en"] or row["label"]) if use_en else row["label"],
            "value": row["value"],
            "color": row["color"],
        }
        for row in rows
    ]
    _memo_store(memo, memo_key, items)
    return items


def invalid_dict_cache(code: Any = None) -> None:
    """失效字典缓存；code 为空时清全部字典缓存（字典类型删除/批量变更场景）。

    同时自增进程内代际：挂在请求对象上的读取 memo 立即作废（同一请求内改字典后
    再读能拿到新值，与缓存失效语义一致）。
    """
    global _dict_memo_generation
    _dict_memo_generation += 1
    if code:
        cache.delete(f"{DICT_CACHE_PREFIX}{code}")
        return
    data_dict_model = apps.get_model("system", "DataDict")
    try:
        codes = list(data_dict_model.objects.filter(parent=None).values_list("code", flat=True))
    except Exception:  # noqa: BLE001 信号路径上的 DB 故障不冒泡（缓存随 TTL 自愈）
        logger.warning("invalid_dict_cache skipped due to db error", exc_info=True)
        return
    if codes:
        cache.delete_many([f"{DICT_CACHE_PREFIX}{item}" for item in codes])
