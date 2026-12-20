#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包注册表自检条目（doctor 消费；口径与 plugin_doctor / ops_doctor 同构）。

对当前进程可发现的全部包记录（已安装 app 的 ``xadmin.json``、入口点与官方包清单）做
注册表级校验：清单字段合法性、package / 模块 id 冲突、包依赖与模块依赖解析、契约提供方
解析、模块依赖环。只读清单与 app 配置，不访问数据库。

0 问题输出 PASS；有问题输出 FAIL 并列出问题码与逐条明细入口（``xadmin package validate``）。
"""

from typing import Any

from common.core.package import Problem, discover_package_records, validate_package_registry
from common.plugin_sdk import PLUGIN_SDK_VERSION
from system.utils.platform.report_marks import FAIL, PASS


def package_registry_summary() -> tuple[int, list[Problem]]:
    """发现全部包记录并做注册表级校验，返回 ``(包数, 问题列表)``；不访问数据库。"""

    records = discover_package_records()
    discovery_problems = list(getattr(records, "problems", []))
    problems = [*discovery_problems, *validate_package_registry(records, sdk_backend_version=PLUGIN_SDK_VERSION)]
    return len(records), problems


def report_package_registry(report: Any) -> None:
    """包注册表自检输出：0 错误 PASS，有错误 FAIL 并点名问题码与修复入口。"""

    count, problems = package_registry_summary()
    errors = [problem for problem in problems if problem.severity != "warning"]
    warnings = [problem for problem in problems if problem.severity == "warning"]
    if not errors:
        if warnings:
            codes = "、".join(sorted({problem.code for problem in warnings}))
            report(PASS, "包注册表", f"{count} 个包清单校验通过（告警 {len(warnings)} 个：{codes}）")
            return
        report(PASS, "包注册表", f"{count} 个包清单校验通过（问题 0 个）")
        return
    codes = "、".join(sorted({problem.code for problem in errors}))
    report(
        FAIL,
        "包注册表",
        f"{count} 个包发现 {len(errors)} 个问题（问题码：{codes}）",
        "python manage.py xadmin package validate 查看逐条明细并修正对应 xadmin.json 清单",
    )
