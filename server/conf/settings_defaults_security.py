#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""安全类配置默认值（密码 / 会话 / 登录 / 上传 / 资源告警阈值）。

从 settings_defaults.py 按注释分区拆出的独立域：安全键的评审节奏与业务/运维键不同，
拆分后各文件规模受控，主默认值文件也不再贴近单文件行数门禁。键集合、值与相对顺序
保持原文件口径，由 settings_defaults.py 按原顺序合并为单一 SETTINGS_CONFIG 导出。
"""

SECURITY_CONFIG = {
    # 密码安全配置
    "SECURITY_PASSWORD_MIN_LENGTH": 10,
    "SECURITY_ADMIN_USER_PASSWORD_MIN_LENGTH": 6,
    "SECURITY_PASSWORD_UPPER_CASE": True,
    "SECURITY_PASSWORD_LOWER_CASE": False,
    "SECURITY_PASSWORD_NUMBER": True,
    "SECURITY_PASSWORD_SPECIAL_CHAR": False,
    # 泄露密码库校验（内置离线弱口令清单，命中即拒绝；改密/注册/重置等链路接入；
    # 2026-09-12 灰度转正：评审确认开启，误伤反馈走 settings/data/leak_passwords.txt 清单维护）
    "SECURITY_PASSWORD_LEAK_CHECK_ENABLED": True,
    # 密码历史：最近 N 次不可复用（改密/重置时留存哈希；0 = 关闭校验；
    # 2026-09-12 灰度转正：评审确认 N=3）
    "SECURITY_PASSWORD_HISTORY_COUNT": 3,
    # 密码有效期（天数，超期登录被拒并提示改密；0 = 永不过期。
    # 存量用户 date_password_updated 为空 = 宽限期不拦截，改密后开始计时；
    # 2026-09-12 灰度转正：评审确认 90 天）
    "SECURITY_PASSWORD_EXPIRATION_DAYS": 90,
    # AES 旧格式（Salted__）解密灰度开关：默认开启保持存量前端兼容；
    # 确认全量用户已升级至 v2 优先前端后可关闭，关闭后旧格式一律按非法输入拒绝（返回空串）
    "SECURITY_AES_V1_DECRYPT_ENABLED": True,
    # HTTPS 部署安全头（默认关闭 = 现有 HTTP 直连部署零影响）：
    # 开启后强制 Secure Cookie（Session/CSRF）+ HSTS（1 年，含子域/preload）+ nosniff。
    # 仅在 TLS 终止于反向代理/网关且对外入口为 HTTPS 时开启
    "SECURITY_HTTPS_ENABLED": False,
    # 是否由 Django 把 HTTP 请求 301 重定向到 HTTPS。
    # 仅当代理层（HTTP 反代）会正确传递 X-Forwarded-Proto: https 时才可开启；
    # 纯 TCP stream 代理（内置 nginx 默认形态）下开启会造成重定向循环，保持关闭
    "SECURITY_HTTPS_REDIRECT_ENABLED": False,
    # 用户登录限制的规则
    "SECURITY_LOGIN_LIMIT_COUNT": 7,
    "SECURITY_LOGIN_LIMIT_TIME": 30,  # Unit: minute
    "SECURITY_CHECK_DIFFERENT_CITY_LOGIN": True,
    # 新设备/新 IP 登录提醒（异常登录提醒第二维度，与异地城市提醒互补；默认关闭渐进启用）
    "SECURITY_ABNORMAL_LOGIN_ALERT_ENABLED": False,
    "SECURITY_LOGIN_BASELINE_DAYS": 30,  # 判定基线窗口（近 N 天成功登录历史）
    # 登录IP限制的规则
    "SECURITY_LOGIN_IP_BLACK_LIST": [],
    "SECURITY_LOGIN_IP_WHITE_LIST": [],
    "SECURITY_LOGIN_IP_LIMIT_COUNT": 50,
    "SECURITY_LOGIN_IP_LIMIT_TIME": 30,  # Unit: minute
    # 登陆规则
    "SECURITY_LOGIN_ACCESS_ENABLED": True,
    "SECURITY_LOGIN_CAPTCHA_ENABLED": True,
    "SECURITY_LOGIN_ENCRYPTED_ENABLED": True,
    "SECURITY_LOGIN_TEMP_TOKEN_ENABLED": True,
    "SECURITY_LOGIN_BY_EMAIL_ENABLED": True,
    "SECURITY_LOGIN_BY_SMS_ENABLED": False,
    "SECURITY_LOGIN_BY_BASIC_ENABLED": True,
    # 登录态 token 的 HttpOnly Cookie 承载开关（Bearer/PAT 双读兼容；上线/回滚口径见 config_example.yml）
    "AUTH_COOKIE_HTTPONLY": False,
    # 注册规则
    "SECURITY_REGISTER_ACCESS_ENABLED": True,
    "SECURITY_REGISTER_CAPTCHA_ENABLED": True,
    "SECURITY_REGISTER_ENCRYPTED_ENABLED": True,
    "SECURITY_REGISTER_TEMP_TOKEN_ENABLED": True,
    "SECURITY_REGISTER_BY_EMAIL_ENABLED": True,
    "SECURITY_REGISTER_BY_SMS_ENABLED": False,
    # 忘记密码规则
    "SECURITY_RESET_PASSWORD_ACCESS_ENABLED": True,
    "SECURITY_RESET_PASSWORD_CAPTCHA_ENABLED": True,
    "SECURITY_RESET_PASSWORD_TEMP_TOKEN_ENABLED": True,
    "SECURITY_RESET_PASSWORD_ENCRYPTED_ENABLED": True,
    "SECURITY_RESET_PASSWORD_BY_EMAIL_ENABLED": True,
    "SECURITY_RESET_PASSWORD_BY_SMS_ENABLED": False,
    # 邀请激活密码传输加密（前端激活页提交 AESCipherV2(邀请令牌原文) 加密串，密钥契约与
    # 注册/忘记密码一致）：开启时激活提交的密码必须解密成功，解密失败/明文为空按受控口径
    # 拒绝；脚本/E2E 等按明文提交密码的场景可关闭（关闭后按明文接收）
    "SECURITY_INVITE_ENCRYPTED_ENABLED": True,
    # 绑定邮箱
    "SECURITY_BIND_EMAIL_ACCESS_ENABLED": False,
    "SECURITY_BIND_EMAIL_CAPTCHA_ENABLED": True,
    "SECURITY_BIND_EMAIL_TEMP_TOKEN_ENABLED": True,
    "SECURITY_BIND_EMAIL_ENCRYPTED_ENABLED": True,
    # 绑定手机
    "SECURITY_BIND_PHONE_ACCESS_ENABLED": False,
    "SECURITY_BIND_PHONE_CAPTCHA_ENABLED": True,
    "SECURITY_BIND_PHONE_TEMP_TOKEN_ENABLED": True,
    "SECURITY_BIND_PHONE_ENCRYPTED_ENABLED": True,
    # 管理端建号密码传输加密（前端建号表单提交 AESCipherV2(username) 加密串）：
    # 开启时建号密码必须解密成功，解密失败直接拒绝并补审计，不再把密文/明文误落；
    # 导入/脚本/E2E 等按明文提交密码的场景可关闭（关闭后保持解密失败回退明文的兼容行为）
    "SECURITY_USER_PASSWORD_ENCRYPTED_ENABLED": True,
    # 临时令牌（tmp_token）独立时效（秒）：登录/注册/重置/绑定加密握手共用
    "SECURITY_TEMP_TOKEN_EXPIRE": 600,
    # MFA / 敏感操作二次验证
    "SECURITY_MFA_CONFIRM_ENABLED": True,  # 敏感操作二次验证总开关
    "SECURITY_MFA_CONFIRM_BACKENDS": ["otp", "sms", "email", "password", "passkey"],  # 允许的验证方式
    "SECURITY_MFA_VERIFY_TTL": 3600,  # MFA 方式确认有效期（秒）
    "SECURITY_MFA_PASSWORD_CONFIRM_TTL": 300,  # 密码方式确认有效期（秒）
    "SECURITY_MFA_LOGIN_PROTECT_ENABLED": True,  # 绑定 OTP 的用户登录时强制二次验证
    "SECURITY_MFA_LOGIN_TOKEN_TTL": 300,  # 登录 MFA 临时令牌有效期（秒）
    "SECURITY_MFA_OTP_VALID_WINDOW": 1,  # OTP 容错窗口（前后各 N 个周期）
    "SECURITY_MFA_OTP_ISSUER": "XAdmin",  # OTP 绑定 URI 中的签发方名称
    # 认证方式策略：全局允许的验证方式白名单（空 = 全部启用后端）；
    # 角色级/用户级配置只能在此基础上继续收窄
    "SECURITY_MFA_METHODS": [],
    # 账号安全风险巡检：长期未改密 / 长期未登录判定天数（0 = 关闭该项）
    "SECURITY_PASSWORD_STALE_DAYS": 180,
    "SECURITY_ACCOUNT_IDLE_DAYS": 90,
    # 超管数量异常阈值（超过即产生风险项；0 = 关闭该项）
    "SECURITY_SUPERUSER_MAX_COUNT": 5,
    # 登录并发会话上限（0 = 不限）：超限时踢掉最久未活跃的会话
    "SECURITY_LOGIN_MAX_SESSIONS": 0,
    # 上传安全策略：扩展名黑名单（默认拒绝可执行 / 脚本类）与白名单
    # （白名单非空时只允许名单内扩展名；两者同时命中时黑名单优先，fail-closed）
    "SECURITY_UPLOAD_BLOCK_EXTENSIONS": [
        "exe",
        "dll",
        "com",
        "scr",
        "msi",
        "bat",
        "cmd",
        "ps1",
        "sh",
        "bash",
        "php",
        "phtml",
        # 浏览器可执行/内联渲染的类型：配合 /media 下发即成同源存储型 XSS
        "html",
        "htm",
        "xhtml",
        "svg",
        "svgz",
        "xml",
        "xsl",
        "xslt",
        "jsp",
        "jspx",
        "asp",
        "aspx",
        "war",
        "jar",
        "py",
        "rb",
        "pl",
        "cgi",
    ],
    "SECURITY_UPLOAD_ALLOW_EXTENSIONS": [],
    # 文件访问审计：访问日志保留天数（审计口径统一清理）
    "FILE_ACCESS_LOG_KEEP_DAYS": 180,
    # 资源告警阈值（check_server_performance_period 周期检查，超标时邮件/站内信通知超管）
    "SECURITY_MONITOR_DISK_USED_MAX": 80,  # 磁盘使用率阈值（%）
    "SECURITY_MONITOR_MEMORY_USED_MAX": 85,  # 内存使用率阈值（%）
    "SECURITY_MONITOR_CPU_PERCENT_MAX": 80,  # CPU 使用率阈值（%）
    "SECURITY_MONITOR_CPU_LOAD_MAX": 5,  # 单核 CPU 负载阈值
}
