#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内置包目录：内置 xadmin app 的单一事实源（装配顺序与 legacy 认领面共用）。

Django settings 的 INSTALLED_APPS 核心内置段与 unified package 注册表的
legacy 内置 app 清单都从这里派生，避免两处各写一份 app 列表而漂移。
后续各内置 app 自带 ``xadmin.json`` 后，本目录将被清单取代并移除。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BuiltinAppSpec:
    """一条内置 app 声明（label + AppConfig 路径 + 是否参与核心装配）。"""

    label: str
    app_config: str
    core_assembly: bool = True


#: 17 个内置 app；前 15 个按核心装配顺序排列，demo / demo_seed 由条件装配单独处理
BUILTIN_APP_SPECS: tuple[BuiltinAppSpec, ...] = (
    BuiltinAppSpec("identity", "identity.apps.IdentityConfig"),
    BuiltinAppSpec("file", "file.apps.FileConfig"),
    BuiltinAppSpec("audit", "audit.apps.AuditConfig"),
    BuiltinAppSpec("task", "task.apps.TaskConfig"),
    BuiltinAppSpec("system", "system.apps.SystemConfig"),
    BuiltinAppSpec("approval", "approval.apps.ApprovalConfig"),
    BuiltinAppSpec("ai", "ai.apps.AiConfig"),
    BuiltinAppSpec("dataset", "dataset.apps.DatasetConfig"),
    BuiltinAppSpec("settings", "settings.apps.SettingsConfig"),
    BuiltinAppSpec("mfa", "mfa.apps.MfaConfig"),
    BuiltinAppSpec("notifications", "notifications.apps.NotificationsConfig"),
    BuiltinAppSpec("captcha", "captcha.apps.CaptchaConfig"),
    BuiltinAppSpec("message", "message.apps.MessageConfig"),
    BuiltinAppSpec("integrations", "integrations.apps.IntegrationsConfig"),
    BuiltinAppSpec("devtools", "devtools.apps.DevtoolsConfig"),
    BuiltinAppSpec("demo", "demo.apps.DemoConfig", core_assembly=False),
    BuiltinAppSpec("demo_seed", "demo_seed.apps.DemoSeedConfig", core_assembly=False),
)

#: 核心装配段（INSTALLED_APPS 内置 app 部分，顺序即装配顺序）
BUILTIN_CORE_APP_CONFIGS: tuple[str, ...] = tuple(spec.app_config for spec in BUILTIN_APP_SPECS if spec.core_assembly)

#: 内置 app label 清单（排序稳定，供 legacy 内置认领面使用）
BUILTIN_APP_LABELS: tuple[str, ...] = tuple(sorted(spec.label for spec in BUILTIN_APP_SPECS))


def builtin_app_config(label: str) -> str:
    """按 app label 取内置 AppConfig 路径（未知 label 抛 KeyError）。"""

    for spec in BUILTIN_APP_SPECS:
        if spec.label == label:
            return spec.app_config
    raise KeyError(label)
