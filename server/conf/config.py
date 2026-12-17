#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""配置对象：默认值合并 + 类型转换 + 取值回退链。"""

import json
import logging
import os
from collections.abc import Callable
from functools import lru_cache
from importlib import import_module
from typing import Any

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
#: 显式配置覆盖环境变量（JSON 对象，最高优先级；用于 dev up 独立库等受控进程注入）
CONFIG_OVERRIDES_ENV = "XADMIN_CONFIG_OVERRIDES"

logger = logging.getLogger("xadmin.conf")


@lru_cache(maxsize=8)
def _parse_config_overrides(raw: str) -> dict[str, Any]:
    """解析 ``XADMIN_CONFIG_OVERRIDES``（非法 JSON / 非对象告警并忽略，不阻断配置读取）。"""
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("%s 不是合法 JSON，已忽略", CONFIG_OVERRIDES_ENV)
        return {}
    if not isinstance(parsed, dict):
        logger.warning("%s 必须是 JSON 对象，已忽略", CONFIG_OVERRIDES_ENV)
        return {}
    return parsed


def import_string(dotted_path: str) -> Any:
    try:
        module_path, class_name = dotted_path.rsplit(".", 1)
    except ValueError as err:
        raise ImportError(f"{dotted_path} doesn't look like a module path") from err

    module = import_module(module_path)

    try:
        return getattr(module, class_name)
    except AttributeError as err:
        raise ImportError(f'Module "{module_path}" does not define a "{class_name}" attribute/class') from err


class DoesNotExist(Exception):
    pass


from .defaults import BASE_CONFIG, LIBS_CONFIG
from .settings_defaults import SETTINGS_CONFIG


class Config(dict[str, Any]):
    base = BASE_CONFIG
    libs = LIBS_CONFIG
    settings = SETTINGS_CONFIG

    defaults = {
        "API_LOG_ENABLE": True,
        # 忽略日志记录, 支持model 或者 request_path, 不支持正则
        "API_LOG_IGNORE": {
            "audit.OperationLog": ["GET"],
            "/api/common/api/health": ["GET"],
        },
        "API_LOG_METHODS": ["POST", "DELETE", "PUT", "PATCH"],
        "API_MODEL_MAP": {
            "/api/identity/refresh": "Token刷新",
            "/api/flower": "定时任务",
        },
    }
    defaults.update(base)
    defaults.update(libs)
    defaults.update(settings)
    old_config_map: dict[str, str] = {}

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)

    @staticmethod
    def _infer_scalar(v: Any) -> Any:
        """无类型参照时的字面量推断（仅环境变量注入路径使用）。

        当前 None 默认值键均为数值语义（AI_TOP_P / AI_FREQUENCY_PENALTY /
        AI_PRESENCE_PENALTY / AI_SEED），按 int → float → 原样推断；
        非数值串保持字符串，不做 bool 猜测（无此语义的键）。
        """
        if not isinstance(v, str):
            return v
        text = v.strip()
        if not text:
            return v
        try:
            return int(text)
        except ValueError:
            pass
        try:
            return float(text)
        except ValueError:
            pass
        return v

    def convert_type(self, k: str, v: Any) -> Any:
        default_value = self.defaults.get(k)
        if default_value is None:
            # 默认值为 None 的键（语义 = 未配置）：环境变量注入时无类型参照，
            # 按数值字面量推断，否则 "0.9" 会以字符串形态进入消费侧
            # （AI 采样参数下发即成非数值）
            return self._infer_scalar(v)
        tp: Callable[[Any], Any] = type(default_value)
        # bool：接受 true/1/yes/on（历史实现只认 true/1，yes/on 被静默关闭）
        if tp is bool:
            if isinstance(v, bool):
                return v
            text = str(v).strip().lower()
            if text in ("true", "1", "yes", "on"):
                return True
            if text in ("false", "0", "no", "off", ""):
                return False
            return default_value
        if tp in (list, dict, tuple) and isinstance(v, str):
            text = v.strip()
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                if tp in (list, tuple):
                    items = [item.strip() for item in text.split(",") if item.strip()]
                    return tuple(items) if tp is tuple else items
                return v
            if tp is tuple:
                return tuple(parsed) if isinstance(parsed, list) else default_value
            return parsed if isinstance(parsed, tp) else default_value

        try:
            if tp in [list, dict]:
                v = json.loads(v)
            else:
                v = tp(v)
        except Exception:  # noqa: BLE001 类型转换失败保留原值（宽松读取，坏配置不阻断配置读取）
            pass
        return v

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} {dict.__repr__(self)}>"

    def get_from_config(self, item: str) -> Any:
        try:
            value = super().__getitem__(item)
        except KeyError:
            value = None
        return value

    def get_from_env(self, item: str) -> Any:
        value = os.environ.get(item, None)
        if value is not None:
            value = self.convert_type(item, value)
        return value

    def get_from_overrides(self, item: str) -> Any:
        raw = os.environ.get(CONFIG_OVERRIDES_ENV, "").strip()
        if not raw:
            return None
        overrides = _parse_config_overrides(raw)
        if item not in overrides or overrides[item] is None:
            return None
        return self.convert_type(item, overrides[item])

    def get(self, item: str, default: Any = None) -> Any:
        # 显式覆盖（最高优先级；仅显式设置 XADMIN_CONFIG_OVERRIDES 时生效）
        override = self.get_from_overrides(item)
        if override is not None:
            return override
        # 再从配置文件中获取
        value = self.get_from_config(item)
        if value is None:
            value = self.get_from_env(item)

        # 因为要递归，所以优先从上次返回的递归中获取
        if default is None:
            default = self.defaults.get(item)
        if value is None and item in self.old_config_map:
            return self.get(self.old_config_map[item], default)
        if value is None:
            value = default
        return value

    def __getitem__(self, item: str) -> Any:
        return self.get(item)

    def __getattr__(self, item: str) -> Any:
        return self.get(item)
