#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""datamask 数据脱敏域对外契约门面（PEP 562 惰性再导出）。"""

from typing import TYPE_CHECKING, Any

__all__ = ["DataMaskRule", "get_mask_rules", "invalid_mask_cache"]

_LAZY_EXPORTS = {
    "DataMaskRule": "datamask.models",
    "get_mask_rules": "datamask.mask_rules",
    "invalid_mask_cache": "datamask.mask_rules",
}

if TYPE_CHECKING:
    from datamask.mask_rules import get_mask_rules as get_mask_rules  # noqa: F401
    from datamask.mask_rules import invalid_mask_cache as invalid_mask_cache  # noqa: F401
    from datamask.models import DataMaskRule as DataMaskRule  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        value = getattr(import_module(module_path), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
