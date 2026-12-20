# ADR-106：前端 runtime 扩展包安全模型（同源受控扩展包）

- 状态：**已接受**
- 日期：2026-12-16
- 关联：[ADR-104](ADR-104-package-module-architecture.md)、
  [ADR-107](ADR-107-distro-lock-offline-package-signing.md)、
  [架构插件化评估与演进路线-2026.12.md](../plans/架构插件化评估与演进路线-2026.12.md) §6/§9、
  [插件化Phase3-接口协议-2026.12.md](../plans/插件化Phase3-接口协议-2026.12.md) §4、
  `xadmin-client/src/sdk/plugin/extension.ts`（扩展注册表）、
  `xadmin-client/src/sdk/plugin/extensionRegistry.ts`（贡献注册表）

> **历史命名说明（2026-12-18）**：本文成文于 2026-12-16，当时前端 SDK 的 npm 包名写作 `@xadmin/sdk`；
> 当前实际发布名是 `@xadmin-io/sdk`（`@xadmin-io/cli` 提供 `xadmin-ext`）。下文出现的 `@xadmin/sdk`
> 均为历史名，仅用于保留当时决策记录，不是当前包名或可照抄的依赖声明。

## 一、背景

第三方模块前端当前必须把页面源码拷进宿主仓库（`src/extensions`）随宿主一起构建，无法独立发版；
但任意「远程加载一段 JS」又会突破同源/权限/样式边界。本 ADR 修订既有「不做运行时前端模块加载」
的口径：**不做任意 Module Federation，只做同源受控的签名 ESM 扩展包**，默认关闭、可回滚。

## 二、决策

### D1 交付形态：同源受控 ESM 扩展包（非 Module Federation）

- 扩展包 = `xadmin.extension.json` + `entry.js`（ESM，默认导出 `ExtensionDefinition`）+
  `style.css` + `locales/<ns>/*.json`；同源托管于 `baseUrl/<id>/<version>/...`
  （默认 `baseUrl="/api/xadmin/extensions"`，或受控对象存储域名）。
- 共享运行时经构建期 externals / import map 由宿主提供：Vue、Element Plus、Pinia、Vue Router、
  ECharts、`@xadmin/sdk`；扩展只允许依赖 `@xadmin/sdk` 公共入口，不得访问宿主内部模块
  （`pnpm check:extension-boundary` 守护）。
- 官方/第一方继续走 `bundled`（构建期按 `xadmin.lock`/模块开关打入）；`runtime` 面向第三方独立发版。
- 不做远程 `import()` 裸 URL、不做 Module Federation 运行时共享作用域、不做在线市场。

### D2 清单校验与资源约束

- `xadmin.extension.json`：`schemaVersion=1`、`id`（`^[a-z][a-z0-9_-]*$`）、`name`、
  `version`（semver，可带预发布）、可选 `host` / `sdk` 范围串、`entry`、`styles[]`、
  `locales{}`、可选 `files{路径: sha256}`。
- `entry`/`styles`/`locales` 必须是**安全相对路径**：禁绝对路径、URL scheme、`..` 与跨域；
  资源 URL 解析结果必须落在 `${baseUrl}/${id}/${version}/` 前缀内，否则 `XADM-EXT-002`。
- 清单先经 `parseRuntimeExtensionManifest` 解析并冻结副本；非法即 `XADM-EXT-001`。

### D3 加载流程与失败隔离

`loadRuntimeExtension(manifest, options)` 按序执行，任一阶段失败即清理临时资源、不改注册表与 DOM：

1. 清单结构 + `host`/`sdk` 兼容区间（`XADM-EXT-003`）；
2. 入口/样式/词条 URL 前缀校验（`XADM-EXT-002`）；
3. 声明 `files` 时逐文件 fetch 并比对 SHA-256（Web Crypto，可注入；不一致 `XADM-EXT-004`）；
4. 动态 `import(entryUrl)`（`/* @vite-ignore */`，可注入 loader；失败/超时 `XADM-EXT-005/008`）；
5. 默认导出须为合法 `ExtensionDefinition` 且 `id`（及声明的 `version`）与清单一致（`XADM-EXT-006`）；
6. `registerExtension` 注册贡献（冲突 `XADM-EXT-007`），注入带 `data-xadmin-runtime-ext` 标记的 `<link>` 样式。

- `loadRuntimeExtension` **不向顶层抛错**，统一返回 `{ok, id, version, definition?, code?, error?}`。
- 单扩展失败不阻塞宿主启动与其他扩展；加载失败仅告警。

### D4 默认关闭、版本切换与回滚

- 宿主接线仅在 `VITE_RUNTIME_EXTENSIONS === "1"` 时拉取 `${baseUrl}/index.json`
  并逐个加载；默认构建零网络请求、零首屏增量（入口闭包门禁守护）。
- 禁用即不加载（清单/索引排除）；已加载扩展可 `unloadRuntimeExtension(id)` 移除注册与样式。
- 同 `id` 升级：新版本完整校验并注册成功后才 `unregisterExtension(id)` 旧版本并移除旧样式；
  任一阶段失败保留旧版本。版本切换/回滚由索引指向目标版本完成（回滚 = 切回旧版本清单）。
- 安装与启用写入审计（包 id/版本/操作者/来源）；宿主侧信任策略见 ADR-107 与路线 §9。

### D5 CSP 与样式/权限边界

- 脚本走既有 CSP 约束（同源 allowlist / nonce-hash），不接受 `eval` 与内联脚本；扩展包资源
  与宿主同源，禁止把扩展域名加入 `script-src` 通配。
- 样式作用域化：扩展样式以 `[data-xadmin-ext="<id>"]` 命名空间/前缀约束，复用宿主设计令牌，
  不得覆写宿主全局选择器；`style.css` 由加载器按扩展注入、卸载即移除。
- 权限与菜单仍以后端种子为唯一真源：前端贡献清单只提供组件/渲染器实现，宿主装载时叠加
  权限过滤；贡献 key 为稳定 `pkg:<package>/<module>/<component>`。
- 完整性基线：运行时校验 SHA-256 + 同源 TLS + 安装审计。**统一归档签名口径（D-5，与 ADR-107 一致）**：
  外层 `.xadminpkg` 的 `signature.ed25519` 覆盖含 `frontend/` 的 `checksums.txt`，保证归档完整性；
  内层 `xadmin.extension.json` 的 Ed25519 签名 + `<extensions_dir>/trusted_keys/` 是前端索引 / 资产的信任根。
  打包、安装与托管使用同一 `XADMIN_PACKAGE_SIGNATURE_POLICY`：生产 `signed-only` 下外层与内层缺一不可，内层未签名 / 未受信
  直接 `XADM-PKG-403` 且不落位一半；`allow-unsigned` 仅开发 / 测试放行（未签放行并告警，生产仍不进索引）。

## 三、后果

- 新增 SDK 面（`parseRuntimeExtensionManifest` / `loadRuntimeExtension` / `unloadRuntimeExtension` /
  `listRuntimeExtensions` / `unregisterExtension`）属于 `@xadmin/sdk`，其破坏性变更按 SDK 主版本管理。
- 后端同源资产索引端（`/api/xadmin/extensions/index.json` 与资产托管路由）尚未落地前，
  加载器默认关闭且可注入 `baseUrl`/loader 供测试与后续接线。
- 默认构建与 E2E 不受影响（不设 `VITE_RUNTIME_EXTENSIONS=1` 即零副作用）。

## 四、触发条件（命中后复审本 ADR）

- 需要跨域 CDN 托管扩展资产（须重评 CSP 与同源边界）；
- 引入远程签名校验服务或扩展权限声明升级（如扩展自带菜单/路由动态注册）；
- 第三方扩展对样式隔离要求超出命名空间约定（需评估 Shadow DOM / iframe 方案）。
