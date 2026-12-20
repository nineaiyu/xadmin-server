# -*- coding: utf-8 -*-
"""子进程沙箱测试目标函数（``test_sandbox.py`` 经模块路径导入，勿改名 / 删函数）。"""

import os
import time


def echo(payload=None):
    return payload


def add_one(payload=None):
    return {"value": payload + 1}


def no_payload():
    return "no-args"


def always_fail(payload=None):
    raise ValueError(f"boom: {payload}")


def slow(payload=None):
    time.sleep(5)
    return "late"


def crash(payload=None):
    os._exit(3)


def import_host_core(payload=None):
    import common  # noqa: F401 测试宿主导入拦截

    return "imported"


def non_json(payload=None):
    return object()


def env_value(payload=None):
    return os.environ.get(str(payload), "")


def sum_values(*values):
    return {"total": sum(values), "count": len(values)}


def join_parts(left, right, *, sep="-"):
    return f"{left}{sep}{right}"


def keyword_sum(*, first=0, second=0):
    return first + second


class Calculator:
    def double(self, payload=None):
        return payload * 2

    def combine(self, base, addend=0, *, factor=1):
        return (base + addend) * factor
