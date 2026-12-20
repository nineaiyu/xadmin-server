"""普通用户权限热路径基线：刻画现状 + 预算守护（characterization + budget guard）。

现有 SQL 预算基线（``tests/unit/common/test_modelset_optimize.py::TestListQueryCount``）只覆盖
超管。超管在 ``IsAuthenticated.has_permission`` 直接放行（``request.user.menu`` 写哨兵），
**跳过菜单权限解析、字段权限装载与数据权限过滤**三条链路；本文件用「普通用户 + 角色 +
权限点 + 字段白名单 + 数据权限」的完整授权形态补上这部分基线，并锁住权限内核收敛
（权限束 + 版本号失效）之后的实测数字。

口径
- 资源：``demo.Book``（``GET /api/demo/book``）。权限点命名 / 路径与 ``demo_seed`` 的
  ``seed_demo_book`` 一致（``list:DemoBook`` / ``retrieve:DemoBook``）；字段白名单只放行
  标量列、页内行数固定，预算不掺入关联字段的预取开销。
- 认证：真实 JWT（``Authorization: Bearer``），不用 ``force_authenticate``——后者跨请求
  复用同一个 user 实例，``user.dept`` 与菜单上下文（``_data_scope_menu_scope``）的实例级
  缓存会让第二个请求少查 SQL，与线上「每请求一个新 user 实例」不符。因此数字含认证的
  固定开销（令牌吊销状态 MGET ×1、用户回读 SELECT ×1）。
- SQL：``CaptureQueriesContext(connections["default"])``，即当前线程 default 连接实际执行的
  语句。事务控制语句（SAVEPOINT / RELEASE / ROLLBACK）单独计数、不进预算：测试档里请求包在
  pytest-django 的事务内，``ATOMIC_REQUESTS`` 退化成 SAVEPOINT；线上纯读请求走免事务豁免。
- Redis：在**类**上包装 redis-py 的 ``Redis.execute_command`` 与 ``Pipeline.execute_command``
  按命令名计数；连接握手（HELLO / CLIENT SETINFO）与事务外框（MULTI / EXEC）不经过这两个
  入口，不计（管线内的命令计入；管线本身只算一轮往返）。失效场景（C / E）在「空键空间」与
  「预置占位键」下各测一遍：历史实现按 ``delete_pattern`` 逐用户扫描键空间，往返数取决于
  **整库键数**；现在失效 = 翻转用户权限版本，开销必须与键空间大小无关。
- 数字只在 ``-s`` 下打印（行首 ``[AUTHZ-BUDGET]``）；改动热路径后重新抄录预算，只下调不放宽。
"""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

import pytest
import redis
from django.core.cache import cache
from django.db import connections
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_redis import get_redis_connection
from redis.client import Pipeline
from rest_framework.response import Response
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from common.core.modelset import base as modelset_base
from common.core.permission import get_user_permission
from demo.models import Book
from identity.models import UserInfo, UserRole
from system.models import DataPermission, FieldPermission, Menu, ModelLabelField

pytestmark = pytest.mark.django_db

BOOK_LIST_URL = "/api/demo/book"
BOOK_DETAIL_URL = "/api/demo/book/{pk}"
#: 权限点（名称, 路径）：与 demo_seed.seed_demo_book 的 PERMISSION_PLAN 一致
LIST_PERMISSION = ("list:DemoBook", "api/demo/book$")
DETAIL_PERMISSION = ("retrieve:DemoBook", r"api/demo/book/(?P<pk>[^/.]+)$")
#: 字段白名单：只放行标量列
ALLOWED_FIELDS = frozenset({"pk", "name", "isbn", "author", "publisher", "price", "status"})
OWN_ROWS = 5
FOREIGN_ROWS = 3
FANOUT_USERS = 15
#: 失效场景预置的占位键数：历史实现的失效按 ``delete_pattern`` 逐用户扫描键空间，
#: 空库测出来只是下界；占位键用来证明新实现的开销与键空间大小无关
KEYSPACE_FILL = 1000
LIST_PARAMS: dict[str, str] = {"page": "1", "size": "10"}

#: 热请求预算上限 ``(业务 SQL 条数, Redis 命令数)`` = 实测 + 余量 2。实测环境：分支
#: feature/plugin_architecture_20261216（权限内核收敛后）、tests.settings_real
#: （真 PG + 真 Redis）、单进程。
WARM_BUDGET: dict[str, tuple[int, int]] = {
    "list_with_meta": (7, 14),
    "list_plain": (7, 13),
    "detail": (7, 9),
}

#: 失效预算上限 ``(业务 SQL 条数, Redis 命令数)``：15 个持有者的角色变更，与键空间大小无关。
#: 优化前（HEAD d476fd70，键空间约 1000）：``role.save()`` 1441 次 Redis（SCAN 1440），
#: ``role.menu.add()`` 1537 次（SCAN 1536）——每个用户把整个键空间扫一遍。
INVALIDATION_BUDGET: dict[str, tuple[int, int]] = {
    "role.save": (3, 40),
    "role.menu.add": (4, 60),
}

_TX_HEADS = ("SAVEPOINT", "RELEASE", "ROLLBACK", "BEGIN", "COMMIT")
#: 记录键名的命令：只抄键名（定位读的是哪个缓存），不记值；SCAN 不记（失效链路成百上千条）
_KEYED_COMMANDS = frozenset(
    {"GET", "SET", "MGET", "DEL", "UNLINK", "EXISTS", "EXPIRE", "SETEX", "SETNX", "INCRBY", "EVAL", "EVALSHA"}
)


def _is_tx_control(statement: str) -> bool:
    """事务控制语句；测试档的请求包在 pytest-django 的事务内，ATOMIC_REQUESTS 退化成 SAVEPOINT。"""
    return statement.lstrip().upper().startswith(_TX_HEADS)


@dataclass(frozen=True)
class Cost:
    """一段代码的 SQL 与 Redis 开销快照。"""

    sql: list[str]
    redis: Counter[str]
    redis_keys: list[str]

    @property
    def sql_count(self) -> int:
        """业务 SQL 条数（不含事务控制语句）。"""
        return sum(1 for statement in self.sql if not _is_tx_control(statement))

    @property
    def tx_control(self) -> int:
        return len(self.sql) - self.sql_count

    @property
    def redis_total(self) -> int:
        return sum(self.redis.values())

    def redis_of(self, *names: str) -> int:
        return sum(self.redis[name] for name in names)


class RedisCommandCounter:
    """统计期间 redis-py 实际提交的命令名（类级包装，退出时还原）。

    包装点在类属性上：django-redis 每次经连接池新建 / 取用的客户端、
    ``django_redis.get_redis_connection`` 的裸连接都是 ``Redis``（子）类实例，逐实例包装会漏。
    ``Pipeline`` 覆写了 ``execute_command``（命令先缓冲、``execute()`` 时批量发送，不再经过
    ``Redis.execute_command``），必须单独包装，``delete_pattern`` 管线内的 DEL 才计入。
    """

    _TARGETS: tuple[tuple[type, str], ...] = ((redis.Redis, "execute_command"), (Pipeline, "execute_command"))

    def __init__(self) -> None:
        self.names: list[str] = []
        self.keys: list[str] = []
        self._originals: list[tuple[type, str, Callable[..., Any]]] = []

    def _wrap(self, original: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(original)
        def wrapper(_instance: Any, *args: Any, **kwargs: Any) -> Any:
            if args:
                name = _command_name(args[0])
                self.names.append(name)
                targets = _key_targets(name, args[1:])
                if targets:
                    self.keys.append(f"{name} {targets}")
            return original(_instance, *args, **kwargs)

        return wrapper

    def __enter__(self) -> "RedisCommandCounter":
        for owner, attr in self._TARGETS:
            original = getattr(owner, attr)
            self._originals.append((owner, attr, original))
            setattr(owner, attr, self._wrap(original))
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> None:
        for owner, attr, original in reversed(self._originals):
            setattr(owner, attr, original)
        self._originals.clear()


def _command_name(value: Any) -> str:
    """redis-py 的命令名参数归一（str / bytes → 大写命令名）。"""
    return _as_text(value).upper()


def _as_text(value: Any) -> str:
    return value.decode(errors="replace") if isinstance(value, bytes) else str(value)


def _key_targets(name: str, operands: tuple[Any, ...]) -> str:
    """命令涉及的缓存键（MGET 取全部键；EVAL / EVALSHA 的键从脚本名、键个数之后起）；无键返回空串。"""
    if name not in _KEYED_COMMANDS:
        return ""
    if name in ("EVAL", "EVALSHA"):
        operands = operands[2:3]
    elif name != "MGET":
        operands = operands[:1]
    return " | ".join(_as_text(item) for item in operands)


def _measure[T](action: Callable[[], T]) -> tuple[T, Cost]:
    """执行 ``action``，返回其结果与期间的 SQL / Redis 开销。"""
    with RedisCommandCounter() as counter, CaptureQueriesContext(connections["default"]) as ctx:
        result = action()
    return result, Cost(
        sql=[query["sql"] for query in ctx.captured_queries],
        redis=Counter(counter.names),
        redis_keys=counter.keys,
    )


_SQL_TABLE = re.compile(r'\b(?:FROM|UPDATE|INTO|JOIN)\s+"([a-z_0-9]+)"', re.IGNORECASE)


def _group_sql(statements: list[str]) -> dict[str, int]:
    """按「语句类型 + 首张主表」归并业务 SQL，给出紧凑摘要（如 ``{"SELECT system_menu": 2}``）。"""
    grouped: Counter[str] = Counter()
    for statement in statements:
        if _is_tx_control(statement):
            continue
        match = _SQL_TABLE.search(statement)
        parts = statement.split(None, 1)
        grouped[f"{parts[0].upper() if parts else '?'} {match.group(1) if match else '(no table)'}"] += 1
    return dict(grouped.most_common())


def _report(label: str, cost: Cost, *, dump_sql: bool = False) -> None:
    """打印一行测量结果（``-s`` 可见）；``dump_sql`` 附上去重后的 SQL 形态，供人工抄基线。"""
    print(
        f"\n[AUTHZ-BUDGET] {label}: sql={cost.sql_count} (+{cost.tx_control} tx) redis={cost.redis_total} "
        f"SCAN={cost.redis_of('SCAN')} DEL/UNLINK={cost.redis_of('DEL', 'UNLINK')} "
        f"SET={cost.redis_of('SET')} GET={cost.redis_of('GET')} MGET={cost.redis_of('MGET')} "
        f"| redis_by_name={dict(cost.redis.most_common())} sql_by_table={_group_sql(cost.sql)}"
    )
    if dump_sql:
        for statement in dict.fromkeys(cost.sql):
            if not _is_tx_control(statement):
                print(f"    SQL> {statement[:170]}")
        for entry, count in Counter(cost.redis_keys).items():  # Counter 按首次出现顺序迭代
            print(f"    REDIS> {entry}" + (f"  x{count}" if count > 1 else ""))


def _report_fanout(label: str, cost: Cost, dbsize_before: int) -> None:
    """打印失效链路的开销与每用户均值，并带上动作前的键空间大小（SCAN 往返数取决于它）。"""
    scan, delete = cost.redis_of("SCAN"), cost.redis_of("DEL", "UNLINK")
    print(
        f"\n[AUTHZ-BUDGET] {label}: dbsize_before={dbsize_before} sql={cost.sql_count} "
        f"redis={cost.redis_total} SCAN={scan} DEL/UNLINK={delete} "
        f"| per-user({FANOUT_USERS}): redis={cost.redis_total / FANOUT_USERS:.2f} "
        f"SCAN={scan / FANOUT_USERS:.2f} DEL/UNLINK={delete / FANOUT_USERS:.2f} "
        f"| redis_by_name={dict(cost.redis.most_common())}"
    )


def _dbsize() -> int:
    """当前逻辑库的键总数（在测量窗口外调用，不污染计数）。"""
    return int(get_redis_connection("default").dbsize())


def _bearer(client: APIClient, user: UserInfo) -> APIClient:
    """给测试客户端装真实 JWT（与前端 Authorization 头同通道）。"""
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
    return client


def _permission_key(pk: Any) -> str:
    """``get_user_permission`` 背后的权限束缓存键：带该用户当前的权限版本签名。

    无请求上下文时每次读一次版本（MGET），调用点都在测量窗口之外。
    """
    from common.core.permission_field import bundle_cache_key
    from common.core.permission_version import signature

    return bundle_cache_key(pk, signature(pk))


@dataclass(frozen=True)
class Grant:
    """被测授权形态：一个普通用户，经一个角色持有两个权限点 + 字段白名单 + 一条数据权限。"""

    user: UserInfo
    role: UserRole
    list_menu: Menu
    own_books: list[Book]
    foreign_book: Book


@pytest.fixture
def keyspace(request: pytest.FixtureRequest) -> int:
    """按参数预置占位键，模拟真实键空间；占位键走 cache API，由 conftest 的 ``_clean_cache`` 回收。"""
    size = int(getattr(request, "param", 0))
    if size:
        cache.set_many({f"authz_filler_{index}": index for index in range(size)}, timeout=600)
    return size


@pytest.fixture
def grant(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    dept: Any,
    role: UserRole,
    superuser: UserInfo,
    menu_factory: Callable[..., Menu],
) -> Grant:
    """搭出「接口权限 + 字段权限 + 数据权限」同时生效的普通用户。

    用户挂部门：线上绝大多数用户都有部门，数据权限授权池会走「部门祖先链 ∪ 个人授权」分支。
    """
    settings.PERMISSION_FIELD_ENABLED = True
    settings.PERMISSION_DATA_ENABLED = True
    # 进程级预取推断缓存：清掉才能让「首请求」数字不依赖同进程先前的用例
    monkeypatch.setattr(modelset_base, "_RELATED_FIELDS_CACHE", {})

    user = UserInfo.objects.create_user(username="authz-hot", password="Test@123456", nickname="热路径用户")
    user.roles.add(role)
    user.dept = dept
    user.save(update_fields=["dept"])

    root = ModelLabelField.objects.create(name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE)
    columns = [
        ModelLabelField.objects.create(name=name, label=name, parent=root, field_type=ModelLabelField.FieldChoices.ROLE)
        for name in sorted(ALLOWED_FIELDS)
    ]
    permissions = []
    for name, path in (LIST_PERMISSION, DETAIL_PERMISSION):
        menu = menu_factory(name, path=path, method="GET")
        menu.model.set([root])  # 同 seed_demo_book：数据端点绑定模型，角色页据此配置字段白名单
        FieldPermission.objects.create(role=role, menu=menu).field.add(*columns)
        permissions.append(menu)
    role.menu.add(*permissions)

    rule = DataPermission.objects.create(
        name="authz-hot-own",
        rules=[{"table": "demo.book", "field": "admin", "type": "value.user.id", "value": "*", "match": "exact"}],
    )
    rule.menu.add(permissions[0])  # 绑定 list 权限点；详情经「同资源 list 回退」沿用同一条
    user.rules.add(rule)

    own_books = [
        Book.objects.create(name=f"我的书{index}", isbn=f"own-{index}", author="a", admin=user, admin2=user)
        for index in range(OWN_ROWS)
    ]
    foreign_books = [
        Book.objects.create(
            name=f"别人的书{index}", isbn=f"foreign-{index}", author="a", admin=superuser, admin2=superuser
        )
        for index in range(FOREIGN_ROWS)
    ]
    return Grant(user=user, role=role, list_menu=permissions[0], own_books=own_books, foreign_book=foreign_books[0])


def _assert_scoped_list(response: Response, expected_pks: set[Any], *, with_meta: bool) -> None:
    """响应必须同时体现数据权限（只出本人名下的行）与字段权限（只出白名单列），否则测到的不是目标链路。"""
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert data["total"] == OWN_ROWS
    assert {row["pk"] for row in data["results"]} == expected_pks
    for row in data["results"]:
        assert set(row) == set(ALLOWED_FIELDS)
    for key in ("search_columns", "search_fields"):
        assert (key in data) is with_meta


class TestWarmRequestBudget:
    """A / B：普通用户的热请求（第二个请求，缓存已暖）；其余请求数字一并打印但不设上限。"""

    @pytest.mark.parametrize("variant", ["with_meta", "plain"])
    def test_list_warm_request_stays_within_budget(self, grant: Grant, api_client: APIClient, variant: str) -> None:
        """前端首开带 ``with_meta=1``（list / search-columns / search-fields 三合一），翻页是纯列表。"""
        params = dict(LIST_PARAMS, with_meta="1") if variant == "with_meta" else dict(LIST_PARAMS)
        client = _bearer(api_client, grant.user)

        first, first_cost = _measure(lambda: client.get(BOOK_LIST_URL, params))
        warm, warm_cost = _measure(lambda: client.get(BOOK_LIST_URL, params))
        # 权限束到期 / 被驱逐后的下一个请求：接口权限、字段白名单、数据范围都要重算一遍
        cache.delete(_permission_key(grant.user.pk))
        cold_permission, cold_cost = _measure(lambda: client.get(BOOK_LIST_URL, params))
        _report(f"A list[{variant}] first", first_cost, dump_sql=True)
        _report(f"A list[{variant}] warm", warm_cost, dump_sql=True)
        _report(f"A list[{variant}] warm+permission-bundle-cold", cold_cost)

        for response in (first, warm, cold_permission):
            _assert_scoped_list(response, {book.pk for book in grant.own_books}, with_meta=variant == "with_meta")

        sql_budget, redis_budget = WARM_BUDGET[f"list_{variant}"]
        assert warm_cost.sql_count <= sql_budget, f"热列表请求 SQL 超预算: {warm_cost.sql_count} > {sql_budget}"
        assert warm_cost.redis_total <= redis_budget, f"热列表请求 Redis 命令超预算: {warm_cost.redis_total}"
        # 热路径不得扫描或删除：SCAN / DEL 只应出现在失效链路（场景 C / D）
        assert warm_cost.redis_of("SCAN") == 0, warm_cost.redis
        assert warm_cost.redis_of("DEL", "UNLINK") == 0, warm_cost.redis

    def test_detail_warm_request_stays_within_budget(self, grant: Grant, api_client: APIClient) -> None:
        """B：详情（retrieve）热请求。"""
        client = _bearer(api_client, grant.user)
        url = BOOK_DETAIL_URL.format(pk=grant.own_books[0].pk)

        first, first_cost = _measure(lambda: client.get(url))
        warm, warm_cost = _measure(lambda: client.get(url))
        _report("B detail first", first_cost, dump_sql=True)
        _report("B detail warm", warm_cost, dump_sql=True)

        for response in (first, warm):
            assert response.status_code == 200, response.data
            assert set(response.data["data"]) == set(ALLOWED_FIELDS)
        # 数据权限对详情同样生效（list 回退）：列表看不到的行打不开。统一异常处理器把对象不存在
        # （Http404）渲染成 HTTP 400（common.core.response.exception.common_exception_handler）
        denied = client.get(BOOK_DETAIL_URL.format(pk=grant.foreign_book.pk))
        assert denied.status_code == 400, denied.data

        sql_budget, redis_budget = WARM_BUDGET["detail"]
        assert warm_cost.sql_count <= sql_budget, f"热详情请求 SQL 超预算: {warm_cost.sql_count} > {sql_budget}"
        assert warm_cost.redis_total <= redis_budget, f"热详情请求 Redis 命令超预算: {warm_cost.redis_total}"
        assert warm_cost.redis_of("SCAN") == 0, warm_cost.redis
        assert warm_cost.redis_of("DEL", "UNLINK") == 0, warm_cost.redis


class TestInvalidationFanOut:
    """C：角色变更经真实信号链路失效全部持有者缓存，开销必须与键空间大小无关。"""

    @pytest.mark.parametrize("keyspace", [0, KEYSPACE_FILL], indirect=True, ids=["keyspace=0", "keyspace=1000"])
    def test_role_change_invalidates_every_holder(self, keyspace: int, menu_factory: Callable[..., Menu]) -> None:
        """15 个普通用户共用一个角色；``role.save()`` 与 ``role.menu.add()`` 各测一次。

        先在「无人预热」的冷态测（失效开销的基数），再预热全部用户的权限束复测，并断言
        15 个条目全部被清、版本签名全部翻转——证明失效确实到达了每个用户，而不是只看命令数。
        """
        role = UserRole.objects.create(name="authz-fanout", code="authz-fanout")
        holders = []
        for index in range(FANOUT_USERS):
            holder = UserInfo.objects.create_user(username=f"fanout-{index:02d}", password="Test@123456")
            holder.roles.add(role)
            holders.append(holder)
        first_menu, second_menu = (
            menu_factory(name, path="api/demo/book$", method="GET") for name in ("fanout-a", "fanout-b")
        )

        def warm_all() -> list[str]:
            for holder in holders:
                get_user_permission(holder, "GET")
            return [_permission_key(holder.pk) for holder in holders]

        def change(label: str, action: Callable[[], Any], budget: tuple[int, int]) -> None:
            """执行一次角色变更，打印开销并断言不随键空间增长。"""
            before = _dbsize()
            cost = _measure(action)[1]
            _report_fanout(label, cost, before)
            sql_budget, redis_budget = budget
            assert cost.redis_of("SCAN", "KEYS") == 0, f"失效不得扫描键空间: {cost.redis}"
            assert cost.sql_count <= sql_budget, f"失效 SQL 超预算: {cost.sql_count} > {sql_budget}"
            assert cost.redis_total <= redis_budget, f"失效 Redis 命令超预算: {cost.redis_total} > {redis_budget}"

        save_budget, menu_budget = INVALIDATION_BUDGET["role.save"], INVALIDATION_BUDGET["role.menu.add"]
        change(f"C[{keyspace}] cold role.save()", role.save, save_budget)
        change(f"C[{keyspace}] cold role.menu.add(menu)", lambda: role.menu.add(first_menu), menu_budget)

        keys = warm_all()
        assert all(cache.get(key) is not None for key in keys), "预热后 15 个持有者的权限缓存都应存在"
        change(f"C[{keyspace}] warm role.save()", role.save, save_budget)
        assert all(cache.get(key) is None for key in keys), "role.save() 必须清掉全部 15 个持有者的旧权限束"
        assert [_permission_key(holder.pk) for holder in holders] != keys, "15 个持有者的版本签名必须翻转"

        keys = warm_all()
        change(f"C[{keyspace}] warm role.menu.add(menu)", lambda: role.menu.add(second_menu), menu_budget)
        assert all(cache.get(key) is None for key in keys), "role.menu.add() 必须清掉全部 15 个持有者的旧权限束"


class TestRefreshTokenSideEffect:
    """D：刷新令牌的副作用——simplejwt 每次 refresh 都保存 last_login。"""

    @pytest.mark.parametrize("keyspace", [0, KEYSPACE_FILL], indirect=True, ids=["keyspace=0", "keyspace=1000"])
    def test_last_login_save_keeps_warm_permission_cache(
        self, keyspace: int, grant: Grant, api_client: APIClient
    ) -> None:
        """``UPDATE_LAST_LOGIN`` 下 TokenRefreshSerializer 调 django 的 ``update_last_login``：
        只 ``save(update_fields=["last_login"])``，与权限无关，不得把该用户的权限束打回冷态。

        优化前：这次保存触发 1 DEL + 逐模式 SCAN（键空间约 1000 时 97 次），下一次请求从
        5 SQL / 11 Redis 退回 8 SQL / 22 Redis——24h 的权限缓存实际只活到下一次刷新令牌。
        """
        client = _bearer(api_client, grant.user)
        client.get(BOOK_LIST_URL, LIST_PARAMS)  # 预热
        _, warm_cost = _measure(lambda: client.get(BOOK_LIST_URL, LIST_PARAMS))
        key = _permission_key(grant.user.pk)
        assert cache.get(key) is not None, "预热后权限缓存应存在"

        def touch_last_login() -> None:
            # 与 django.contrib.auth.models.update_last_login 同形
            grant.user.last_login = timezone.now()
            grant.user.save(update_fields=["last_login"])

        dbsize_before = _dbsize()
        _, save_cost = _measure(touch_last_login)
        _, next_cost = _measure(lambda: client.get(BOOK_LIST_URL, LIST_PARAMS))
        _report("D warm list (before refresh)", warm_cost)
        _report(f"D user.save(update_fields=['last_login']) dbsize_before={dbsize_before}", save_cost)
        _report("D first list after refresh", next_cost, dump_sql=True)

        assert cache.get(key) is not None, "只更新 last_login 不得清掉权限束"
        assert save_cost.redis_of("SCAN", "KEYS", "DEL", "UNLINK") == 0, save_cost.redis
        sql_budget, redis_budget = WARM_BUDGET["list_plain"]
        assert next_cost.sql_count <= sql_budget, f"刷新后的请求退回冷路径: {next_cost.sql_count} > {sql_budget}"
        assert next_cost.redis_total <= redis_budget, (
            f"刷新后的请求退回冷路径: {next_cost.redis_total} > {redis_budget}"
        )
