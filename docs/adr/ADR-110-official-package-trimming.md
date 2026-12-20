# ADR-110：官方包级摘除——optional 装配、`PACKAGE_DISABLE` 与缺席语义

- 状态：**已接受**
- 日期：2026-12-20
- 关联：[ADR-104](ADR-104-package-module-architecture.md)（目标包/模块架构；其 D2 第 5 条
  「官方 app 仍是 `xadmin-core` 组成部分」由本篇承接推进）、
  [ADR-045](ADR-045-modular-trimmable-architecture.md)（模块化与六层软裁剪）、
  [ADR-105](ADR-105-unified-manifest-and-compatibility.md)（统一清单：`backend.assembly` 枚举扩展）、
  [ADR-107](ADR-107-distro-lock-offline-package-signing.md)（发行 Distro 的包集合选择）、
  [ADR-108](ADR-108-seed-declaration-and-package-data-retention.md)（disable / remove 保留数据）、
  [架构插件化评估与演进路线-2026.12.md](../plans/架构插件化评估与演进路线-2026.12.md) §5 / §10

## 一、背景

18 个官方包里 16 个 `backend.assembly=core` 常驻，只有 `demo` / `demo_seed` 可选装配；裁剪粒度
落在模块级（六层软裁剪：代码仍在盘上，路由 404、菜单隐藏、任务不注册、种子过滤、WS 拒绝、
前端构建期排除）。蓝图里「Package = 可独立安装 / 卸载的分发单元」对官方包并不成立——没有任何
官方包能被摘掉。

2026-12-20 的可行性调研结论：

- **数据层是单向的**：跨 app 迁移依赖与菜单种子的父子关系都是「业务包 → 内核」，内核不依赖
  任何业务包的表或菜单；
- **障碍集中在三处**：内核侧对业务包的模块级 import（约 68 条 / 45 个文件）、`server/urls.py`
  等处的硬挂载、以及摘除后「代码仍在盘上、惰性契约门面照样可导入执行」导致的「摘了还在跑」；
- **工具链约束**：统一 CLI `manage.py xadmin` 是 `devtools` app 的管理命令，安装器与
  `ops/dev_up.sh` 都靠它装插件，运行时插件宿主也在该包内。

## 二、决策

### D1 清单语义：`backend.assembly = "optional"`

- 含义：默认装入核心段（与 `core` 同段、同 `(order, id)` 排序），可经 `PACKAGE_DISABLE` 摘除；
  仅 `kind=official` 可用（第三方包仍是 `manual` + `XADMIN_APPS`）。
- **可摘范围**：非内核的官方包。内核恒不可摘 = `xadmin-common` +
  `system` / `identity` / `file` / `audit` / `task` / `settings` / `notifications`；
  `devtools` 亦不可摘（CLI 宿主与运行时插件宿主）；`captcha` / `mfa` 经 2026-12-20
  裁定不开放摘除——二者是内核登录安全链路（人机验证挑战 / MFA 二次确认）的直接依赖，
  保留 `core` 常驻；改为身份扩展包前须先定义登录安全降级语义（强制 MFA 用户在包缺席时
  如何登录），当前不立项。
- **放行**：一个包的清单从 `core` 改为 `optional` 即「放行」，前提是包边界门禁（D4）0 违例——
  门禁是强制函数，内核侧模块级 import 没解耦完就放行不了。

### D2 配置键 `PACKAGE_DISABLE`（增量开关，不动 `XADMIN_APPS`）

- 来源优先级同其它配置键（配置文件 / 同名环境变量 / `XADMIN_CONFIG_OVERRIDES`）；缺省空 =
  全部装配，默认行为零变化。修改后需重启进程。
- 装配期 fail-fast 三条：名单含未知包；名单里的包不是 `optional`；已装配包的清单 `requires`
  命中被摘包（例如 `demo` / `demo_seed` / `dataset` 对 `approval` 的依赖）。
- 官方清单 `requires` 的登记口径：声明对**可摘包**的安装级硬依赖；内核包恒在，不声明。
- 不复用 `XADMIN_APPS`：它同时承担三方 app 注册与路由自注册，安装器也在写它。

### D3 被摘包的缺席语义

1. **不装配**：不进 `INSTALLED_APPS`，无 AppConfig、不执行迁移、不装种子、无 ready 钩子。
2. **模块恒停用**：模块注册表仍载入被摘包的模块声明（取自盘上清单），但恒为停用——
   `depends` 仍可解析、遗留菜单与权限点按既有六层裁剪隐藏、`MODULE_DISABLE` 不报未知模块、
   显式启用被拒。
3. **级联**：依赖被摘包模块的非 `core` 模块自动停用并记日志；`core` 模块命中则启动报错
   （内核不得依赖可摘包，门禁守护）。普通 `MODULE_DISABLE` 的「依赖未满足即报错」语义不变。
4. **契约缝空实现**：`common/contracts.py` 中提供方根包被摘的契约名解析为**显式空实现**
   （空实现表逐名登记，完整性由守护测试锁定）；二开注入仍然优先。
   理由：摘除只是不装配，代码仍在盘上，不做这一步等于「摘了还在跑」。
5. **路由**：可摘包不得由 `server/urls.py` 等内核 URLConf 硬挂载，改走各包
   `config.py::URLPATTERNS` 自注册，或在内核注册点按包可用性守卫。
6. **数据**：摘除不删表、不删数据（沿用 ADR-108 的 disable 保留语义）；重新放行后迁移与种子
   按原链路补齐。

### D4 门禁与守护

- 包边界门禁 `scripts/check_package_boundaries.py`：内核代码不得在模块级 import `optional` 包；
  非 `optional` 包的 `core` 模块不得依赖 `optional` 包的模块；`optional` 包必须可装配。
  违例只能经只减不增的基线登记并注明去向。
- 启动探针测试 `tests/unit/common/test_package_trim_boot.py`：对每个 `optional` 包单独摘除、
  以及全部一起摘除，在子进程里验证 settings 导入、`django.setup`、URLConf、ASGI、模块校验、
  包校验、`check` 与迁移漂移。放行一个包，探针用例自动随之生效。

## 三、后果

- 默认配置零变化：`INSTALLED_APPS` 快照、模块解析结果、前端模块签名均与改动前一致。
- **前后端裁剪时机不同**：包摘除在后端是运行期配置，前端模块裁剪是构建期
  （`VITE_MODULE_DISABLE`）。摘了包的部署需按同组模块重建前端镜像，否则前端保留死代码，
  模块签名对账会提示不一致。
- 安装器：`PACKAGE_DISABLE` 经 `config.txt` / 环境变量透传到各容器即可生效；包级 profile
  （一条命令选一组包）留给后续批次。
- 明确不做：不改已发布迁移；不改 `app_label` / 表名 / URL 前缀 / 权限码；不做 wheel 级镜像剥离；
  不做独立发版与独立许可。

## 四、放行波次

| 波次 | 范围 | 前置解耦 |
| --- | --- | --- |
| 0 | 机制层（不放行任何包） | — |
| 1 | `open_platform`、`integrations` —— **已放行（2026-12-20）** | URL 注册守卫、Webhook 任务归位、integrations 契约名空实现 |
| 2 | `message`、`dataset`、`ai`、`approval` —— **已放行（2026-12-20）** | WS 基类与在线态下沉 common、全局 `ws/message` 通道（消费体+路由）归位 `identity`（内核通道不随 message 包摘除）、审批拦截可选、`search` 对 approval 的依赖解除、`approval` 须与 `dataset` 同摘（`requires`） |
| 3 | `captcha`、`mfa` —— **已裁定：保留内核常驻、不放行**（2026-12-20） | 登录安全降级语义未定义（强制 MFA 用户包缺席时如何登录），当前不立项 |

## 五、触发条件（命中后复审本 ADR）

- 需要镜像 / Distro 级剥离：按 `xadmin.lock` 构建不含被摘包代码的镜像；
- 某官方域需要独立发版或独立许可分发；
- 重新评估 `captcha` / `mfa` 可摘：需先定义强制 MFA 用户在包缺席时的登录行为，并重审
  登录安全链路的模块级依赖。
