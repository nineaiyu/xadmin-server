# ADR-107：发行 Distro / `xadmin.lock` / 离线 `.xadminpkg` 与签名校验策略

- 状态：**已接受**
- 日期：2026-12-16
- 关联：[ADR-104](ADR-104-package-module-architecture.md)、
  [ADR-105](ADR-105-unified-manifest-and-compatibility.md)、
  [ADR-106](ADR-106-frontend-runtime-extension-security.md)、
  [插件化Phase3-技术设计-2026.12.md](../plans/插件化Phase3-技术设计-2026.12.md) §3、
  [插件化Phase3-数据结构-2026.12.md](../plans/插件化Phase3-数据结构-2026.12.md) §1~§2、
  `devtools/management/commands/xadmin.py`（`xadmin package` / `xadmin distro` 命令入口）

## 一、背景

目标架构要求「预设/部署选择的包集合与版本锁」可复现、离线可交付、可校验来源与完整性，
安装器与镜像按同一份 Distro 产物构建；同时不做公共插件市场。Phase 3 首批落地
`xadmin package build/verify` 与 `xadmin distro plan/build/verify` 的确定性文件产物与诊断。

> 修订（2026-12-21）：背景中的「不做公共插件市场」仍指**公共交易市场 / 在线支付 / 账号体系**；
> 管理员**自托管**插件市场（目录发现 / 多源 / 在线安装升级 / 评价审核）见
> [ADR-112](ADR-112-self-hosted-plugin-market-and-source-protocol.md)，以独立官方包
> `xadmin-market`（可选装配）交付；本 ADR 的离线 `.xadminpkg` 归档、签名校验与 Distro 锁口径不变。

## 二、决策

### D1 Distro 与 `xadmin.lock`

- Distro = 预设（`core` / `standard` / `full`）+ 显式 `overrides.enable/disable` 解析出的
  启用模块集合与选中官方包集合；后台模块启停**不改锁**，包安装/升级产生新锁版本。
- `xadmin.lock`（JSON，`schemaVersion: 1`）字段：

| 字段 | 说明 |
| --- | --- |
| `preset` | `core` / `standard` / `full` |
| `hostVersion` | 生成时宿主版本（`server/const.py` 的 `VERSION` 或 `--host`） |
| `sdk.backend` | 生成时后端 SDK 版本（`PLUGIN_SDK_VERSION`） |
| `overrides.{enable,disable}` | 显式增删模块（字典序） |
| `modules.{enabled,disabled}` | 解析后的模块集合（字典序） |
| `packages[]` | 按 `id` 升序：`{id, version, kind, checksum, modules}`；`modules` 为该包全部模块 id（升序） |

- 包选择规则：`kind == "official"` 且（包无模块 或 `modules` 与启用集合有交集）。
- **确定性**：包 `checksum` = 对 `manifest_to_dict(manifest)` 做
  `json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(",", ":"))` 后的 UTF-8 字节 SHA-256；
  锁文件输出 `indent=2`、`sort_keys=True`、`ensure_ascii=False` + 尾随换行，重复构建字节一致。
- 校验：`xadmin distro verify <lock>` 按锁内配置重算并比对包集合/版本/指纹/模块集合；
  漂移报 `XADM-PKG-405`，锁缺失/JSON 非法/schema 不支持/字段缺失报 `XADM-PKG-406`，
  输出已存在且无 `--force` 报 `XADM-PKG-404`；命令不访问数据库。

### D2 离线包 `.xadminpkg`

- 归档为 zip（`ZIP_DEFLATED`、条目按路径排序、固定时间戳 `1980-01-01` 保证可复现），布局：

```text
manifest.json           # 规范化 PackageManifest DTO（manifest_to_dict）
files/**                # 包目录内容，排除 __pycache__ / *.pyc / .git / .DS_Store / node_modules
sbom.json               # {"schemaVersion":1,"package":{id,version},"files":[{path,sha256,size}]}
checksums.txt           # "<sha256>  <path>\n"：manifest.json + sbom.json + files/**，按 path 排序
signature.ed25519       # 可选：Ed25519(checksums.txt 原始字节) 的 base64 文本
```

- `files/` 内路径必须安全（无绝对路径、无 `..`、无外指符号链接），空目录不写入；
  `checksums.txt` 使用 POSIX 相对路径。
- **统一归档签名口径（D-5）**：含 `frontend/` 的统一归档中，外层 `signature.ed25519` 只保证归档完整性，
  前端索引的信任根是内层 `xadmin.extension.json` 的独立签名；`package build --frontend-dir`、`runtime install/upgrade`
  与托管侧按同一 `XADMIN_PACKAGE_SIGNATURE_POLICY` 校验——`signed-only` 缺一不可（内层未签 / 未受信 `XADM-PKG-403`，不落位一半），
  `allow-unsigned` 下未签放行但告警且生产不进索引。
- 签名：`--sign-key`（32 字节 raw 或 PEM PKCS8 Ed25519 私钥）对 `checksums.txt` **原始字节**签名；
  验签 `--key`（raw 或 PEM SubjectPublicKeyInfo 公钥），归档含签名时 `--key` 必填，
  缺省或验签失败报 `XADM-PKG-403`；仅使用已声明依赖 `cryptography`，不可用时明确报错，不新引入依赖。
- 校验项：`checksums.txt` 覆盖除自身与 `signature.ed25519` 外全部条目、逐项摘要一致、
  `manifest.json` 通过清单加载与校验、`sbom.json` 与文件摘要一致。问题码：
  `XADM-PKG-401`（归档结构/清单非法）、`402`（校验和不一致/篡改/额外文件）、
  `403`（签名失败/缺 key/签名库不可用）、`404`（输出已存在无 `--force`）、`001`（IO/写盘失败）。

### D3 信任等级与安装器策略

- 信任分层：官方签名包（内置，随镜像交付）→ 受信任第三方（管理员安装，支持 `signed-only` /
  allowlist 策略）→ 未签名包（仅开发模式或显式允许）。安装前展示发布者/签名/路由/权限点/迁移/配置项。
- 安装器（`xadmin-installer`）目标口径（profile 选择与离线插件安装为后续批次落地）：
  - profile 选择对应 Distro `preset`，镜像/离线介质按锁构建；
  - 安装前校验 `.xadminpkg` 校验和与签名（有签名必须验签），解析依赖闭包；
  - 升级前执行 `xadmin package check --installed --target <ver>` 依赖求解与兼容预检，
    不兼容即阻断（可显式覆盖并备份），并做数据库与代码快照备份；
  - 升级失败按预检产物回滚到上一版本包与数据快照；单包升级与整包回滚均须可执行；
  - 所有安装/升级/卸载/回滚写审计日志（操作者、包 id/版本、变更前后状态、迁移清单）。
- 分发口径：后端镜像按锁安装对应 Python 包，前端按锁构建 bundled 模块；离线介质同时可携带
  `.xadminpkg`（wheel + 前端 bundle + 清单 + 签名 + 依赖闭包）；不做公共插件市场/在线交易。
- 既有镜像链路约束不变（五仓构建顺序、`provenance: false`、版本号同步面见工作区根 `AGENTS.md` 与 `docs/ops/release-channels.md`）。

## 三、后果

- 归档/锁均为确定性字节产物，测试守护「重复构建哈希一致」与「篡改检测」。
- `xadmin package upgrade/remove/purge` 与安装器 profile/离线安装/回滚链路尚未实现，
  本 ADR 为它们定口径，后续批次按此实现并补 E2E/实机验证。
- 锁文件与归档的 schema 变更须升 `schemaVersion` 并同步数据结构文档与 ADR。

## 四、触发条件（命中后复审本 ADR）

- 引入私有包索引/仓库服务，或需要 sigstore 等第二签名体系；
- 安装器 profile/离线安装链路落地后需要调整锁结构或签名覆盖范围；
- 官方包物理拆包后需按锁直接构建独立 wheel/前端 bundle 镜像。
