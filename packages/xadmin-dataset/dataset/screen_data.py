#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""大屏服务端聚合推送：卡片展开 + 按观察者聚合整屏数据。

推送模型 = **按观察者各自计算、各自自推**：execute/aggregate 的数据权限绑定
浏览者（行级 / 字段 / 卡片级三层 fail-closed），组广播数据帧会跨用户泄露，
故服务端只投递「该刷新了」的触发事件（``dataset.ws_screen.screen_data_trigger``），
各展示连接收到后以**连接自身用户**视角跑本模块聚合，结果只发给自己。
权限语义与旧「展示端逐卡 HTTP 重拉」逐字节等价，M 卡 × N 观察者的 HTTP 请求
收敛为每观察者每轮 1 帧。

帧形态（与展示端渲染模式对齐）：

- canvas（``Screen.layout`` 非空）：单帧，``dashboard=None``，卡片 = 各窗格
  引用仪表盘的卡片并集；
- carousel（``layout`` 空）：按展示连接上报的当前页（``screen_page_state``）
  只聚合该页一帧——展示端只应用当前页帧，全页聚合是 (N-1)/N 查询白跑
  ；未上报/越界回退全页帧（旧调用方与兜底语义不变）。
"""

import time
from typing import Any, TypedDict

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from dataset.utils.dataset import filter_layout_for_user
from dataset.utils.memo import frame_memo_scope
from dataset.utils.screen_layout import active_screen_panes

#: 卡片种类：number 卡读 execute 的 total，其余图表卡走 aggregate 的 series
#: （与前端 ChartCard 的取数分支同口径，见 xadmin-client ChartCard.vue loadData）
KIND_EXECUTE = "execute"
KIND_AGGREGATE = "aggregate"


class CardRef(TypedDict):
    """展开后的卡片定义（collect_screen_cards 的输出，build 的输入）。"""

    card: str
    dashboard: str
    dataset: str
    chart_type: str
    kind: str
    group_by: str
    metric: str
    date_trunc: str
    value_field: str


def load_visible_screen(user: Any, screen_pk: Any) -> Any:
    """展示连接的数据推送准入：屏已删或用户失去可见性返回 None（与 can_view_screen 同口径）。

    connect 时已把关一次；运行期共享被收回 / 屏被删是理论不可达的兜底分支。
    """
    from dataset.models.dataset import Screen

    if not user or not getattr(user, "is_authenticated", False):
        return None
    screen = Screen.objects.filter(pk=screen_pk).first()
    if screen is None:
        return None
    from dataset.models.visibility import visible_instance

    return screen if visible_instance(screen, user) else None


def collect_screen_cards(screen: Any, user: Any = None) -> list[CardRef]:
    """展开大屏引用的全部卡片定义（纯函数核心：不做任何数据集查询）。

    - canvas（栅格 / 自由两种载荷，判定见 ``screen_layout.active_screen_panes``）：
      窗格按列表序展开，type=metric 的指标卡窗格直接合成单卡引用
      （无所属仪表盘，``dashboard`` 置空串）；
    - carousel：``dashboards`` 清单按页序展开（服务端按该原序计页）；
    - ``user`` 传入时按 ``filter_layout_for_user`` 过滤卡片级权限（allowed_roles，
      与仪表盘读取侧同口径）；None（纯函数单测 / 全量展开）不过滤；
    - 同一 (dashboard, card) 重复出现（同仪表盘多窗格 / 清单重复项）只保留首个：
      数据一致，无需重复查询；
    - 引用的仪表盘已删：静默跳过（展示端本来也渲染不出该仪表盘）。
    """
    from dataset.models.dataset import Dashboard

    dashboard_pks: list[str] = []
    metric_refs: list[CardRef] = []
    panes = active_screen_panes(screen)
    if panes:
        for pane in panes:
            if not isinstance(pane, dict):
                continue
            if pane.get("type", "dashboard") == "dashboard" and pane.get("dashboard"):
                dashboard_pks.append(str(pane["dashboard"]))
            elif pane.get("type") == "metric" and pane.get("dataset"):
                # 指标卡窗格：无所属仪表盘，card id 即窗格 pk（展示端以同 id 合成卡接收）。
                # 分组 / 时间桶按窗格配置下发：保存侧（序列化器）会校验并落库这两个字段，
                # 推送侧若硬编码为空串，带分组的指标卡会被推成「无分组单值」——
                # 与库里配置的取数口径不一致（推送帧与 HTTP 重拉结果不同）
                metric_refs.append(
                    CardRef(
                        card=str(pane["pk"]),
                        dashboard="",
                        dataset=str(pane["dataset"]),
                        chart_type="metric",
                        kind=KIND_AGGREGATE,
                        group_by=str(pane.get("group_by") or ""),
                        metric=str(pane.get("metric") or "count"),
                        date_trunc=str(pane.get("date_trunc") or ""),
                        value_field=str(pane.get("value_field") or ""),
                    )
                )
    else:
        dashboard_pks = [str(item) for item in (screen.dashboards or [])]

    # in_bulk 的键是字段原值（UUID），统一 str(pk) 自建映射，避免类型不一致漏查
    dashboard_qs = Dashboard.objects.filter(pk__in=dashboard_pks)
    if user is not None:
        # 与 REST 读侧同口径：personal 仅创建者可见，shared 全员可见；
        # 展示层虽会丢不可见窗格，但帧不应把他人 personal 仪表盘数据推到浏览器
        from dataset.models.visibility import visible_queryset

        dashboard_qs = visible_queryset(dashboard_qs, user)
    dashboards = {str(item.pk): item for item in dashboard_qs}

    refs: list[CardRef] = list(metric_refs)
    seen: set[tuple[str, str]] = {("", ref["card"]) for ref in metric_refs}
    for dashboard_pk in dashboard_pks:
        dashboard = dashboards.get(dashboard_pk)
        if dashboard is None:
            continue
        cards = list(dashboard.layout or [])
        if user is not None:
            cards = filter_layout_for_user(cards, user, owner_id=dashboard.creator_id)
        for card in cards:
            if not isinstance(card, dict):
                continue
            card_id = str(card.get("id") or "")
            dataset_pk = str(card.get("dataset") or "")
            # 缺 id / dataset 的卡片渲染端也无法取数，与「仪表盘已删」同口径跳过
            if not card_id or not dataset_pk or (dashboard_pk, card_id) in seen:
                continue
            seen.add((dashboard_pk, card_id))
            chart_type = str(card.get("chart_type") or "number")
            refs.append(
                CardRef(
                    card=card_id,
                    dashboard=dashboard_pk,
                    dataset=dataset_pk,
                    chart_type=chart_type,
                    kind=KIND_EXECUTE if chart_type == "number" else KIND_AGGREGATE,
                    group_by=str(card.get("group_by") or ""),
                    metric=str(card.get("metric") or ""),
                    date_trunc=str(card.get("date_trunc") or ""),
                    value_field=str(card.get("value_field") or ""),
                )
            )
    return refs


def build_screen_data_payload(user: Any, screen: Any, rev: int, page_index: int | None = None) -> list[dict[str, Any]]:
    """以浏览者视角聚合整屏数据帧（逐卡执行，异常逐卡捕获不中断整帧）。

    返回帧列表：canvas 单帧；carousel 按 ``page_index`` 只聚合当前页一帧（展示
    连接上报所在页，避免每轮为其余页做白跑查询——(N-1)/N 查询优化），页序与
    ``screen.dashboards`` 同源（翻页清单与远程指令的 index 坐标系），
    ``page_index`` 为 None（旧调用方/未上报页码）或越界时回退逐仪表盘全页帧；
    两种形态的引用都为空时返回空列表（无可推数据，展示端维持空态）。
    """
    refs = collect_screen_cards(screen, user=user)
    ts = int(time.time())
    if active_screen_panes(screen):
        groups: list[tuple[str | None, list[CardRef]]] = [(None, refs)]
    else:
        # carousel：页序**严格取 screen.dashboards**（展示端翻页清单、远程 switch/page
        # 指令的 index 都在这一坐标系里，见 ws_screen.apply_screen_command）。不能按
        # 「有卡片的仪表盘」反推页序：清单首项被删/不可见/无卡片时，后续页会整体
        # 前移，按上报页码聚合就会把别的页数据推到当前页（当前页反而收不到数据）。
        page_order = list(dict.fromkeys(str(item) for item in (screen.dashboards or [])))
        groups = [
            (dashboard_pk, [ref for ref in refs if ref["dashboard"] == dashboard_pk]) for dashboard_pk in page_order
        ]
        if page_index is not None and 0 <= int(page_index) < len(page_order):
            current_pk = page_order[int(page_index)]
            groups = [(current_pk, [ref for ref in refs if ref["dashboard"] == current_pk])]

    datasets = load_datasets(refs)
    # 同帧内相同取数参数（同数据集 + 同分组/度量/分桶）只执行一次：
    # 多张卡展示同一指标是常见配置，逐卡执行会让查询量随卡片数线性放大。
    result_cache: dict[tuple[str, ...], dict[str, Any]] = {}
    payloads: list[dict[str, Any]] = []
    # 整帧聚合作用域：白名单 / 字段权限在帧内只解析一次（WS 推送无请求对象，
    # 否则每张卡都要重查一遍，见 dataset.utils.memo.frame_memo_scope）
    with frame_memo_scope():
        for dashboard_pk, group_refs in groups:
            cards: list[dict[str, Any]] = []
            errors: list[dict[str, Any]] = []
            for ref in group_refs:
                cache_key = (
                    ref["dataset"],
                    ref["kind"],
                    ref["chart_type"],
                    ref["group_by"],
                    ref["metric"],
                    ref["date_trunc"],
                    ref["value_field"],
                )
                try:
                    if cache_key in result_cache:
                        data = result_cache[cache_key]
                    else:
                        data = execute_card(ref, user, datasets.get(ref["dataset"]))
                        result_cache[cache_key] = data
                    cards.append({"card": ref["card"], "kind": ref["kind"], "data": data})
                except Exception as exc:  # noqa: BLE001 单卡失败只记 errors，不中断整帧（旧链路单卡 4xx 同语义）
                    errors.append({"card": ref["card"], "detail": error_detail(exc)})
            payloads.append(
                {
                    "screen": str(screen.pk),
                    "dashboard": dashboard_pk,
                    "rev": int(rev),
                    "cards": cards,
                    "errors": errors,
                    "ts": ts,
                }
            )
    return payloads


def load_datasets(refs: list[CardRef]) -> dict[str, Any]:
    """批量载入本帧引用的数据集：一次 in_bulk 替代逐卡 filter。

    引用的主键先逐个过主键形态校验：``in_bulk`` 遇非法主键会抛 ValidationError，
    而帧内有任一脏引用（历史布局 / 手改数据）就会让整帧失败。非法主键按「不存在」
    跳过（该卡随后进 errors，与「数据集已删」同语义），其余引用正常出帧。
    """
    if not refs:
        return {}
    from dataset.models.dataset import Dataset

    pk_field = Dataset._meta.pk
    pks: list[str] = []
    for ref in refs:
        try:
            pk_field.to_python(str(ref["dataset"]))
        except ValidationError:
            continue
        pks.append(str(ref["dataset"]))
    if not pks:
        return {}
    return {str(pk): obj for pk, obj in Dataset.objects.in_bulk(pks).items()}


def _visible_dataset(dataset: Any, user: Any) -> Any:
    """数据集定义可见性：与 REST 读侧同口径（判定单源 ``dataset.models.visibility``）。"""
    if dataset is None:
        # 数据集在建卡后被删：旧链路里该卡 HTTP 404 报错，此处进 errors 同语义
        raise ValidationError(_("Unknown dataset in layout"))
    from dataset.models.visibility import visible_instance

    if not visible_instance(dataset, user):
        raise ValidationError(_("No permission for dataset: {}").format(dataset.name))
    return dataset


def execute_card(ref: CardRef, user: Any, dataset: Any = None) -> dict[str, Any]:
    """执行单卡：按 kind 路由到 execute/aggregate（权限过滤在 dataset_query 内 fail-closed）。

    ``dataset`` 可由整帧构建方批量载入后传入；缺省时按 pk 单查（兼容直接调用方）。
    """
    from dataset.utils.dataset import aggregate_dataset, execute_dataset

    if dataset is None:
        from dataset.models.dataset import Dataset

        dataset = Dataset.objects.filter(pk=ref["dataset"]).first()
    _visible_dataset(dataset, user)
    if ref["kind"] == KIND_EXECUTE:
        # 数字卡只读 total：count_only 跳过全量行物化（与 ChartCard 同口径）
        total: dict[str, Any] = execute_dataset(dataset, user, count_only=True)
        return total
    # date_trunc：折线卡未存值时缺省 day（前端 ChartCard 同口径）；指标卡按窗格配置
    # 下发（保存侧允许分组 / 时间桶，推送须与库里配置一致）；其余图表忽略趋势分桶
    if ref["chart_type"] == "line":
        date_trunc = ref["date_trunc"] or "day"
    elif ref["chart_type"] == "metric":
        date_trunc = ref["date_trunc"]
    else:
        date_trunc = ""
    aggregated: dict[str, Any] = aggregate_dataset(
        dataset,
        user,
        group_by=ref["group_by"] or None,
        metric=ref["metric"] or "count",
        date_trunc=date_trunc or None,
        value_field=ref["value_field"] or None,
    )
    return aggregated


def error_detail(exc: Exception) -> str:
    """单卡失败的可读原因：ValidationError 取 messages（与 REST execute/aggregate 出口同款拼接）。"""
    if isinstance(exc, ValidationError):
        return "; ".join(exc.messages)
    return str(exc) or exc.__class__.__name__
