#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""服务器配置默认值（安全/功能/业务配置字典）。

与 defaults.py（通用/基础 + 三方库域）的物理分离是**有意设计**（已评估否决
合并）：两者都经 ``server/conf/config.py`` 并入同一 ``Config.defaults``，运行期
热更不区分来源文件，合并无行为收益；分离保住产品/安全键与基础设施键各自的
评审节奏，键不重叠由 ``test_config_defaults_single_source`` 守护。
"""

SETTINGS_CONFIG = {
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
    # 基本配置
    "SITE_URL": "http://127.0.0.1:8000",
    "FRONT_END_WEB_WATERMARK_ENABLED": False,  # 前端水印展示
    "FRONT_END_WEB_WATERMARK_TEXT": "",  # 前端水印文案（留空 = 用户名-昵称-时间）
    "FRONT_END_WEB_WATERMARK_PATHS": "",  # 前端水印生效页面（逗号分隔路由前缀，留空 = 全部页面）
    "FRONT_END_WEB_WATERMARK_FONT_SIZE": 16,  # 前端水印字号（像素）
    "FRONT_END_WEB_WATERMARK_OPACITY": 0.3,  # 前端水印透明度（0.01-1）
    "FRONT_END_WEB_WATERMARK_ROTATE": -10,  # 前端水印旋转角度（度）
    "FRONT_END_WEB_WATERMARK_COLOR": "",  # 前端水印文字颜色（十六进制/rgba，留空 = 默认灰）
    "PERMISSION_FIELD_ENABLED": True,  # 字段权限控制
    "PERMISSION_DATA_ENABLED": True,  # 数据权限控制
    "REFERER_CHECK_ENABLED": False,  # referer 校验
    "EXPORT_MAX_LIMIT": 20000,  # 限制导出数据数量
    # 异步导出记录与产物保留天数（下载中心），超期由 auto_clean_export_record_job 清理
    "EXPORT_FILE_KEEP_DAYS": 7,
    # 异步导入记录/源文件/错误报告保留天数（下载中心），超期由 auto_clean_import_record_job 清理
    "IMPORT_RECORD_KEEP_DAYS": 30,
    "IMPORT_FAIL_RATE_LIMIT": 0.5,  # 异步导入失败率中止阈值；0 表示不按失败率中止
    "IMPORT_ASYNC_MAX_RUNNING": 3,  # 同一用户同时进行中的异步导入任务上限；0 表示不限制
    "IMPORT_VALIDATE_ERROR_LIMIT": 200,  # 导入前校验返回的错误行明细上限
    # 软删除回收站保留天数，超过后由 purge_soft_deleted 周期任务物理清除
    "RECYCLE_BIN_RETENTION_DAYS": 30,
    # 敏感操作审批：拦截路径正则清单（默认空 = 休眠，渐进启用；仅对显式挂载
    # ApprovalRequired 装饰器的 action 生效），审批通过后携一次性令牌重发放行
    "APPROVAL_REQUIRED_PATHS": [],
    # 审批动作需 MFA 二次确认的清单（默认空 = 不启用；审批流三期）：
    # 取值 approve / reject / cancel / add_sign / batch_approve / batch_reject / rollback，
    # 覆盖审批中心与审批流引擎（含流程定义回滚）两个入口，
    # 命中动作在业务变更前走 412（user_confirm_required）协议
    "APPROVAL_MFA_REQUIRED_ACTIONS": [],
    # 审批人角色 code 清单（默认空 = 全部在用超管；申请人不能自审）
    "APPROVAL_APPROVER_ROLES": [],
    # 审批通过后令牌有效期（秒）
    "APPROVAL_TOKEN_TTL": 300,
    # 待审批单超时天数（超时由 auto_expire_approval_job 置 EXPIRED）
    "APPROVAL_PENDING_TIMEOUT": 3,
    # 审批单保留天数（超过由 auto_clean_approval_job 分批删除）
    "APPROVAL_KEEP_DAYS": 180,
    # 待审批超时提醒阈值（小时）：由每日提醒任务对未处理的单补发一次提醒；0 = 不提醒
    "APPROVAL_REMIND_HOURS": 24,
    # 流程实例（全量审批流引擎）保留天数：超过由清理任务分批删除
    "APPROVAL_FLOW_KEEP_DAYS": 365,
    # 退回重审是否清零比例会签计数（默认关；开 = 只统计本轮任务行，首轮已投者需重新投票）
    "APPROVAL_RETURN_RESET_COUNT": False,
    # 请假审批流程 code：请假单提交时绑定的流程定义；该 code 不存在时
    # 依次回退 leave_<请假类型> 与「leave 前缀的启用流程」
    "LEAVE_APPROVAL_FLOW_CODE": "leave",
    # Office 在线预览：LibreOffice headless 转 PDF 后内嵌渲染
    "FILE_OFFICE_PREVIEW_ENABLED": True,  # 关闭或未安装转换器时按「不支持预览」降级
    "FILE_OFFICE_MAX_BYTES": 20 * 1024 * 1024,  # 转换大小上限（字节，默认 20MB）
    "FILE_OFFICE_CONVERT_TIMEOUT": 60,  # 单次转换超时（秒）
    "FILE_OFFICE_WAIT_SECONDS": 8,  # 请求侧等待产物窗口（秒）：未等到回 1006 由前端重试
    "FILE_OFFICE_SOFFICE_BIN": "",  # 转换器路径：空 = 自动探测 PATH 与常见安装路径
    # SCIM 2.0 用户目录同步：默认整体休眠，需显式开启并配置独立 Bearer Token
    "SCIM_ENABLED": False,
    "SCIM_TOKEN": "",
    "SCIM_RATE_LIMIT": "600/min",  # 凭证级限流；空或 0 = 不限
    "SCIM_DEFAULT_ROLE_CODE": "",  # 新建用户默认角色 code（空 = 不分配）
    # CSP：django-csp 生成策略，模式与上报地址运行期可配
    # 口径标注：本档默认 report-only 与 nginx 页面层强制头（xadmin-web/default.conf）
    # 的差异是**有意分层**——浏览器页面流量经 nginx 已强制；直连 Django 的仅 JSON API
    # （无脚本执行面）与 swagger/api-docs（django-csp 策略已按 swagger 放行，切 enforce
    # 属行为变更需独立观察）。评估结论与重开条件见 docs/asvs-mapping.md §三登记
    "CSP_MODE": "report-only",  # disabled / report-only（观察期）/ enforce
    "CSP_REPORT_URI": "",  # 空 = 不下发 report-uri；建议 /api/common/api/csp-report
    # PAT 凭证级限流速率（SimpleRateThrottle 速率串；空或 0 = 不限）
    "PAT_RATE_LIMIT": "60/min",
    # 单文件上传大小上限（字节，默认 10MB）：与 DB 种子 loadjson/systemconfig.json 对齐，
    # 裸环境（未执行 load_init_json）兜底，避免 upload 动作拿 None 比较直接 500
    "FILE_UPLOAD_SIZE": 10 * 1024 * 1024,
    # 图片上传大小上限（字节，默认 500KB）：同上
    "PICTURE_UPLOAD_SIZE": 512 * 1024,
    # 个人文件存储配额（MB；0 = 不限）
    "FILE_STORAGE_QUOTA_MB": 0,
    # 个人上传文件数量上限（0 = 不限）
    "FILE_UPLOAD_COUNT_LIMIT": 0,
    # 正式上传文件保留天数：仅清理非临时、无业务引用的历史文件（0 = 不清理）。
    # 2026-10-03 默认转 180（卫生默认值，与 FILE_ACCESS_LOG_KEEP_DAYS 同档）；
    # 存量部署以种子 SystemConfig 行优先不受影响，新装可在系统配置页调整
    "FILE_KEEP_DAYS": 180,
    # 文本预览读取上限（字节）：超出即截断并提示下载查看
    "FILE_PREVIEW_TEXT_MAX_BYTES": 256 * 1024,
    # 预览缩略图宽度（像素）：列表行内缩略图 / 抽屉大图
    "FILE_PREVIEW_THUMB_WIDTH": 240,
    "FILE_PREVIEW_IMAGE_WIDTH": 1280,
    # 预览缓存保留天数：派生产物，过期删除后按需重建
    "FILE_PREVIEW_CACHE_KEEP_DAYS": 7,
    # 文件存储后端（声明式可插拔）：local（默认，本地磁盘）/ s3（对象存储；
    # 需可选依赖 django-storages + boto3，未安装 / 配置不全时回退本地并告警）
    "FILE_STORAGE_BACKEND": "local",
    # S3 兼容对象存储配置（backend=s3 时生效；ACCESS_KEY / SECRET_KEY 经 signer 加密存储）
    "FILE_S3_ENDPOINT": "",  # 如 https://minio.example.com；AWS 可留空用区域默认端点
    "FILE_S3_BUCKET": "",
    "FILE_S3_ACCESS_KEY": "",
    "FILE_S3_SECRET_KEY": "",
    "FILE_S3_REGION": "",
    "FILE_S3_CUSTOM_DOMAIN": "",  # CDN / 公开访问域名（非空时 URL 不签名）
    "FILE_S3_ADDRESSING_STYLE": "",  # path / virtual（空 = 由 boto3 决定）
    # 第三方登录 provider 列表（空 = 整体休眠，登录页不显示第三方入口）
    "OAUTH_PROVIDERS": [],
    # 受保护媒体的 nginx 内部重定向前缀（默认空 = 应用进程直接输出文件）。
    # 生产 nginx 部署推荐配置 /_protected_media：鉴权后返回 X-Accel-Redirect，
    # 文件由 nginx 直出（零拷贝）；nginx 需声明 `location ^~ /_protected_media/ { internal; ... }`
    "MEDIA_X_ACCEL_PREFIX": "",
    # 敏感媒体命名空间（导出 / 导入报告 / 聊天附件统一落在 file/uploadfile，以及对象存储
    # 本地缓存 storage_cache）要求短时效签名 URL：链接带 exp + sig（HMAC-SHA256，密钥取
    # SECRET_KEY）。默认开启；仅在仍依赖裸链接的兼容期部署可显式关闭（回落登录态粒度）。
    "MEDIA_SIGNED_URL_REQUIRED": True,
    # 签名 URL 有效期（秒）：由下载 / 预览 / 列表返回的媒体链接短时可用
    "MEDIA_SIGNED_URL_TTL": 3600,
    # 签名 URL 是否绑定用户：开启时转发他人不可用；关闭 = 回落仅「路径+过期」旧口径（横向越权面，仅供显式放宽）
    "MEDIA_SIGNED_URL_BIND_USER": True,
    # 模型图片（ProcessedImageField 产物）可见性档位：public（默认）= 站内公开契约；
    # restricted = 按记录数据权限收敛（行为变化清单见 docs/ops/storage.md §5.1）
    "MEDIA_MODEL_IMAGE_VISIBILITY": "public",
    # 出站请求域名/IP 白名单（逗号或换行分隔，默认空 = 不启用）。
    # 服务端主动发起的请求（Webhook 投递）默认拒绝私网/环回/link-local 目标（防 SSRF）；
    # 内网自建接收端必须显式登记在此，登记后跳过地址归属校验（仍拒绝 link-local/元数据）。
    "OUTBOUND_ALLOWED_HOSTS": "",
    # 可手动执行任务白名单（fnmatch 通配符，默认仅演示任务 = 其余全部拒绝）。
    # 任务管理页创建周期任务 / 立即执行只放行命中项（任意已注册任务可被
    # 执行的安全阀）；业务方确认可手动执行范围后，在系统配置页或此处扩容。
    "MANUAL_RUNNABLE_TASKS": ["demo.tasks.auto_off_shelf_books"],
    # 字段级审计 diff 白名单（模型 _meta.label）：命中白名单的 update 请求会额外
    # 做 2 次查询以计算 old/new。默认开「用户管理」——它是当前唯一挂了「变更历史」
    # 入口的页面（changeHistory:SystemUser 权限菜单），关闭此项会让变更明细恒为
    # 空（前端显示「—」）；「标签管理」同登记：标签是被多页面引用的分类元数据，
    # 改名/改色需要在操作日志（has_changes 过滤）里留审计轨迹。置空数组 = 整体关闭
    "AUDIT_DIFF_MODELS": ["identity.UserInfo", "system.Tag"],
    # 验证码配置
    "VERIFY_CODE_TTL": 5 * 60,  # Unit: second
    "VERIFY_CODE_LIMIT": 60,
    "VERIFY_CODE_LENGTH": 6,
    "VERIFY_CODE_LOWER_CASE": False,
    "VERIFY_CODE_UPPER_CASE": False,
    "VERIFY_CODE_DIGIT_CASE": True,
    # 邮件配置
    "EMAIL_ENABLED": False,
    "EMAIL_HOST": "",
    "EMAIL_PORT": 465,
    "EMAIL_HOST_USER": "",
    "EMAIL_HOST_PASSWORD": "",
    "EMAIL_FROM": "",
    "EMAIL_RECIPIENT": "",
    "EMAIL_SUBJECT_PREFIX": "Xadmin-Server ",
    "EMAIL_USE_SSL": True,
    "EMAIL_USE_TLS": False,
    # SMTP 连接/读取超时（秒）：黑洞 SMTP 不能无限挂住 celery 线程
    "EMAIL_TIMEOUT": 10,
    # 短信配置
    "SMS_ENABLED": False,
    "SMS_BACKEND": "alibaba",
    "SMS_TEST_PHONE": "",
    # 短信通知模板（正文走「通知模板 + 单变量」发送；签名/模板未配置时短信通知渠道自动降级为不可用）
    "SMS_NOTIFY_SIGN_NAME": "",
    "SMS_NOTIFY_TEMPLATE_CODE": "",
    "SMS_NOTIFY_TEMPLATE_PARAM_KEY": "content",
    # 阿里云短信配置
    "ALIBABA_ACCESS_KEY_ID": "",
    "ALIBABA_ACCESS_KEY_SECRET": "",
    "ALIBABA_VERIFY_SIGN_NAME": "",
    "ALIBABA_VERIFY_TEMPLATE_CODE": "",
    # 图片验证码
    "CAPTCHA_IMAGE_SIZE": (120, 40),  # 设置 captcha 图片大小
    "CAPTCHA_CHALLENGE_FUNCT": "captcha.helpers.math_challenge",
    "CAPTCHA_LENGTH": 4,  # 字符个数,仅针对随机字符串生效
    "CAPTCHA_TIMEOUT": 5,  # 遗留键（仅 config.yml 兼容保留）：挑战有效期统一由 CAPTCHA_CHALLENGE_TTL 控制
    "CAPTCHA_FONT_SIZE": 26,
    "CAPTCHA_BACKGROUND_COLOR": "#ffffff",
    "CAPTCHA_FOREGROUND_COLOR": "#001100",
    "CAPTCHA_NOISE_FUNCTIONS": ("captcha.helpers.noise_arcs", "captcha.helpers.noise_dots"),
    # 统一人机验证（图片 / 滑动 / 旋转 / 点选 / 语序 / PoW）：
    # 场景总开关仍由 SECURITY_<场景>_CAPTCHA_ENABLED 控制
    # 验证码总开关：关闭后所有场景不再人机校验（各场景开关仍独立保留）
    "CAPTCHA_ENABLED": True,
    "CAPTCHA_ENABLED_TYPES": ["slide", "rotate", "click"],
    "CAPTCHA_SLIDE_TOLERANCE": 4,
    "CAPTCHA_ROTATE_TOLERANCE": 4,
    "CAPTCHA_CLICK_RADIUS": 20,
    "CAPTCHA_CHALLENGE_TTL": 120,
    "CAPTCHA_TICKET_TTL": 120,
    "CAPTCHA_MAX_ATTEMPTS": 3,
    "CAPTCHA_TRACK_CHECK_ENABLED": True,
    "CAPTCHA_SLIDE_SIZE": (320, 180),
    # 交互题型画布尺寸解耦：未配置时回退 CAPTCHA_SLIDE_SIZE（兼容既有部署）
    "CAPTCHA_CLICK_SIZE": (320, 180),
    "CAPTCHA_WORD_ORDER_SIZE": (320, 180),
    "CAPTCHA_ICON_SIZE": (320, 180),
    "CAPTCHA_ROTATE_SIZE": (240, 240),
    # simplified = 内置 GB2312 一级字库（3755 常用字）；ascii = 字母数字
    "CAPTCHA_CLICK_CHARSET": "simplified",
    # 背景图库：builtin = 读 captcha/resources/backgrounds/manifest.json（空则程序化）；
    # procedural = 强制程序化；自定义只读目录用 CAPTCHA_ASSET_DIR
    "CAPTCHA_BACKGROUND_PACK": "builtin",
    "CAPTCHA_ASSET_DIR": "",
    # 运行期资产完整性校验：首次加载按 manifest 的 sha256 比对（只读挂载被替换时跳过该图）
    "CAPTCHA_ASSET_VERIFY_SHA256": True,
    # 无障碍回退：图片题型只作为显式回退 / 低风险兜底，默认权重 0；
    # 图片题请求必须付低难度 PoW，避免成为 OCR 农场入口
    "CAPTCHA_IMAGE_FALLBACK_ENABLED": True,
    "CAPTCHA_POW_FOR_IMAGE_FALLBACK": True,
    # 票据层加固：生产必须显式配置，缺失即拒绝启动
    "CAPTCHA_TICKET_SECRET": "",
    # 当前签名密钥 id（轮换期与 CAPTCHA_TICKET_SECRET_PREVIOUS 并行验签）
    "CAPTCHA_TICKET_SECRET_KEY_ID": "k1",
    # 轮换期旧密钥（"key_id:secret"，如 "k0:<旧密钥>"；空 = 无轮换）
    "CAPTCHA_TICKET_SECRET_PREVIOUS": "",
    # 票据 audience：防止 A 部署票据在 B 部署使用（空 = 站点 URL / 首 Host）
    "CAPTCHA_TICKET_AUDIENCE": "",
    # 票据动作绑定：关掉即只绑 scene（不推荐）
    "CAPTCHA_ACTION_BIND": True,
    # sid + fp 强绑定；缺失或不一致一律拒绝
    "CAPTCHA_STRICT_BINDING": True,
    # 浏览器请求 Origin 校验：缺 Origin 的 API 客户端放行；有 Origin 时必须同源或命中白名单
    "CAPTCHA_ORIGIN_CHECK_ENABLED": True,
    "CAPTCHA_ALLOWED_ORIGINS": "",
    # verify 请求加签常开
    "CAPTCHA_VERIFY_SIGN_REQUIRED": True,
    # verify 签名时间窗与 nonce 防重放窗口（秒）
    "CAPTCHA_VERIFY_SIGN_WINDOW": 300,
    # 分档票据时效（challenge 档沿用 CAPTCHA_TICKET_TTL；0/非法回退默认）
    "CAPTCHA_TICKET_TTL_ALLOW": 60,
    "CAPTCHA_TICKET_TTL_LIGHT": 90,
    "CAPTCHA_TICKET_TTL_HARD": 90,
    # 风险分级三档：出厂默认 shadow（只观测不改放行）；enforce 须先走影子期并配好信任网段（见运行手册）
    "CAPTCHA_RISK_MODE": "shadow",
    # 决策阈值（allow < 20 ≤ light < 40 ≤ challenge < 70 ≤ hard < 90 ≤ deny）
    "CAPTCHA_RISK_T_ALLOW": 20,
    "CAPTCHA_RISK_T_LIGHT": 40,
    "CAPTCHA_RISK_T_HARD": 70,
    "CAPTCHA_RISK_T_DENY": 90,
    # 私网 / 回环默认按可信处理（enforce 首日不误伤客户办公网；可在设置页关闭）
    "CAPTCHA_RISK_TRUST_PRIVATE_NETWORKS": True,
    # 机房 / 代理网段清单（可热更，不发版）：逗号分隔 CIDR
    "CAPTCHA_RISK_DATACENTER_CIDRS": "",
    "CAPTCHA_RISK_PROXY_CIDRS": "",
    # 指纹/网段哈希盐（空 = 由票据密钥派生；轮换盐可切断历史关联）
    "CAPTCHA_FP_SALT": "",
    # 算力轴：PoW 开关、分档位数与单 IP 每小时预算
    "CAPTCHA_POW_ENABLED": True,
    "CAPTCHA_POW_BITS_ALLOW": 16,
    "CAPTCHA_POW_BITS_LIGHT": 18,
    "CAPTCHA_POW_BITS_HARD": 20,
    "CAPTCHA_POW_BITS_MAX": 20,
    "CAPTCHA_POW_IP_BUDGET": 600,
    # 阶梯处置：失败阈值（IP/动作标识/指纹三维度）与联动登录锁定
    "CAPTCHA_FAIL_STEP": "3,8,20",
    "CAPTCHA_HONEYPOT_ENABLED": True,
    # 题型加权轮换与难度系数（easy/hard 相对 normal 的容差倍数；点选数量默认 3/4/5）
    "CAPTCHA_TYPE_WEIGHTS": {
        "image": 0,
        "slide": 30,
        "rotate": 30,
        "click": 30,
        "wordorder": 10,
        "icon": 0,
        "pow": 0,
    },
    "CAPTCHA_DIFFICULTY_EASY_FACTOR": 1.5,
    "CAPTCHA_DIFFICULTY_HARD_FACTOR": 0.5,
    # 按题型的难度容差倍数（覆盖全局 easy/hard factor；normal 恒 1.0）
    "CAPTCHA_DIFFICULTY_MAP": {
        "slide": {"easy": 1.5, "normal": 1.0, "hard": 0.5},
        "rotate": {"easy": 1.5, "normal": 1.0, "hard": 0.5},
        "click": {"easy": 1.5, "normal": 1.0, "hard": 0.5},
        "wordorder": {"easy": 1.5, "normal": 1.0, "hard": 0.5},
    },
    "CAPTCHA_CLICK_COUNT_EASY": 3,
    "CAPTCHA_CLICK_COUNT_HARD": 5,
    # 无障碍音频验证码：镜像内置 flite/sox，路径可覆盖（空 = 禁用音频回退）
    "CAPTCHA_FLITE_PATH": "/usr/bin/flite",
    "CAPTCHA_SOX_PATH": "/usr/bin/sox",
    # 告警（接既有通知渠道）：窗口内拦截率异常 / 同 IP 挑战突增
    "CAPTCHA_ALERT_ENABLED": True,
    "CAPTCHA_ALERT_WINDOW_MINUTES": 10,
    "CAPTCHA_ALERT_DENY_RATE": 0.5,
    "CAPTCHA_ALERT_MIN_SAMPLES": 50,
    # 观测层：全链路留痕（异步写，遥测故障不影响验证结果）
    "CAPTCHA_LOG_ENABLED": True,
    # 观测日志保留期（天；0 = 只记录不清理）
    "CAPTCHA_LOG_RETENTION_DAYS": 30,
    # 成功事件采样率（0~1；失败恒 100% 记录）
    "CAPTCHA_LOG_SUCCESS_SAMPLE_RATE": 1.0,
    # ------------------------------------------------------------------
    # 运行期系统配置（SysConfig 热更新）的代码默认值唯一源：
    # packages/xadmin-common/common/core/config.py 的 SysConfig property 一律回读这里（CONFIG.<KEY>），
    # loadjson/systemconfig.json 的初始值须与本段一致
    # （守护测试 tests/unit/common/test_config_defaults_single_source.py）
    # ------------------------------------------------------------------
    # 消息推送开关（用户级可再覆盖）
    "PUSH_MESSAGE_NOTICE": True,
    "PUSH_CHAT_MESSAGE": True,
    # 操作日志保留天数（清理任务按此分批删除）；错误日志额外保留天数（0/空 = 跟随全量）
    "OPERATION_LOG_RETENTION_DAYS": 180,
    "OPERATION_LOG_ERROR_RETENTION_DAYS": 365,
    # 登录日志保留天数（冷归档自动面：归档水位驱动清理；0 = 不自动清理）
    "LOGIN_LOG_RETENTION_DAYS": 365,
    # 操作日志大字段（请求体/响应/变更 diff）截断上限（字符）；0 = 不落大字段内容
    "OPERATION_LOG_FIELD_MAX": 4096,
    # 敏感操作告警：方法清单（"ALL" 或空 = 不按方法过滤）与路径正则清单（空 = 不按路径过滤）
    "SENSITIVE_OPERATION_METHODS": ["DELETE"],
    "SENSITIVE_OPERATION_PATHS": [],
    # 慢请求阈值（秒）：超阈值打 WARNING 日志，监控面板 slow 接口同口径
    "SLOW_REQUEST_THRESHOLD": 1.0,
    # 账号到期提醒：到期前 N 天发站内信 + 邮件（每日任务）；0 = 关闭提醒
    "ACCOUNT_EXPIRY_REMIND_DAYS": 7,
    # 站点对外访问地址（邀请 / 通知邮件中的链接基址，如 https://xadmin.example.com）；
    # 空 = 按请求推导，但仅接受通过 Django ALLOWED_HOSTS 校验的 Host（否则邀请发送
    # 显式报错，提示配置本项），避免伪造 Host 头注入邮件链接
    "WEB_SITE_URL": "",
    # search-columns / search-fields 关联列 choices 最大返回条数
    "SEARCH_CHOICES_MAX_COUNT": 200,
    # 同一用户同时进行中的异步导出任务上限（0 = 不限）
    "EXPORT_ASYNC_MAX_RUNNING": 3,
    # 主机监控心跳历史保留天数（30s 一条长期落库）
    "MONITOR_RETENTION_DAYS": 30,
    # AI 助手对话记录保留天数（0 = 不自动清理）
    "AI_CHAT_RETENTION_DAYS": 365,
    # 数据集执行/聚合的数据库语句超时（毫秒，0 = 不限）：挂在执行函数统一入口
    # （execute_dataset / aggregate_dataset），覆盖 HTTP execute/aggregate、
    # WS 仪表盘/大屏推送、Celery 定时报表/推送聚合等全部消费路径——慢聚合不能
    # 长期占用 worker 与连接；设置失败 fail-closed（宁可报错也不跑无超时查询）
    "DATASET_QUERY_TIMEOUT_MS": 30000,
    # 模块裁剪页展示的重启命令（Docker/Compose 部署按实际部署形态覆盖）
    "MODULE_RESTART_COMMAND": "sh xadmin.sh restart",
    # 纯 HTTP 会话在线判定窗口（秒）/ 已结束会话记录保留天数
    "SESSION_ONLINE_TIMEOUT": 300,
    "USER_SESSION_RETENTION_DAYS": 30,
    # 聊天消息保留天数：活协作数据取保守一年（0 = 不清理）。
    # 2026-10-03 默认转 365（卫生默认值，与 LOGIN_LOG_RETENTION_DAYS 同档）；
    # 存量部署以种子 SystemConfig 行优先不受影响，新装可在系统配置页调整
    "CHAT_HISTORY_DAYS": 365,
    # 审批人职能权限码清单（与 APPROVAL_APPROVER_ROLES 取并集；两者皆空 = 全部在用超管）
    "APPROVAL_APPROVER_PERMS": [],
    # 备份失败告警回调令牌（空 = 端点未启用）
    "BACKUP_ALERT_TOKEN": "",
    # 运维告警回调令牌（容器 OOM 等宿主级事件；空 = 端点未启用）
    "OPS_ALERT_TOKEN": "",
    # Django 自带 admin 站点：默认关闭（不挂载 /admin/）。
    # 该入口只校验 Django session，绕过验证码/登录锁定/登录访问策略/MFA，
    # 开启后必须确保反向代理只对可信来源暴露，或改用业务管理页面。
    "ENABLE_DJANGO_ADMIN": False,
}
