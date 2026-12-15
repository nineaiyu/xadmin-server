#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""业务与运维类配置默认值（含运行期系统配置的代码默认值）。

从 settings_defaults.py 按注释分区拆出的两个相邻分区：

- ``PRODUCT_CONFIG``：站点 / 水印 / 权限开关 / 导入导出 / 审批 / 文件与媒体 /
  出站白名单 / 可手动执行任务 / 审计 diff 等业务键；
- ``RUNTIME_CONFIG``：运行期系统配置（SysConfig 热更新）的代码默认值——日志保留、
  慢请求阈值、各类保留期与运维回调令牌等。

两者键集合、值与相对顺序保持原文件口径，由 settings_defaults.py 按原顺序合并导出。
"""

PRODUCT_CONFIG = {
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
}

RUNTIME_CONFIG = {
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
