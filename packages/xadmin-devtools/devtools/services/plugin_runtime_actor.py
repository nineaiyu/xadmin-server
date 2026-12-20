#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""生命周期调用 actor 关键字参数辅助（None 不传，兼容既有单参桩与旧签名）."""

from __future__ import annotations

from typing import Any


def with_actor(actor: Any) -> dict[str, Any]:
    """构造传给运行时管理器方法的 actor 关键字参数：``None`` 时返回空字典（不改变调用形态）."""

    return {"actor": actor} if actor is not None else {}
