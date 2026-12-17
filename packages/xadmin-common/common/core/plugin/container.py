#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件依赖注入容器（依赖注入体系核心）.

支持 ``singleton`` / ``transient`` / ``scoped`` 生命周期；``scoped`` 需通过 ``create_scope()`` 获取作用域缓存，
无作用域 ``resolve`` 退化为 transient（不缓存）。``register`` 的 ``dependencies=None`` 走自动注入（``inspect.signature``
必需参数，优先类型注解、其次参数名，失败抛 ``ServiceResolutionError`` 携带依赖链），显式 ``dependencies`` 按序注入；
循环依赖抛 ``CircularDependencyError``；重复注册未显式 ``replace=True`` 即 fail-fast；``override`` 退出恢复原描述符与缓存；
全局锁只保护注册表 / 缓存，工厂调用在锁外按 token 串行构造；``create_scope`` 退出逆序释放 ``dispose``。
"""

import inspect
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal, cast

from common.utils import get_logger

logger = get_logger(__name__)

#: 服务 token：非空字符串或类型对象
Token = str | type[Any]
_MISSING: Any = object()


class ServiceLifetime(StrEnum):
    SINGLETON = "singleton"
    TRANSIENT = "transient"
    SCOPED = "scoped"


def _token_label(token: Any) -> str:
    return token.__qualname__ if isinstance(token, type) else (token if isinstance(token, str) else repr(token))


class ServiceError(ValueError):
    """依赖注入错误基类（继承 ``ValueError`` 兼容非法配置口径）。"""


class ServiceNotRegisteredError(ServiceError, LookupError):
    """请求的服务未注册。"""

    def __init__(self, token: Any) -> None:
        self.token = token
        super().__init__(f"service {_token_label(token)} is not registered")


class CircularDependencyError(ServiceError):
    """检测到循环依赖。"""

    def __init__(self, token: Any, chain: Iterable[Any] = ()) -> None:
        self.token, self.chain = token, tuple(chain)
        path = " -> ".join(_token_label(item) for item in (self.chain or (token, token)))
        super().__init__(f"circular dependency detected: {path}")


class ServiceResolutionError(ServiceError):
    """服务解析 / 创建失败（携带依赖链与原始原因）。"""

    def __init__(self, message: str, *, token: Any = _MISSING, chain: Iterable[Any] = ()) -> None:
        self.token, self.chain = token, tuple(chain)
        if self.chain:
            message = f"{message} (dependency chain: {' -> '.join(_token_label(i) for i in self.chain)})"
        super().__init__(message)


@dataclass(frozen=True)
class ServiceDescriptor:
    token: Token
    factory: Callable[..., Any]
    lifetime: ServiceLifetime = ServiceLifetime.SINGLETON
    dependencies: tuple[Token, ...] | None = None
    dispose: Callable[[Any], None] | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


def _validate_token(token: Any) -> Token:
    if isinstance(token, str):
        if not token.strip():
            raise ServiceError("service token must be a non-empty string")
        return token
    if isinstance(token, type):
        return token
    raise ServiceError(f"service token must be str or type, got {type(token).__name__}")


def _normalize_lifetime(lifetime: Any) -> ServiceLifetime:
    if isinstance(lifetime, ServiceLifetime):
        return lifetime
    if not isinstance(lifetime, str):
        raise ServiceError(f"service lifetime must be str or ServiceLifetime, got {type(lifetime).__name__}")
    try:
        return ServiceLifetime(lifetime)
    except ValueError as exc:
        raise ServiceError(f"invalid service lifetime {lifetime!r}") from exc


def _normalize_dependencies(dependencies: Any) -> tuple[Token, ...] | None:
    if dependencies is None:
        return None
    if isinstance(dependencies, (str, bytes, Mapping)) or not isinstance(dependencies, Iterable):
        raise ServiceError("service dependencies must be an iterable of tokens")
    return tuple(_validate_token(dep) for dep in dependencies)


def _freeze_metadata(metadata: Any) -> Mapping[str, Any]:
    if metadata is None:
        return MappingProxyType({})
    if not isinstance(metadata, Mapping):
        raise TypeError(f"service metadata must be a mapping, got {type(metadata).__name__}")
    return MappingProxyType(dict(metadata))


def _build_descriptor(
    token: Any, factory: Any, lifetime: Any, dependencies: Any, dispose: Any, metadata: Any = None
) -> ServiceDescriptor:
    key = _validate_token(token)
    if not callable(factory):
        raise TypeError(f"service factory must be callable, got {type(factory).__name__}")
    if dispose is not None and not callable(dispose):
        raise TypeError(f"service dispose must be callable, got {type(dispose).__name__}")
    return ServiceDescriptor(
        token=key,
        factory=factory,
        lifetime=_normalize_lifetime(lifetime),
        dependencies=_normalize_dependencies(dependencies),
        dispose=dispose,
        metadata=_freeze_metadata(metadata),
    )


def _tag_matches(metadata: Mapping[str, Any], tag: str) -> bool:
    for value in (metadata.get("tag"), metadata.get("tags")):
        if value == tag or (isinstance(value, (list, tuple, set, frozenset)) and tag in value):
            return True
    return False


class _ScopeState:
    __slots__ = ("cache", "disposals", "closed", "cache_scoped")

    def __init__(self, *, cache_scoped: bool = True) -> None:
        self.cache: dict[Token, Any] = {}
        self.disposals: list[tuple[Any, Callable[[Any], None]]] = []
        self.closed = False
        self.cache_scoped = cache_scoped


class ServiceContainer:
    """线程安全的依赖注入容器。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._local = threading.local()
        self._descriptors: dict[Token, ServiceDescriptor] = {}
        self._singletons: dict[Token, Any] = {}
        self._singleton_disposals: dict[Token, tuple[Any, Callable[[Any], None]]] = {}
        self._singleton_order: list[Token] = []
        self._build_locks: dict[Token, threading.Lock] = {}
        self._root_state = _ScopeState(cache_scoped=False)

    def _install(self, descriptor: ServiceDescriptor, *, replace: bool) -> None:
        key = descriptor.token
        existing = self._descriptors.get(key)
        if existing is not None and not replace:
            raise ServiceError(f"service {_token_label(key)} already registered（替换请显式 replace=True）")
        if existing is not None:
            self._drop_singleton(key, dispose=True)
        self._descriptors[key] = descriptor

    def register(
        self,
        token: Any,
        factory: Any,
        *,
        lifetime: Any = ServiceLifetime.SINGLETON,
        dependencies: Any = None,
        dispose: Any = None,
        replace: bool = False,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        """注册服务；重复 token 未显式 ``replace=True`` 时 fail-fast。"""
        descriptor = _build_descriptor(token, factory, lifetime, dependencies, dispose, metadata)
        with self._lock:
            self._install(descriptor, replace=replace)

    def register_instance(
        self,
        token: Any,
        instance: Any,
        *,
        dispose: Callable[[Any], None] | None = None,
        replace: bool = False,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        """注册现成实例（单例语义；``clear`` 时调用 ``dispose``）。"""
        descriptor = _build_descriptor(token, lambda: instance, ServiceLifetime.SINGLETON, (), dispose, metadata)
        key = descriptor.token
        with self._lock:
            self._install(descriptor, replace=replace)
            self._singletons[key] = instance
            if dispose is not None:
                self._singleton_disposals[key] = (instance, dispose)
                self._singleton_order.append(key)

    def register_singleton(self, token: Any, factory: Any, **kwargs: Any) -> None:
        self.register(token, factory, lifetime=ServiceLifetime.SINGLETON, **kwargs)

    def register_transient(self, token: Any, factory: Any, **kwargs: Any) -> None:
        self.register(token, factory, lifetime=ServiceLifetime.TRANSIENT, **kwargs)

    def register_scoped(self, token: Any, factory: Any, **kwargs: Any) -> None:
        self.register(token, factory, lifetime=ServiceLifetime.SCOPED, **kwargs)

    def has(self, token: Any) -> bool:
        key = _validate_token(token)
        with self._lock:
            return key in self._descriptors

    def resolve(self, token: Any, *, default: Any = _MISSING) -> Any:
        """解析服务（未注册抛 ``ServiceNotRegisteredError`` 或返回 ``default``）；无作用域 ``SCOPED`` 退化为 transient。"""
        return self._resolve_for_scope(token, self._root_state, default)

    def try_resolve(self, token: Any, default: Any = None) -> Any:
        return self.resolve(token, default=default)

    def resolve_all(self, tag: Any) -> list[Any]:
        """按 metadata 中的 ``tag`` / ``tags`` 解析全部匹配服务（登记序稳定）。"""
        return self._resolve_all_for_scope(tag, self._root_state)

    def _stack(self) -> list[Any]:
        if not hasattr(self._local, "stack"):
            self._local.stack = []
        return cast(list[Any], self._local.stack)

    def _lookup(self, key: Token, state: _ScopeState) -> tuple[ServiceDescriptor | None, Any]:
        """全局锁下读描述符与缓存：命中缓存返回 ``(None, 实例)``，否则返回 ``(描述符, _MISSING)``。"""
        with self._lock:
            if state.closed:
                raise ServiceError("service scope is closed")
            descriptor = self._descriptors.get(key)
            if descriptor is None:
                raise ServiceNotRegisteredError(key)
            cache = self._singletons if descriptor.lifetime is ServiceLifetime.SINGLETON else None
            if cache is None and descriptor.lifetime is ServiceLifetime.SCOPED and state.cache_scoped:
                cache = state.cache
            if cache is not None and key in cache:
                return None, cache[key]
            return descriptor, _MISSING

    def _resolve_key(self, key: Token, state: _ScopeState) -> Any:
        stack = self._stack()
        if key in stack:
            raise CircularDependencyError(key, (*stack[stack.index(key) :], key))
        descriptor, cached = self._lookup(key, state)
        if descriptor is None:
            return cached
        lifetime = descriptor.lifetime
        cacheable = lifetime is ServiceLifetime.SINGLETON or (lifetime is ServiceLifetime.SCOPED and state.cache_scoped)
        if not cacheable:
            return self._construct(descriptor, key, state, stack)
        with self._lock:
            build_lock = self._build_locks.setdefault(key, threading.Lock())
        with build_lock:
            descriptor, cached = self._lookup(key, state)
            return cached if descriptor is None else self._construct(descriptor, key, state, stack)

    def _construct(self, descriptor: ServiceDescriptor, key: Token, state: _ScopeState, stack: list[Any]) -> Any:
        stack.append(key)
        try:
            args = self._build_args(descriptor, state)
            try:
                instance = descriptor.factory(*args)
            except ServiceError:
                raise
            except Exception as exc:  # noqa: BLE001 工厂异常统一包装为解析错误并保留原始因果
                raise ServiceResolutionError(
                    f"failed to create service {_token_label(key)}: {exc}", token=key, chain=tuple(stack)
                ) from exc
            self._store_instance(descriptor, instance, state)
            return instance
        finally:
            stack.pop()

    def _build_args(self, descriptor: ServiceDescriptor, state: _ScopeState) -> list[Any]:
        if descriptor.dependencies is not None:
            return [self._resolve_key(dep, state) for dep in descriptor.dependencies]
        try:
            signature = inspect.signature(descriptor.factory)
        except (TypeError, ValueError) as exc:
            raise ServiceResolutionError(
                f"cannot inspect factory for service {_token_label(descriptor.token)}: {exc}",
                token=descriptor.token,
                chain=tuple(self._stack()),
            ) from exc
        args: list[Any] = []
        for name, param in signature.parameters.items():
            if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD) or (
                param.default is not inspect.Parameter.empty
            ):
                continue
            token = self._pick_token(param)
            if token is None:
                raise ServiceResolutionError(
                    f"cannot resolve parameter {name!r} (annotation={param.annotation!r})"
                    f" for service {_token_label(descriptor.token)}",
                    token=descriptor.token,
                    chain=(*self._stack(), f"<param:{name}>"),
                )
            args.append(self._resolve_key(token, state))
        return args

    def _pick_token(self, param: inspect.Parameter) -> Token | None:
        candidates = [param.name]
        annotation = param.annotation
        if annotation is not inspect.Parameter.empty and annotation is not None:
            candidates.insert(0, annotation if not isinstance(annotation, str) else annotation or param.name)
        with self._lock:
            for candidate in candidates:
                try:
                    if candidate in self._descriptors:
                        return _validate_token(candidate)
                except TypeError:
                    continue
        return None

    def _store_instance(self, descriptor: ServiceDescriptor, instance: Any, state: _ScopeState) -> None:
        with self._lock:
            if descriptor.lifetime is ServiceLifetime.SINGLETON:
                self._singletons[descriptor.token] = instance
                if descriptor.dispose is not None:
                    self._singleton_disposals[descriptor.token] = (instance, descriptor.dispose)
                    self._singleton_order.append(descriptor.token)
            elif descriptor.lifetime is ServiceLifetime.SCOPED and state.cache_scoped:
                if state.closed:
                    raise ServiceError("service scope is closed")
                state.cache[descriptor.token] = instance
                if descriptor.dispose is not None:
                    state.disposals.append((instance, descriptor.dispose))

    def _resolve_all_for_scope(self, tag: Any, state: _ScopeState) -> list[Any]:
        if not isinstance(tag, str) or not tag.strip():
            raise ServiceError("service tag must be a non-empty string")
        with self._lock:
            if state.closed:
                raise ServiceError("service scope is closed")
            keys = [key for key, desc in self._descriptors.items() if _tag_matches(desc.metadata, tag)]
        return [self._resolve_key(key, state) for key in keys]

    def _dispose_one(self, instance: Any, callback: Callable[[Any], None]) -> None:
        try:
            callback(instance)
        except Exception:  # noqa: BLE001 单个 dispose 失败不得阻断其他实例释放
            logger.exception("service dispose failed: instance=%r", instance)

    def _dispose_state(self, state: _ScopeState) -> None:
        state.closed = True
        entries, state.disposals = list(state.disposals), []
        state.cache.clear()
        for instance, callback in reversed(entries):
            self._dispose_one(instance, callback)

    def _drop_singleton(self, key: Token, *, dispose: bool) -> None:
        self._singletons.pop(key, None)
        entry = self._singleton_disposals.pop(key, None)
        self._singleton_order = [item for item in self._singleton_order if item != key]
        if dispose and entry is not None:
            self._dispose_one(*entry)

    def clear(self) -> None:
        """释放全部单例（逆序 dispose，异常隔离）并清空注册表与根作用域缓存。"""
        with self._lock:
            for key in reversed(list(self._singleton_order)):
                entry = self._singleton_disposals.pop(key, None)
                if entry is not None:
                    self._dispose_one(*entry)
            self._singleton_order.clear()
            self._singletons.clear()
            self._dispose_state(self._root_state)
            self._root_state = _ScopeState(cache_scoped=False)
            self._descriptors.clear()

    def reset(self) -> None:
        self.clear()

    def create_scope(self) -> "ServiceScope":
        """创建作用域（共享容器单例，独立 scoped 缓存）。"""
        return ServiceScope(self)

    def _resolve_for_scope(self, token: Any, state: _ScopeState, default: Any = _MISSING) -> Any:
        with self._lock:
            if state.closed:
                raise ServiceError("service scope is closed")
            key = _validate_token(token)
            if key not in self._descriptors:
                if default is not _MISSING:
                    return default
                raise ServiceNotRegisteredError(key)
        return self._resolve_key(key, state)

    @contextmanager
    def override(
        self,
        token: Any,
        factory: Any,
        *,
        lifetime: Any = ServiceLifetime.SINGLETON,
        dependencies: Any = None,
    ) -> Iterator["ServiceContainer"]:
        """临时替换服务（测试 / 热替换），退出恢复原描述符与缓存。"""
        descriptor = _build_descriptor(token, factory, lifetime, dependencies, None)
        key = descriptor.token
        with self._lock:
            previous_descriptor = self._descriptors.get(key)
            previous_cached = key in self._singletons
            previous_value = self._singletons.get(key)
            previous_disposal = self._singleton_disposals.get(key)
            previous_order = self._singleton_order.index(key) if key in self._singleton_order else None
            self._drop_singleton(key, dispose=False)
            self._descriptors[key] = descriptor
        try:
            yield self
        finally:
            with self._lock:
                if previous_descriptor is not None:
                    self._descriptors[key] = previous_descriptor
                else:
                    self._descriptors.pop(key, None)
                self._drop_singleton(key, dispose=True)
                if previous_cached:
                    self._singletons[key] = previous_value
                    if previous_disposal is not None:
                        self._singleton_disposals[key] = previous_disposal
                        index = len(self._singleton_order) if previous_order is None else previous_order
                        self._singleton_order.insert(min(index, len(self._singleton_order)), key)


class ServiceScope:
    """依赖注入作用域：共享父容器单例，独立 scoped 缓存，退出释放本作用域实例。"""

    def __init__(self, container: ServiceContainer) -> None:
        self._container = container
        self._state = _ScopeState()

    @property
    def closed(self) -> bool:
        return self._state.closed

    def __enter__(self) -> "ServiceScope":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> Literal[False]:
        self.dispose()
        return False

    def resolve(self, token: Any, *, default: Any = _MISSING) -> Any:
        return self._container._resolve_for_scope(token, self._state, default)

    def try_resolve(self, token: Any, default: Any = None) -> Any:
        return self._container._resolve_for_scope(token, self._state, default)

    def has(self, token: Any) -> bool:
        return self._container.has(token)

    def resolve_all(self, tag: Any) -> list[Any]:
        return self._container._resolve_all_for_scope(tag, self._state)

    def create_scope(self) -> "ServiceScope":
        return ServiceScope(self._container)

    def dispose(self) -> None:
        with self._container._lock:
            self._container._dispose_state(self._state)


_DEFAULT_LOCK = threading.RLock()
_DEFAULT_CONTAINER: ServiceContainer | None = None


def get_container() -> ServiceContainer:
    """获取进程级默认容器（懒创建）。"""
    global _DEFAULT_CONTAINER
    with _DEFAULT_LOCK:
        if _DEFAULT_CONTAINER is None:
            _DEFAULT_CONTAINER = ServiceContainer()
        return _DEFAULT_CONTAINER


def reset_container() -> None:
    """重置进程级默认容器（释放全部服务并丢弃容器实例；幂等）。"""
    global _DEFAULT_CONTAINER
    with _DEFAULT_LOCK:
        container, _DEFAULT_CONTAINER = _DEFAULT_CONTAINER, None
    if container is not None:
        container.clear()
