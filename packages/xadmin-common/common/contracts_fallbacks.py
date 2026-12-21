#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""契约摘包空实现的基础类型与构造器（从 common/contracts.py 拆出，保持单文件预算）。"""

from collections.abc import Callable, Iterator
from typing import Any


class PackageDisabledError(RuntimeError):
    """被摘除包的能力被真实调用（提供方包在 ``PACKAGE_DISABLE`` 中，空实现无法直通）。

    仅「实例化 / 调用即抛」的客户端替身与表外兜底占位对象会抛出，消息含契约名与被摘包
    id；它不是任何被替换异常契约的子类，消费方既有的 ``except`` 分支吞不掉它。
    """


class _ContractAbsentError(Exception):
    """被摘包异常契约的替身：内核任何路径都不抛出它，消费方的 ``except`` 恒不命中。

    仅用于异常类由被摘包定义的契约名；内核自己定义、仅经被摘包再导出的异常不能用（内核
    照常抛出，替身会让既有 ``except`` 失配）。
    """


class _PackageDisabledClient:
    """被摘包的客户端 / 工厂契约替身：实例化或调用即抛，不触碰被摘包代码。"""

    _disabled_package: str

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise PackageDisabledError(_disabled_message(type(self).__name__, self._disabled_package))


class _UnregisteredEmptyImplementation:
    """空实现表未登记时的兜底占位：取属性 / 调用 / 求布尔即抛，其余运算按类型报 TypeError。

    守护用例保证提供方根包不是内核包的契约名都已登记；走到这里说明有包被摘除却没有
    定义空实现——必须显式失败，不能静默成 None。
    """

    def __init__(self, contract: str, package: str) -> None:
        self._contract = contract
        self._package = package

    def _fail(self) -> PackageDisabledError:
        return PackageDisabledError(
            _disabled_message(self._contract, self._package)
            + "，且未在 common/contracts.py 的 _PACKAGE_DISABLED_PROVIDERS 登记空实现"
        )

    def __getattr__(self, name: str) -> Any:
        raise self._fail()

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        raise self._fail()

    def __bool__(self) -> bool:
        raise self._fail()


class _NoSmsBackends:
    """短信供应商枚举的空实现：与真实 ``BACKENDS``（Django ``TextChoices``）同读面、零成员。

    消费面（settings 的短信序列化器与视图）只读 ``choices``，序列化器另以 ``BACKENDS.ALIBABA``
    作字段缺省值：供应商为空 → 后端列表为空、任何 category 都报未知供应商，「供应商不可用」类逻辑自然降级。
    """

    @property
    def choices(self) -> list[tuple[str, str]]:
        return []

    @property
    def values(self) -> list[str]:
        return []

    def __contains__(self, item: object) -> bool:
        return False

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 0

    def __getattr__(self, name: str) -> Any:
        # 枚举成员恒为大写标识符：成员访问 = 该供应商不可用，返回 None 而不抛——抛
        # AttributeError 会在 URLConf 装配期（序列化器模块 import）拖垮启动；其余未知
        # 属性照常 AttributeError，不掩盖拼写错误
        if name.isupper():
            return None
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


def _disabled_message(contract: str, package: str) -> str:
    return (
        f"契约 {contract} 的提供方包 {package} 已被 PACKAGE_DISABLE 摘除，能力不可用"
        "（contract provider package is disabled）"
    )


def _disabled_client(name: str, package: str) -> type[Any]:
    """生成以契约名命名的客户端 / 工厂替身类（日志与回显能直接定位契约名）。"""
    return type(
        name,
        (_PackageDisabledClient,),
        {
            "__module__": __name__,
            "__doc__": f"契约 {name} 的空实现：提供方包 {package} 已被摘除，实例化或调用即抛 PackageDisabledError。",
            "_disabled_package": package,
        },
    )


class _DisabledModelMeta(type):
    """被摘包模型类的元类：属性访问即抛 PackageDisabledError（不静默成 None）。"""

    _disabled_package: str

    def __getattr__(cls, name: str) -> Any:
        raise PackageDisabledError(_disabled_message(cls.__name__, cls._disabled_package))


def _disabled_model(name: str, package: str) -> type[Any]:
    """被摘包模型契约的空实现：访问 / 实例化即抛 PackageDisabledError。"""

    return _DisabledModelMeta(
        name,
        (),
        {
            "__module__": __name__,
            "__doc__": f"契约 {name} 的空实现：提供方包 {package} 已被摘除，模型不可用。",
            "_disabled_package": package,
        },
    )


def _constant(value: Any) -> Callable[[str, str], Any]:
    """空实现与被摘包 id 无关时用的常量构造器（保持表的构造器签名统一）。"""
    return lambda name, package: value


def _identity_service_contract(name: str, package: str) -> Any:
    """应用授权/配额告警的摘包回落：与 enforce_application_grant 同侧，仍走身份域实现（不触碰被摘包）。"""
    from importlib import import_module

    return getattr(import_module("identity.services"), name)
