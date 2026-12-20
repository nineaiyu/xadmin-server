#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""模块组合签名：对「当前生效的已启用模块集合」做稳定哈希（前后端同算法）。"""

import hashlib
from typing import Any


def module_signature_from_pairs(pairs: Any) -> str:
    """对 ``(module_id, level)`` 序列计算签名（纯函数，便于前后端同向量核对）。"""

    lines = sorted(f"{module_id}:{level}" for module_id, level in pairs)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]


def module_combination_signature(resolution: Any = None) -> str:
    """``sha256("\\n".join(sorted(f"{id}:{level}")))[:16]``（前后端同一实现）。"""

    from .registry import module_index, resolve_modules

    resolution = resolution or resolve_modules()
    index = module_index()
    return module_signature_from_pairs(
        (module_id, index[module_id].level) for module_id in resolution.enabled if module_id in index
    )
