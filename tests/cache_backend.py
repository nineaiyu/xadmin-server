# -*- coding: utf-8 -*-
"""
单元测试专用缓存后端。

MagicCacheData / MagicCacheResponse / CommonResourceIDsCache 依赖 django-redis
特有的 ``cache.lock``、``cache.delete_pattern`` 以及 ``get_redis_connection``，
django 标准的 LocMemCache 不支持这些能力，而 django-redis 6.0 又难以在进程内
接入 fakeredis。这里提供一个进程内等价实现：

- 数据读写复用 LocMemCache（get/set/delete/add/incr 全部一致）
- lock 提供基于 add 的简化互斥（单线程测试环境下与 redis lock 行为一致）
- delete_pattern 以 glob 方式匹配内部键并删除（满足缓存失效逻辑）
- client 属性伪装 django_redis 的 DefaultClient，将 redis 命令转发给
  fakeredis.FakeStrictRedis（packages/xadmin-common/common/cache/redis.py 的 CacheList 等使用）
"""

import fnmatch
import threading
import time

import fakeredis
from django.core.cache.backends.locmem import LocMemCache

# 进程内共享的 fakeredis server：FakeStrictRedis 不传 server 时每个连接各建独立
# server，跨线程/跨连接数据不互通，分布式锁等并发语义无法覆盖；显式共享一个 server
# （pytest-xdist 下每进程独立，互不污染）
_SHARED_FAKE_SERVER = fakeredis.FakeServer()


class FakeRedisClientWrapper:
    """伪装 django_redis 的 DefaultClient。"""

    def __init__(self, server, params, backend):
        self._client = fakeredis.FakeStrictRedis(server=_SHARED_FAKE_SERVER)
        self._backend = backend

    def get_client(self, write=True):
        return self._client

    def __getattr__(self, item):
        return getattr(self._client, item)

    def get_many(self, keys):
        """与 django-redis 的 ``RedisClient.get_many`` 同语义（键前缀由缓存后端统一施加）。

        ``fakeredis.FakeStrictRedis`` 只有 ``mget``；认证吊销热路径按 django-redis 的
        批量读接口探测并调用 ``client.get_many``，因此测试替身必须补齐这一入口，
        才能覆盖真实后端走的单次往返分支。
        """
        return self._backend.get_many(keys)


# 按锁名隔离的进程内互斥锁表：不同 name 之间互不阻塞，同一 name 具备真实互斥语义，
# 以便 MagicCacheData 的并发场景能够被单测覆盖。
_LOCK_REGISTRY = {}
_LOCK_REGISTRY_GUARD = threading.Lock()


def _get_named_lock(name):
    with _LOCK_REGISTRY_GUARD:
        lock = _LOCK_REGISTRY.get(name)
        if lock is None:
            lock = _LOCK_REGISTRY[name] = threading.Lock()
        return lock


class SimpleLock:
    """进程内互斥锁（按 name 隔离）。

    早前版本 acquire 恒为成功，导致缓存装饰器的并发行为无法被覆盖；
    这里改为真实的 threading.Lock，仅在 timeout/blocking_timeout 上做简化：
    锁不自动过期（与 fakeredis 的行为差异不影响单测断言）。
    """

    def __init__(self, cache, name, timeout=None, blocking_timeout=None):
        self.cache = cache
        self.key = f"__lock__:{name}"
        self.timeout = timeout or 60
        self.blocking_timeout = blocking_timeout
        self._lock = _get_named_lock(self.key)
        self.acquired = False

    def acquire(self, blocking=True, blocking_timeout=None):
        blocking_timeout = blocking_timeout or self.blocking_timeout
        if not blocking:
            self.acquired = self._lock.acquire(blocking=False)
        elif blocking_timeout is not None:
            self.acquired = self._lock.acquire(timeout=blocking_timeout)
        else:
            self._lock.acquire()
            self.acquired = True
        if self.acquired:
            self.cache.set(self.key, "1", self.timeout)
        return self.acquired

    def release(self):
        if self.acquired:
            self.acquired = False
            self.cache.delete(self.key)
            self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()
        return False


class FakeRedisCache(LocMemCache):
    """支持 lock / delete_pattern / client 的进程内缓存后端。"""

    @property
    def client(self):
        if not hasattr(self, "_client_wrapper"):
            self._client_wrapper = FakeRedisClientWrapper(None, {}, self)
        return self._client_wrapper

    def lock(self, name=None, timeout=None, **kwargs):
        return SimpleLock(self, name, timeout or 60, blocking_timeout=kwargs.get("blocking_timeout"))

    def delete_pattern(self, pattern, version=None):
        # self._cache 中的 key 已含 ":1:" 版本前缀，再走 delete_many 会被二次加前缀，
        # 变成"删除空操作但返回 count"的假成功（会让 invalid_cache 类断言失真）。
        # 命中的 key 已是原始条目键，直接用内部 _delete 同时清理 _cache 与 _expire_info
        keys = [k for k in list(self._cache) if fnmatch.fnmatch(k, f"*{pattern}")]
        deleted = 0
        with self._lock:
            for key in keys:
                if self._delete(key):
                    deleted += 1
        return deleted

    def keys(self, pattern="*", version=None):
        """django-redis ``cache.keys`` 等价实现：返回按 pattern 匹配的**逻辑键**。

        生产实现（``django_redis.DefaultClient.keys``）把 prefix/version 拼进 Redis 模式、
        再把命中键 reverse 回逻辑键；这里对内部键（``:<version>:<key>``）做等价处理，
        调用方拿到的是不含前缀与版本的键（与生产一致，如 ``_LOGIN_BLOCK_IP_1.2.3.4``）。
        """
        version = self.version if version is None else version
        internal_prefix = f"{self.key_prefix}:{version}:"
        with self._lock:
            internal_keys = [key for key in list(self._cache) if not self._has_expired(key)]
        logical_keys = [
            key[len(internal_prefix) :] if key.startswith(internal_prefix) else key for key in internal_keys
        ]
        return [key for key in logical_keys if fnmatch.fnmatch(key, pattern)]

    def iter_keys(self, pattern="*", version=None, **kwargs):
        """django-redis ``cache.iter_keys`` 等价实现（惰性迭代）。

        生产实现走 Redis SCAN 游标增量遍历（避免 KEYS 全库扫描）；测试档键量小，
        直接复用 ``keys`` 的匹配与还原逻辑产出迭代器——返回**逻辑键**的口径与
        ``keys`` 完全一致（调用方如安全拦截 IP 列表按同一约定 ``replace(prefix, "")``）。
        """
        return iter(self.keys(pattern, version))

    def ttl(self, key, version=None):
        """django-redis ``cache.ttl`` 等价实现。

        生产语义（``django_redis.DefaultClient.ttl``）：键不存在返回 ``0``、
        无过期时间的键返回 ``None``、其余返回剩余秒数（Redis TTL 向下取整）。
        调用方（如验证码重复发送的限流闸门）依赖该口径构造「请等待 N 秒」提示。
        """
        internal_key = self.make_key(key, version=version)
        with self._lock:
            if internal_key not in self._cache or self._has_expired(internal_key):
                return 0
            expire_at = self._expire_info.get(internal_key)
            if expire_at is None:
                return None
            return int(expire_at - time.time())
