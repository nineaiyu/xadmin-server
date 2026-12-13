# AI 平台启用与使用（知识库 / MCP / 流式）

> 定位：把 AI 能力从「有实现」走到「开箱可用」——按序配置 → 灌知识 → 验证检索 →
> 对外开放 MCP → 排障。命令默认在 `xadmin-server/` 执行；页面在「集成管理 → AI 能力」。
>
> 相邻文档：动作白名单与审批口径见 [../architecture/permission.md](../architecture/permission.md)；
> 通用排障方法见 [troubleshooting.md](troubleshooting.md)；
> 「不报错但没效果」类问题见 [../dev-pitfalls.md](../dev-pitfalls.md)。

## 一、三步启用

| 步骤 | 位置 / 命令 | 说明 |
|---|---|---|
| 1. 打开开关 | AI 配置页 → 助手开关 / 动作开关（Setting：`AI_ASSISTANT_ENABLED`、`AI_ACTION_ENABLED`） | 开关未开时问答与 MCP 端点统一返回「未启用」可读报错 |
| 2. 建模型档案 | AI 配置页「快速开始」或档案列表新建 | 只需接口地址 / API Key / 模型三项；OpenAI 兼容协议 |
| 3. 激活档案 | 档案行「激活」 | **按用途分开**：`chat` 文档问答、`structured` NL 查数与动作草稿、`embedding` 向量检索 |

- 档案的 `api_key` 加密存储、回显只有 `api_key_set`；编辑时留空表示保持不变。
- 激活互斥：同一用途同时只有一个激活档案，激活新的会自动顶掉旧的。
- 改完后端配置 / 代码后必须重载进程：`docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy`。
- 连接自检：配置页「测试连接」会真实 ping 一次模型（出站守卫：https 强制，内网目标须登记
  `OUTBOUND_ALLOWED_HOSTS`）。

## 二、知识库：灌入 → 分块 → 索引 → 验证

### 2.1 文档来源

| 来源 | 入口 | 说明 |
|---|---|---|
| 仓库文档 | 「同步仓库文档」（`POST knowledge-documents/sync-repo`） | 扫描 `docs/**/*.md` + 根 `README.md` / `CONTRIBUTING.md`；后台任务，摘要经 `sync-repo/status` 轮询；仓库与上传双来源互不越界 |
| 管理端上传 | 「上传文档」（`POST knowledge-documents`） | 文本直传 `{name, content}`，或二进制 `{name, file_type, file_b64}` |

上传支持格式与边界：

- 文本：`.md` / `.markdown` / `.txt` / `.csv`（浏览器读文本，可编辑后再提交）；
- 二进制：`.pdf`（逐页提取，单页损坏只跳过并记日志）、`.docx`（段落 + 表格）、
  `.xlsx`（每个工作表切一个 `## 表名` 小节，单表上限 5000 行）；
- 边界：二进制 2MB 封顶（docx/xlsx 解压后 20MB 封顶，防 zip bomb）、提取文本 20 万字符封顶、
  PDF 页数 500 封顶；
- 失败提示：扫描件（无文本层）、坏文件、超限、加密件都给可读报错，**不入库空文档**；
  后台摄取的失败原因落 `ingest_status=FAILED` + `ingest_error`，列表状态列展示。

### 2.2 分块与索引

- 分块：按 Markdown `##` 边界切分，超长块按 1200 字符滑动窗口再切；上传文档的分块走后台任务
  （`PENDING` → `PROCESSING` → `SUCCESS` / `FAILED`），大文档不阻塞请求线程。
- 检索通道：**词频为基线**（CJK 二元组 + ASCII 词，恒可用）；配置了 `purpose=embedding`
  激活档案且存在新鲜向量时，词频与向量排名经 RRF 融合。未配置 = 行为与纯词频逐行等价。
- 索引状态：知识库页顶部状态条（`GET knowledge-documents/vector-status`）显示模型、已构建块、
  陈旧块；未配置向量档案时提示降级为词频检索。
- 重建：
  - 「构建向量」→ `POST knowledge-documents/build-embeddings`（`force` 全量 / `document` 单篇），
    进度经 `build-embeddings/status` 轮询；已有构建在跑时返回 1001 并复用当前进度；
  - 停用 / 启用文档会移除 / 重建其分块（`batch-toggle`），正文未变的块沿用既有向量，不重复计费。

### 2.3 检索验证（上线前必做）

- 页面：「检索测试」输入真实提问，返回命中块、分数与摘要（`POST knowledge-documents/test-retrieve`）；
- 未命中先看：文档是否启用（停用即无分块）、提问词是否全是疑问词（查询侧停用词不计命中）、
  分块是否为空、检索阈值（默认命中 2 个词元起）；
- 问答接口：`POST /api/ai/assistant/ask`（非流式）、`POST /api/ai/assistant/ask/stream`（流式）。

## 三、MCP 服务端（把系统能力开放给外部客户端）

- 端点：`POST /api/ai/mcp`（JSON-RPC 2.0 无状态 Streamable HTTP），支持
  `initialize` / `tools/list` / `tools/call` / `ping`，无 `Mcp-Session-Id`。
- 认证：既有 DRF 认证链（推荐 PAT `Authorization: Pat <token>`），以令牌属主身份执行，
  视图权限点与动作权限点双门与 Web 控制台同口径。
- **令牌 scope**：PAT 的路径范围同样约束本端点，且会继承到 `tools/call` 的内部 dispatch——
  `tools/list` 只需放行 `/api/ai/mcp`；调用具体动作时还要把该动作声明的业务路径一并加入
  令牌范围（如 `monitor.overview` → `/api/system/monitor/overview`），否则调用按无权返回。
  空 scope 仍表示不限范围（存量兼容）；IP 白名单、有效期同样生效。`initialize` 响应的
  `instructions` 会回传该口径，`serverInfo.version` 为服务端真实版本。
- 能力面：与 AI 助手工具目录同源（内置动作白名单）；外接 MCP 工具（`mcp.*`）不经本端点
  再代理出去（防递归与能力二次扩散）；`requires_approval` 高危动作直接拒绝，提示改走
  Web 控制台的 AI 助手（确认卡片 + 审批流）。
- 客户端配置示例（Claude Desktop / Cursor 等，`Authorization` 头按各客户端字段填写）：

```json
{
  "mcpServers": {
    "xadmin": {
      "type": "http",
      "url": "https://<你的域名>/api/ai/mcp",
      "headers": { "Authorization": "Pat pat_xxxxxxxx" }
    }
  }
}
```

- 审计：`tools/call` 每次落 `OperationLog(module=AI:action, auth_type=ai)`，`changes.channel=mcp`；
  在「日志管理 → 访问日志」按 module=`AI:action` 筛选即可看到入站调用（含拒绝原因）。

## 四、MCP 客户端（外接第三方 MCP 服务器）

页面「集成管理 → AI 能力 → 外部工具」：

1. 新建服务器：`url`（Streamable HTTP）、鉴权头 / 令牌（加密存储，回显只有「已配置」）、超时；
2. 「同步工具」拉取 `tools/list` 存快照（失败记 `last_sync_error` 并在列表展示）；
3. 勾选**调用白名单**（为空 = 全部禁止，fail-closed），需要进 AI 动作目录再开 `expose_to_ai`；
4. 调用：`POST mcp-servers/{pk}/call`，结果文本截断回传；服务器级日调用配额按审计流水计数；
5. 审计：`GET /api/ai/mcp-call-logs`（只读 + 详情 + 导出），服务器 / 结果 / 时间维度过滤。

出站守卫与 Webhook 同口径：https 强制（loopback http 仅联调）、内网目标须登记
`OUTBOUND_ALLOWED_HOSTS`、请求走固定解析连接（消除 DNS rebinding）。

## 五、流式问答：事件序、取消与断线

- 事件序：`meta`（提问回执 + 用户消息落库载荷）→ `reasoning*` → `delta*` → `done` | `error`；
- 头前错误（门禁 / 参数 / 配额）返回 JSON `code=1001`，前端按普通接口错误提示；
- 头已发出的流内失败转 `error` 事件（载荷带 `message`，前端以服务端落库消息为准）；
- 取消：前端点击「停止」即 abort 请求，已到达增量本地固化为「已中断」消息；服务端在
  生成器关闭 / 任务取消时按「已到达增量保留」落库部分回答（无增量不落库）；
- 断线：网络中断 / 服务端异常退出（没收到 `done`/`error`）时前端同样保留已到达增量，
  并给出失败提示与重试入口（`failed_draft`），刷新后以服务端历史为准；
- 三个流式端点：`ask/stream`（文档问答）、`nl-query/interpret/stream`（NL 查数）、
  `action/interpret/stream`（受限动作草稿）。

## 六、开箱自检清单

| 检查项 | 命令 / 位置 | 期望 |
|---|---|---|
| 服务与依赖 | `GET /api/common/api/health` | DB / Redis / Celery 全绿 |
| 平台体检 | `python manage.py doctor` | AI 动作声明路径可解析、权限点缺口 0 |
| 助手状态 | `GET /api/ai/assistant/status` | `enabled` / `configured` 均为 true，`chunks > 0` |
| 知识库规模 | 同上 `chunks` 与 `synced_at` | 同步后块数 > 0、时间为最近同步 |
| 检索效果 | 页面「检索测试」 | 真实提问能命中目标文档块 |
| 向量通道 | `GET /api/ai/knowledge-documents/vector-status` | 未配置时 `enabled=false`（降级词频），配置后 `stale` 为 0 |
| MCP 端点 | `initialize` → `tools/list` | 200 + 工具目录非空；越界 scope 的令牌 403 |
| MCP 审计 | 访问日志按 module=`AI:action` | 每次 `tools/call` 一条，`channel=mcp` |

## 七、排障速查

| 现象 | 原因 / 处置 |
|---|---|
| 问答返回「未启用 / 未配置」 | 助手开关未开，或 chat 用途没有激活档案 |
| 提问无命中、检索测试也空 | 文档未启用（分块被移除）／提问全是疑问词（查询侧停用词过滤）／知识库为空未同步 |
| 向量状态 `enabled=false` | 没有 `purpose=embedding` 的激活档案；词频检索仍可用，属预期降级 |
| 上传报「不支持的类型」 | 仅支持 pdf / docx / xlsx（二进制）与 md / txt / csv（文本）；旧版 `.doc` / `.xls` 需另存为新格式 |
| 上传报「没有可提取的文本」 | 扫描件 PDF（无文本层）或空表格；需 OCR 后另存文本 |
| 上传后状态一直「排队中 / 解析中」 | Celery worker 未启动或未重载：`docker restart xadmin-celery-worker xadmin-celery-heavy` |
| 向量构建提示「已有构建在运行」 | 单飞锁未释放；等当前任务结束（锁 30 分钟自愈），不要在高峰期重复点击 |
| MCP 客户端 401 / 403 | 令牌 scope 未覆盖 `/api/ai/mcp`、IP 白名单未包含来源、令牌过期或被吊销 |
| MCP `tools/list` 为空 | 助手/动作开关未开，或令牌属主没有对应动作权限（权限双门按人判定） |
| 外接 MCP 调用被拒 | 工具不在白名单、服务器停用、超日配额，或目标地址未过出站守卫 |
