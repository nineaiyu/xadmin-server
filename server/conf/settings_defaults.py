#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""服务器配置默认值（安全/功能/业务配置字典）。

与 defaults.py（通用/基础 + 三方库域）的物理分离是**有意设计**（已评估否决
合并）：两者都经 ``server/conf/config.py`` 并入同一 ``Config.defaults``，运行期
热更不区分来源文件，合并无行为收益；分离保住产品/安全键与基础设施键各自的
评审节奏，键不重叠由 ``test_config_defaults_single_source`` 守护。

本文件按注释分区再拆为同目录三个模块（安全 / 业务与运维 / 验证码），此处仍按
原顺序合并为单一 ``SETTINGS_CONFIG`` 导出——导入路径与键顺序均不变：

- ``settings_defaults_security``：密码 / 会话 / 登录 / 上传 / 资源告警阈值；
- ``settings_defaults_product``：站点 / 权限开关 / 导入导出 / 审批 / 文件与媒体 /
  审计等业务键，以及运行期系统配置（日志保留 / 慢请求 / 保留期）默认值；
- ``settings_defaults_captcha``：验证码题型 / 票据 / 风险分级 / 观测 / 告警阈值。
"""

from .settings_defaults_captcha import CAPTCHA_CONFIG
from .settings_defaults_product import PRODUCT_CONFIG, RUNTIME_CONFIG
from .settings_defaults_security import SECURITY_CONFIG

SETTINGS_CONFIG = {
    **SECURITY_CONFIG,
    **PRODUCT_CONFIG,
    **CAPTCHA_CONFIG,
    **RUNTIME_CONFIG,
}
