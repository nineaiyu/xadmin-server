# 插件前端 SDK API 参考（`@xadmin-io/sdk`）

> 前端插件 SDK（`@xadmin-io/sdk`，兼容别名 `@/sdk/plugin`）的**全量导出、runtime 扩展协议、热重载 / 代次取消、
> runtime 词条与动态扩展点**参考；类型与行为以源码为准（门面文件 `xadmin-client/src/sdk/plugin/index.ts`）。
> 后端 SDK 见 [plugin-api-reference.md](plugin-api-reference.md)；CLI / HTTP 见 [plugin-api-reference-cli.md](plugin-api-reference-cli.md)；
> 页面侧约定见 `xadmin-client/src/extensions/README.md`；能力边界与遗留待办见
> [plugin-limitations-and-roadmap.md](plugin-limitations-and-roadmap.md)（§1.6 前端取消与词条边界、§1.8 独立分发）与
> [plugin-verification-and-roadmap.md](plugin-verification-and-roadmap.md)。

## 一、导入面与导出清单

`@xadmin-io/sdk` 与 `@/sdk/plugin` 在 Vite / Vitest / TypeScript 中均指向同一门面文件 `xadmin-client/src/sdk/plugin/index.ts`
（`xadmin-client/build/utils.ts` 的 `alias` 与 `xadmin-client/tsconfig.json` 的 `paths`），是同一模块实例、导出对象引用一致。
扩展代码只允许三类导入（`pnpm check:extension-boundary`）：扩展目录内相对路径、`@xadmin-io/sdk`（或 `@/sdk/plugin`）、
白名单共享依赖（`vue`、`vue-router`、`pinia`、`element-plus`、`@element-plus/icons-vue`）。

**独立分发包（`xadmin-client/packages/xadmin-sdk/`）**：同名 npm 包 `@xadmin-io/sdk`（`version 1.0.1`、`type: module`、
`exports` / `types` / `files`、`sideEffects: false`，`vue` 为可选 peer）。`pnpm build:sdk`（`scripts/build-sdk-package.mjs`）
从宿主门面导出面生成入口 `src/index.ts`（显式再导出、不复制实现），产出 `dist/index.js`（ESM）与 `dist/index.d.ts`
（含 `defineExtension` / `invokeExtensionPoint` / `reloadRuntimeExtension` 等全部稳定符号）；宿主耦合模块（`@/...`）与
共享运行时（`vue` 等）构建时外置，不把 Vue / Element Plus / 宿主业务代码打入包体，产物 `dist/` 不入库。
`pnpm check:sdk` 校验包清单与入口是否与宿主门面同步；宿主内 `@xadmin-io/sdk` 别名与运行时 import map 保持原样，
扩展产物应继续把 `@xadmin-io/sdk` 置为 external。

**自包含 SDK bundle（`pnpm build:sdk:bundle`）**：`scripts/build-sdk-bundle.mjs`（Vite 库模式 + Vue / JSX / unplugin-icons / modulePrune / YAML loader）
从入口 `src/sdk/plugin/index.ts` 打包宿主源码与组件，只外置 **6 个共享运行时包**的根及其子路径（`vue` / `vue-router` / `pinia` / `element-plus` / `@element-plus/icons-vue` / `echarts`；`element-plus/es/...`、`echarts/core` 等子路径原样保留）；`@xadmin-io/sdk` 自身不出现在任何 import 说明符里，其余 66 个第三方包（含 axios、lodash-es、dayjs、vue-i18n、@vueuse/core 等）内联。
默认输出到 `@xadmin-io/sdk` 包的 `dist-bundle/` 目录（已 `.gitignore`）：`index.js`（8,686,285 字节 / gzip 2,495,271 字节，构建约 3.5 s，39 个运行时导出）+ `style.css`（222,995 字节）+ `THIRD_PARTY_NOTICES.md`（约 88 KB，随包发布的第三方许可证清单）+
`index.d.ts`（23,875 字节 / 724 行，**自包含类型声明**）；校验产物无 `@/` / `@build/` / `../../../src` / 相对导入 / `@xadmin-io/sdk` / `node_modules/` 残留；
支持 `--out-dir` / `--json`，不改变默认 `pnpm build:sdk` / `pnpm check:sdk` 行为。

**自包含类型声明（`scripts/build-sdk-types.mjs`，由 bundle 构建调用）**：生成 `dist-bundle/index.d.ts`，**精确声明** SDK 插件 API
（`defineExtension` / 扩展点 / runtime 加载器 / `PLUGIN_SDK_VERSION` / `transformI18n` / 字典 / `BaseApi` / `listRows` / `SUCCESS_CODE` /
`isSuccess` / `usePageAuth` / `defineListPage` / `addDialog` / `addDrawer` 等）；宿主组件（`RePlusPage` / `DataTable` / `ReStateContainer` /
`ExtensionSlot`）简化为 `Component`，复杂 props 保留常用字段与开放索引签名；**仅 import `vue` 类型**，无 `@/` / `@build/` / `../../../src` /
`node_modules/` / 相对导入残留；覆盖 39 个运行时导出与 39 个类型导出。**边界**：宿主复杂组件为简化声明，不保证与宿主内部类型逐字段一致；消费者需可解析 `vue` 类型。

**发布就绪打包与校验**：`xadmin-client/packages/xadmin-sdk/package.json` 的 `files` 增加 `dist-bundle`、`main` / `module` / `types` 与默认入口 `exports["."]` 指向自包含产物 `dist-bundle/index.js` + `dist-bundle/index.d.ts`、`exports` 保留 `./bundle` 与 `./bundle/style.css` 兼容别名并增加 `./style.css`、
`scripts` 增加 `build:bundle` / `verify`；新增 `scripts/verify-sdk-package.mjs` + 根 `package.json` 的 `pnpm verify:sdk:package`，
用 `npm pack --dry-run --json --ignore-scripts` 校验包内容（必需 `README.md`、`dist/*`、`dist-bundle/*` 与 `dist-bundle/THIRD_PARTY_NOTICES.md`，且 `package.json` 的 `main` / `module` / `types` / 各 `exports` 目标都确实进入发布包；不含 `src/` / `node_modules/` / 测试）。
**分发契约（2026-12-20 入口切换）**：`@xadmin-io/sdk` 已发布并确认 npmjs latest 1.0.1（`@xadmin-io/cli` latest 1.0.2）；`peerDependencies` 6 项全部 optional（`vue ^3.5.0`、`vue-router ^5.6.0`、`pinia ^4.0.0`、`element-plus ^2.14.0`、`@element-plus/icons-vue ^2.3.0`、`echarts ^6.0.0`），消费方需自行安装（按需）这 6 个共享包，其余 66 个第三方包已内联，`@xadmin-io/sdk` 自身不再 external；`node scripts/verify-sdk-package.mjs` → `{ok:true, problems:[], files:[README.md, dist-bundle/THIRD_PARTY_NOTICES.md, dist-bundle/index.d.ts, dist-bundle/index.js, dist-bundle/style.css, dist/index.d.ts, dist/index.js, package.json], size:2553456}`。
bundle `index.js` 约 8.71 MB（gzip 约 2.50 MB）+ 223 KB 样式；2026-12-18 本地 tarball 干净消费者实测通过；2026-12-20 起发布包默认入口 `.` 即自包含 bundle，`./bundle` 保留为同一产物的兼容别名。
`dist/` 保留为宿主内旧产物（约 40 KB 宿主桥接声明，依赖宿主源码树解析），不再作为发布包默认入口。
**入口定位**：宿主耦合统一收敛到 `xadmin-client/src/sdk/plugin/hostBridge.ts` 单点桥接（`src/sdk/plugin/**` 其余生产模块不再直接导入 `@/…`）；宿主仓库内 `@xadmin-io/sdk` 仍由 alias / `paths` 指向源码门面，执行 `pnpm build:sdk` 仍产出宿主外置的 `dist/`（构建内部物）；对外发布的自包含入口自带一份宿主实现，
其扩展注册表与宿主**不是同一份**（`registerExtension` 写进的是私有注册表，宿主看不到），只适用于不运行在宿主页面里的独立项目；
**runtime 扩展不要直接引用自包含入口产物**（源码写 `@xadmin-io/sdk`，构建时外置、运行时由宿主 import map 提供；`xadmin-ext` 会拒绝 `@xadmin-io/sdk/bundle`，发布包安装用途仍是类型）。
详见 `xadmin-client/packages/xadmin-sdk/README.md`「宿主内旧产物 / 自包含产物」章节。

**runtime 扩展构建工具**：独立包 `@xadmin-io/cli`（`xadmin-client/packages/xadmin-cli/`，bin `xadmin-ext`，规范实现 `src/build-runtime-extension.mjs` + `src/lib/runtime-extension-manifest.mjs`）；
宿主 `pnpm build:runtime-extension`（`scripts/build-runtime-extension.mjs`）兼容转发到该包，行为不变。
命令：`xadmin-ext <source-dir> --out <out-dir> [--version <x.y.z>] [--minify] [--sign-key <pem>] [--key-id <id>] [--json]`（宿主脚本同参数）。
输出 `<out-dir>/<id>/<version>/`：`xadmin.extension.json`、`entry.js`、`style.css`、`locales/*.json`；清单 `entry` 统一重写为 `entry.js`，
剔除旧 `files` / `signature` 后按实际产物重算 SHA-256；共享运行时 **7 项**（`vue` / `vue-router` / `pinia` / `element-plus` / `@element-plus/icons-vue` /
`echarts` / `@xadmin-io/sdk`）外置，唯一清单源 `xadmin-client/packages/xadmin-cli/src/runtime-shared.json`；**普通 npm 依赖会被打包**——能在扩展目录（或其上层）`node_modules` 解析到的依赖由 Vite 打进单文件 `entry.js`（ESM / CommonJS 均可，不复制进产物目录）；宿主内部路径（`@/`、`@build/`、`@xadmin-io/sdk/*` 子路径）、解析不到的裸说明符与 Node 内置模块**构建期直接报错**，构建后再核对产物只残留相对导入与共享清单内的裸说明符；扩展自身相对导入打包；支持 `.ts/.tsx/.js/.jsx/.vue`（`.vue` 依赖已安装的 `@vitejs/plugin-vue`）。
构建机需 Node ≥ 26（`@xadmin-io/cli` 唯一的运行时依赖是 `vite ^8.3.5`，与宿主前端仓对齐的硬要求）。同版本覆盖已有输出目录且内容已变时输出告警（stderr 与摘要 `warnings`）——宿主按版本目录缓存资产，**发布新内容请升版本**。
源码样例 `xadmin-server/examples/extensions/acme-demo/`（含 `shellSlots` / `pages` / `extensionPoints` 贡献与带归属的扩展点定义）。
宿主仓根目录没有 `xadmin-ext` bin：`pnpm exec xadmin-ext` 会报 not found，仓内用 `pnpm build:runtime-extension` 或 `node packages/xadmin-cli/bin/xadmin-ext.mjs`。
`--sign-key` 为 Ed25519 PKCS8 PEM，签名输入与宿主 `extensions_trust.canonical_signature_payload` 一致（递归排序 key、无空格、`ensure_ascii=False`、
Python 风格控制字符转义），输出 `signature: {algorithm:"ed25519", keyId, value}`（已与 Python `cryptography` 交叉验证）；`--json` 输出
`{ok, id, version, outDir, manifestPath, files, entry, styles, locales, signed, problems, warnings}`（`warnings` 为不阻断构建的提醒，始终是数组）。
产物校验与托管：`xadmin extension verify <built-dir>` / `xadmin extension install <built-dir> --dir <BASE_DIR>/extensions`
（校验清单 / `files` SHA-256 / 签名策略后原子落位；`list` / `remove` 管理；`pack` 打 zip、`publish <built-dir> --url <host> --token <t>`
上传到宿主 `/api/xadmin/extensions-admin/install`；详见 [CLI 参考](plugin-api-reference-cli.md)）。
宿主前端「插件管理 → 扩展管理」抽屉（`src/views/system/plugin/components/ExtensionAdminPanel.vue` + `src/api/system/extensionAdmin.ts`，
页面菜单 `SystemPlugin`，路由 `/system/plugin/index`）
提供已安装扩展列表、zip 上传安装（可选 `force`）与移除，按 `list|install|remove:ExtensionAdmin` 权限门控（父菜单 `SystemPlugin`）。
安装 / 移除 / 刷新后抽屉联动运行时（`rescanRuntimeExtensions()` 重新扫描索引：新装的扩展在当前页面即生效，已不在索引中的扩展被卸载），
并以「本页加载状态」列展示每个扩展在当前页面的加载结果（`getRuntimeExtensionLoadStates()`）；同步失败时提示刷新页面。
`@xadmin-io/sdk` 发布链路：`pnpm publish:sdk`（默认 dry-run 预演；`--publish` 需 `NPM_TOKEN`/`NODE_AUTH_TOKEN`，token 不落日志；
`--registry` 默认且只接受 npm 公共仓 `https://registry.npmjs.org/`（仅 https）或本机回环地址（仅供 dry-run / 本地桩测试），
任意外部主机在参数解析阶段报错；CI workflow 不提供 registry 输入，发布目标固定为 npmjs；离线端到端路径由 `build/__tests__/sdkPublishE2e.spec.ts` 的本地桩 registry / 桩 npm 覆盖）。

**门面导出（只增不删）**：

| 分组 | 导出名 |
| --- | --- |
| 列表页 / 只读展示 | `RePlusPage`、`defineListPage`（类型 `DefineListPageOptions`、`DefineListPageResult`、`PageColumn`、`RePlusPageProps`）、`DataTable`、`ReStateContainer`、`ExtensionSlot`（类型 `ExtensionSlotProps`） |
| 权限与 i18n | `usePageAuth`（类型 `Auths`）、`transformI18n` |
| 数据字典 | `getDictItem`、`getDictItems`、`useDict`、`clearDictCache`（类型 `DictItem`、`DictTypeItem`） |
| 弹层 | `addDialog`（类型 `DialogOptions`）、`addDrawer`（类型 `DrawerOptions`） |
| 接口与契约类型 | `BaseApi`、`listRows`、`SUCCESS_CODE`、`isSuccess`（类型 `BaseResult`、`DetailResult`、`Envelope`、`ListResult`、`SearchColumnsItem`、`SearchColumnsResult`、`SearchFieldsItem`、`SearchFieldsResult`） |
| 扩展贡献运行时 | `PLUGIN_SDK_VERSION`（`"1"`）、`defineExtension`、`registerExtension`、`unregisterExtension`、`getExtension`、`listExtensions`、`getShellSlotContributions`、`resetExtensions`（类型 `ExtensionDefinition`、`ExtensionContributions`、`InputRendererContribution`、`ShellSlotContribution`、`ExtensionPageComponent`、`ExtensionPages`） |
| 动态扩展点 | `defineExtensionPoint`、`registerExtensionPoint`、`unregisterExtensionPoint`、`getExtensionPointContributions`、`invokeExtensionPoint`（类型 `ExtensionPointDefinition`、`ExtensionPointContribution`、`ResolvedExtensionPointContribution`、`ExtensionPointHandler`、`ExtensionPointAdapter`、`ExtensionPointAdapterContext`、`ExtensionPointInvokeResult`、`ExtensionPointInvokeSuccess`、`ExtensionPointInvokeError`） |
| runtime 扩展加载器 | `parseRuntimeExtensionManifest`、`loadRuntimeExtension`、`reloadRuntimeExtension`、`unloadRuntimeExtension`、`resetRuntimeExtensions`、`getLoadedRuntimeExtension`、`isRuntimeExtensionLoaded`、`listLoadedRuntimeExtensions`、`listRuntimeExtensions`（类型 `RuntimeExtensionManifest`、`RuntimeExtensionSignature`、`RuntimeExtensionLoadOptions`、`RuntimeExtensionReloadOptions`、`RuntimeExtensionLoadResult`、`LoadedRuntimeExtension`） |

**模块级导出（不在门面清单内，深路径导入属实现路径）**：
- `xadmin-client/src/sdk/plugin/runtime.ts` 再导出：`RUNTIME_EXTENSION_ERROR_CODES`、`RuntimeExtensionError`、
  `RuntimeExtensionErrorCode`、`RUNTIME_EXTENSION_ID_PATTERN`、`RUNTIME_EXTENSION_VERSION_PATTERN`、
  `DEFAULT_RUNTIME_EXTENSION_BASE_URL`（`"/api/xadmin/extensions"`）、`DEFAULT_RUNTIME_EXTENSION_TIMEOUT_MS`（`15000`）、
  `normalizeRuntimeExtensionBaseUrl`、`resolveRuntimeExtensionAssetUrl`、`cancelRuntimeExtensionOperations`、
  `cancelAllRuntimeExtensionOperations`、`createRuntimeExtensionCancelScope`、`enqueueRuntimeExtensionTask`。
- `xadmin-client/src/sdk/plugin/runtimeCancellation.ts`：`createRuntimeExtensionCancelScope`、`enqueueRuntimeExtensionTask`、
  `cancelRuntimeExtensionOperations`、`cancelAllRuntimeExtensionOperations`（及类型 `RuntimeExtensionCancelScope` /
  `RuntimeExtensionTaskContext`）；`runtimeLoader.ts` 亦再导出同一组取消函数。
- `xadmin-client/src/sdk/plugin/runtimeAbort.ts`：`createLinkedAbortScope`、`raceWithCancellation`、`abortSignalPromise`
  与 `LinkedAbortScope` 类型（请求级 AbortController 与取消竞速内部辅助）。
- `xadmin-client/src/plugins/runtimeExtensionLocales.ts`：`DEFAULT_RUNTIME_EXTENSION_LOCALE_TIMEOUT_MS`（`5000`）与
  `syncRuntimeExtensionLocales`（见 §四）。
- `xadmin-client/src/sdk/plugin/runtimeVersion.ts`：`resolveRuntimeExtensionHostVersion(injected?, envVersion?)` 与
  `DEFAULT_RUNTIME_EXTENSION_HOST_VERSION`（宿主版本解析：构建注入 `__XADMIN_HOST_VERSION__` > `VITE_APP_VERSION` > `"0.0.0"`）。
- `xadmin-client/src/sdk/plugin/extensionRegistry.ts`：`getRegisteredPage(component)`（按扩展 `pages` 贡献查询页面组件，供动态路由回退使用；见 §3.1）。

**门面导出核对**：`xadmin-client/src/sdk/plugin/index.ts` 当前导出与上表一致；取消辅助、错误码常量与词条 API 均
**未**进入门面（保持深路径说明，不擅自扩大稳定面）。

## 二、runtime 扩展：清单、加载、热重载与取消

### 2.1 清单协议（`xadmin.extension.json`，`schemaVersion: 1`）

字段白名单严格（未知字段 → `XADM-EXT-001`），`parseRuntimeExtensionManifest(raw)` 校验后返回**深度冻结副本**；不合法抛 `RuntimeExtensionError`。

| 字段 | 约束 |
| --- | --- |
| `schemaVersion` | 必须为 `1` |
| `id` | 匹配 `^[a-z][a-z0-9_-]*$` |
| `name` | 非空字符串（`trim()` 后非空） |
| `version` | 匹配 `^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$`（semver 必填三段） |
| `host` / `sdk` | 可选版本范围字符串（缺省 / 空串不约束）；支持精确、`^x[.y[.z]]`、`~x[.y[.z]]`、`>=`、`>`、`<=`、`<`、`=`，逗号 / 空白为 AND，`\|\|` 为 OR；无法解析按不满足处理 |
| `entry` | 必填安全相对路径 |
| `styles` | 可选字符串数组，每项安全相对路径 |
| `locales` | 可选对象（语言 → 安全相对路径；语言键非空） |
| `files` | 可选对象（安全相对路径 → 64 位十六进制 sha256） |
| `signature` | 可选对象，字段白名单 `{algorithm: "ed25519", keyId: 非空串, value: 合法 base64}` |

安全相对路径：非空、无前后空白、不以 `/` 开头、无反斜杠、无 `//`、无 URL scheme、无 `?` / `#` / 控制字符、路径段不含 `.` / `..`；
违规抛 `XADM-EXT-002`（其余校验失败抛 `XADM-EXT-001`）。资源 URL 形如
`${baseUrl}/${id}/${version}/${relativePath}`（`baseUrl` 默认 `/api/xadmin/extensions`；去尾部 `/`，拒绝查询 / 片段 / 反斜杠 / `.` / `..` /
协议相对 `//`；允许相对路径或 `http(s)` 绝对地址），规范化解析后必须仍位于同一前缀、同源且无查询 / 片段，否则 `XADM-EXT-002`。

**错误码（`RUNTIME_EXTENSION_ERROR_CODES`，协议 001~009）**：

| 码 | 语义 |
| --- | --- |
| `XADM-EXT-001` | 清单 / 索引非法（字段、类型、id、version、semver、签名结构等） |
| `XADM-EXT-002` | 非法路径 / baseUrl / 资源 URL 越界 |
| `XADM-EXT-003` | host / sdk 版本不兼容 |
| `XADM-EXT-004` | 文件 SHA-256 校验和不一致（或校验失败） |
| `XADM-EXT-005` | 入口模块加载失败 / 索引拉取失败 |
| `XADM-EXT-006` | 入口默认导出定义非法（缺默认导出、`defineExtension` 失败、id / version 与清单不一致） |
| `XADM-EXT-007` | 注册或样式注入冲突（同 id 非 runtime 扩展已注册、注册 / 样式失败） |
| `XADM-EXT-008` | 单阶段超时（拉取 / 解析 / 校验 / 动态加载） |
| `XADM-EXT-009` | 操作因扩展卸载 / 重置（代次过期）或外部 `options.signal` 中止而取消，结果已丢弃且无任何副作用（`cancelled: true`） |

**结果形状 `RuntimeExtensionLoadResult`**：`{ok, id, version, definition?, code?, error?, cancelled?}`；失败时 `code` 为 `XADM-EXT-xxx`，
`XADM-EXT-009` 时 `cancelled = true`。加载 / 重载**不向顶层抛错**，所有失败转为该结果。

**选项 `RuntimeExtensionLoadOptions`**：`baseUrl`（默认 `/api/xadmin/extensions`）、`fetchImpl`（默认 `globalThis.fetch`）、
`loadModule`（默认 `import(url)`）、`verifyChecksums`（默认 `true`）、`injectStyle`、`removeStyle`、
`hostVersion`（默认取构建注入 `__XADMIN_HOST_VERSION__`：`XADMIN_HOST_VERSION` 环境变量优先，其次 `package.json` 的 `version`；
未注入时回退 `VITE_APP_VERSION` 再 `"0.0.0"`，见 `runtimeVersion.ts`）、
`sdkVersion`（默认 `PLUGIN_SDK_VERSION` = `"1"`）、`timeoutMs`（默认 `15000`，单阶段超时；负数 / 非有限值回退默认）、
`signal`（可选外部 `AbortSignal`：已中止或后续中止时操作尽快返回 `{ok:false, code:"XADM-EXT-009", cancelled:true}`，
不提交注册 / 样式 / 词条 / 已加载表，旧版本保持可用）。
`RuntimeExtensionReloadOptions` 额外含 `manifest`（已知目标清单时跳过索引拉取，仍走完整校验）。

`loadRuntimeExtension(manifest, options?)` 流程：清单解析 → 按 id 入串行队列 → host/sdk 兼容检查 → URL 解析 →
`files` 存在且 `verifyChecksums !== false` 时逐个拉取并比对 SHA-256（`fetch` 缺失 → `XADM-EXT-004`）→ 动态加载入口默认导出 →
校验定义（`defineExtension`、`id` 与清单一致、定义带 `version` 时必须与清单一致）→ 注册并注入带 `data-xadmin-runtime-ext`
标记的样式。**同 id 旧版本仅在新版本完整成功后切换**（先注册新定义 / 样式再替换记录，失败回滚旧注册并移除新样式）；
同 id 非 runtime 扩展已存在 → `XADM-EXT-007`。同 id 的加载 / 重载按到达顺序串行执行（FIFO 队列，拒绝任务也按序推进）。

### 2.2 热重载、卸载与代次取消

| 导出 | 签名 / 行为 |
| --- | --- |
| `reloadRuntimeExtension` | `reloadRuntimeExtension(id, options?: RuntimeExtensionReloadOptions) -> Promise<RuntimeExtensionLoadResult>`；校验 id 形态（非法 `XADM-EXT-001`）；缺省拉取 `${baseUrl}/index.json`（必须为含 `extensions` 数组的对象）取该 id 最高版本（按 semver 比较，含预发布规则），`options.manifest` 可直接指定；校验清单 id 与目标一致后走完整加载；**失败时旧版本保持 loaded**（注册 / 样式 / 已加载表 / 词条保留）；成功且未取消时按新清单 `locales` 同步词条（清单不再声明 `locales` 则清空旧词条） |
| `unloadRuntimeExtension` | `(id) -> void`；同步：递增该 id 代次（使在途 / 排队操作失效）→ 注销 runtime 词条 → 从扩展注册表移除 → 移除带标记样式（按加载时样式选项）→ 删除已加载表条目；幂等，未加载时也确保取消在途操作与移除词条 |
| `resetRuntimeExtensions` | `() -> void`；**正式导出（管理 / 测试辅助）**：递增全局代次（取消所有 id 在途 / 排队操作）→ 逐个 `unloadRuntimeExtension` → 清空已加载表；不改变宿主其它注册表 |
| `getLoadedRuntimeExtension` | `(id) -> LoadedRuntimeExtension \| undefined`；返回副本 `{id, version, manifest, definition, styleUrls: [...]}` |
| `isRuntimeExtensionLoaded` | `(id) -> boolean` |
| `listLoadedRuntimeExtensions` | `() -> LoadedRuntimeExtension[]`；按 id 升序，仅当前生效版本，返回副本 |
| `listRuntimeExtensions` | `() -> Array<{id, version, manifest}>`；按 id 升序轻量快照 |

**代次取消与外部信号（`XADM-EXT-009`）语义**：每个 id 维护独立代次 + 全局代次；任务入队时捕获当前代次与外部
`options.signal`，在开始前、每个异步阶段后、注册前、提交样式 / 表前、返回前校验。`unloadRuntimeExtension(id)` 使该 id 此前
在途 / 排队操作全部失效，`resetRuntimeExtensions()` 使所有操作失效，外部 `options.signal` 中止使该次操作失效；失效任务返回
`{ok: false, id, version, code: "XADM-EXT-009", cancelled: true, error: "扩展操作已取消：..."}`，**不注册、不写样式、不写已加载表、
不写词条**，旧版本与旧词条保留；取消后不再等待前序未结束的 Promise。卸载 / 中止之后入队的新操作按新代次正常执行。

**取消实现与队列行为（`runtimeAbort.ts` / `runtimeCancellation.ts`）**：

- 每个取消作用域创建请求级 `AbortController`（`createLinkedAbortScope` 链接外部 / 任务级信号，兼容无 `AbortSignal.any` 环境；
  运行时无 `AbortController` 时降级为空操作，退回按代次丢弃结果）并把其 `signal` 传给 `fetch` / 内部请求，外部中止可中止在途网络请求。
- `raceWithCancellation(task, cancelled, createCancelError)` 让任务与取消信号竞速：取消先到以取消错误拒绝，同时**吸收被放弃任务的
  后续 rejection**（不产生未处理 Promise rejection）；`abortSignalPromise` 把信号转成一次性取消 Promise。
- **队列不悬挂**：同 id 任务按 FIFO 队列串行；若前序任务已取消则跳过等待；若当前任务 / 外部信号在排队或等待期间取消，立即结束并返回
  取消结果而**不等待前序永不 resolve 的 Promise**；**永不 resolve 的 `loadModule` 在取消后立即结束且不堵塞后续操作**（已有守护单测）。
  重载时前序取消作用域失效，后续同 id 操作按新代次正常进入队列。

## 三、扩展贡献与动态扩展点

### 3.1 扩展定义与扩展注册表

`ExtensionDefinition`：`{id (匹配 ^[a-z][a-z0-9_-]*$), name?, version?, contributions?, pages?}`；
`contributions` 可含：`inputRenderers`（`[{inputType, search?, form?, detail?}]`，注册时写入 RePlusPage 既有 search / form / detail
渲染器表）、`shellSlots`（`[{slot, component, order?}]`，按 `order` 升序、缺省 0，宿主 `ExtensionSlot` 渲染）、
`extensionPoints`（扩展点 id → 贡献项数组）。

**`pages` 页面贡献（runtime 扩展页面级回退）**：

- 类型：`ExtensionPages = Readonly<Record<string, ExtensionPageComponent>>`，`ExtensionPageComponent = Component | (() => Promise<Component | { default: Component }>)`。
- key 约束：匹配 `^[a-z0-9][a-z0-9_./:-]*$` 且不含 `..`（拒绝空串、前导 `/`、`?`、`#`、大写、空白、路径穿越）；value 必须是对象或函数。
  校验失败抛普通 `Error` 且**不触碰注册表**；`defineExtension` / `registerExtension` 返回冻结副本。
- 匹配规则（`getRegisteredPage(component)`）：先精确匹配 `component` 原值，再归一化匹配——去 `@/`、前导 `/`、`src/` 前缀、
  `.vue/.tsx/.ts/.jsx/.js` 后缀与尾部 `/index`（如 `extensions/acme/index`、`/src/extensions/acme/index.vue` 与 `extensions/acme` 命中同一页面）；
  遍历注册顺序先注册先命中，空 / 空白 `component` 返回 `undefined`。
- 路由回退（`async-routes.ts`）：叶子菜单静态 `src/views` / `src/extensions` 未命中时挂载动态宿主组件（按 `component` 响应式读取 `getRegisteredPage(target)`）：
  路由构建后才注册的页面自动渲染、runtime 扩展重载后自动切换到新组件、卸载后回退兜底提示（与 `MissingRoutePage` 同文案）；
  命中同步组件对象直接渲染，函数值按异步 loader 解析（兼容组件或 `{ default: Component }`），以代次守卫丢弃旧 loader 迟到结果，加载失败告警并回退；
  目录节点 / 空目录行为不变。叶子菜单未命中时**不立即报错**：运行时扩展页面在路由构建时尚未加载（初始化在 `app.mount()` 之后），
  `async-routes.ts` 经 `whenRuntimeExtensionsSettled()` 等初始化结束（就绪 / 失败 / 功能关闭）后仍未命中才 `console.error` 一条
  「动态路由组件未匹配」（同一片段一轮初始化窗口内只判定一次；等待过程本身失败也照常报错），保留真正缺页面文件时的诊断线索。
- 示例：`defineExtension({ id: "acme", pages: { "extensions/acme/page": () => import("./pages/Page.vue") } })`，菜单种子 `component` 写 `extensions/acme/page` 即可命中。
- **边界**：函数值按异步 loader 处理，函数组件建议用 `defineComponent` 包裹（避免被误当 loader 调用）；loader 加载期间渲染空占位。

| 导出 | 签名 / 行为 |
| --- | --- |
| `defineExtension` | `(def) -> ExtensionDefinition`；校验并返回冻结副本（不写注册表）；不合法抛普通 `Error` |
| `registerExtension` | `(def) -> void`；先完整校验（含 id 重复、跨扩展 `extensionPoints` 贡献 id 冲突），失败不留下半注册状态；随后写入注册表并应用 `inputRenderers` |
| `unregisterExtension` | `(id) -> void`；仅从扩展注册表移除（不存在 no-op）；不清空 RePlusPage 渲染器表；已挂载 `ExtensionSlot` 经响应式更新 |
| `resetExtensions` | `() -> void`；清空扩展注册表与动态扩展点定义；不清空 RePlusPage 渲染器表 |
| `getExtension` / `listExtensions` | 按 id 取定义 / 返回已注册扩展副本数组（保持注册序） |
| `getShellSlotContributions` | `(slot) -> ShellSlotContribution[]`（按 `order` 升序） |

### 3.2 动态扩展点

| 导出 | 签名 / 语义 |
| --- | --- |
| `defineExtensionPoint` | `(def: ExtensionPointDefinition) -> ExtensionPointDefinition`；校验并冻结副本（不写注册表）；`id` 匹配 `^[a-z][a-z0-9_.:-]*$`，可选 `version`（非空串，缺省 `"1"`）、`description`（字符串）、`adapter`（函数） |
| `registerExtensionPoint` | `(def, options?: { owner?: string }) -> void`；同 id 重复注册 fail-fast（抛错）；写入响应式注册表。`options.owner` 记录归属（扩展 id）：runtime 扩展**卸载**时它注册的扩展点定义一并清理；不卸载直接**重载**且入口地址变化时，加载器先摘除旧定义再求值新入口，新入口未成功提交（失败 / 取消 / 冲突）则恢复旧定义，入口地址未变时旧定义保持不动。不带 `owner` 的扩展点不随任何扩展清理 |
| `unregisterExtensionPoint` | `(id) -> void`；仅移除扩展点定义（含适配器 / 版本元数据），不存在 no-op |
| `getExtensionPointContributions` | `(pointId) -> ResolvedExtensionPointContribution[]`；空 / 非法 id 返回 `[]`；按 `priority` 降序（缺省 0）、同级保持注册顺序；返回副本并附 `extensionId` |
| `invokeExtensionPoint` | `invokeExtensionPoint<R>(pointId, ...args) -> Promise<ExtensionPointInvokeResult<R>>`；按优先级依次 `await` 带 `handler` 的贡献；单个抛错记入 `errors` 并 `console.warn`，不影响其它贡献；`ok = errors.length === 0` |

**贡献项结构 `ExtensionPointContribution`**（`contributions.extensionPoints: { [pointId]: [...] }`）：

| 字段 | 约束 |
| --- | --- |
| `id` | 必填非空字符串；同一扩展点下单扩展内唯一，跨扩展唯一（`registerExtension` 阶段冲突 fail-fast） |
| `handler` | `(...args: unknown[]) => unknown`（同步或异步）；与 `component` 至少一个 |
| `component` | Vue 组件；与 `handler` 至少一个；仅提供 `component` 的贡献不参与 `invokeExtensionPoint` |
| `priority` | 可选有限数字，缺省 `0` |
| `version` / `apiVersion` | 可选非空字符串；贡献版本取 `apiVersion ?? version` |

**版本适配与异常隔离**：扩展点版本缺省 `"1"`；贡献版本主版本（`^v?(\d+)`）与扩展点一致直接生效；不一致或无法解析时——
扩展点声明了 `adapter` 则调用 `adapter(contribution, ctx)`，`ctx = {pointId, pointVersion, contributionVersion, extensionId}`，
返回部分字段与贡献合并（`id` 缺省保留原贡献 id）或 `null` 跳过，适配抛错也跳过；无适配器则告警跳过；所有告警走 `console.warn`
并带 `[extensions]` 前缀，**不抛错、不阻断其它贡献**；未注册的扩展点按默认版本 `"1"` 校验。
注销扩展（`unregisterExtension` / `resetExtensions`）时其 `extensionPoints` / `shellSlots` 贡献一并消失。

**调用结果 `ExtensionPointInvokeResult<R>`**：`{pointId, ok, results: [{contributionId, extensionId, value}],
errors: [{pointId, contributionId, extensionId, error}]}`；读取贡献阶段抛错时返回 `ok:false` 且 `errors` 含一条
`contributionId=""` / `extensionId=""` 的记录。

## 四、runtime 词条（i18n 内部 API）

runtime 扩展词条由宿主侧管理，**不属于 `@xadmin-io/sdk` 门面导出**，模块路径与行为如下：

| 模块 / 导出 | 签名 / 行为 |
| --- | --- |
| `xadmin-client/src/plugins/runtimeExtensionLocales.ts` → `syncRuntimeExtensionLocales` | `(manifest, options?: {baseUrl?, fetchImpl?, timeoutMs?, signal?, isCancelled?}) -> Promise<boolean>`；按清单 `locales` 逐个 `fetch` JSON 并校验为普通对象后**原子替换**该扩展词条；清单未声明 `locales` 时清空该扩展旧词条；任一语言拉取失败 / 超时 / 注册冲突只 `console.warn` 并保留旧词条；`isCancelled?.()` 或 `signal.aborted` 为真时中止在途请求、不写入任何词条并返回 `false` |
| `xadmin-client/src/plugins/runtimeExtensionLocales.ts` → `DEFAULT_RUNTIME_EXTENSION_LOCALE_TIMEOUT_MS` | 词条 JSON 拉取默认单阶段超时 `5000`（毫秒）；未传 `timeoutMs` 或值非法 / 负数时回落该默认值；传了 `options.timeoutMs` 则复用该值 |
| `xadmin-client/src/plugins/i18n.ts` → `registerRuntimeExtensionLocale` | `(dir, lang, messages) -> void`；语言归一 `zh-CN` / `zh` → `zh-CN`、`en` → `en`，其它抛错；顶层命名空间与宿主 / 静态扩展 / 已加载模块 / 其它 runtime 扩展冲突 fail-fast；同 dir + 同语言相同内容幂等、不同内容抛冲突错；zh 即时生效，en 未懒加载时先登记、宿主 en 合并时并入 |
| `xadmin-client/src/plugins/i18n.ts` → `replaceRuntimeExtensionLocales` | `(extensionId, entries: readonly {lang, messages}[]) -> void`；`extensionId` 可传扩展 id 或 `runtime:` 前缀（内部归一到 `runtime:<id>`）；先完整校验（语言 / 词条值 / 顶层键冲突）再原子切换登记表与归属；**仅移除该扩展注入且归属未变的键**（宿主 / 其它扩展同名键不受影响）；按语言刷新 i18n 语料与响应式版本（en 仅在宿主 en 已加载时写入，否则只登记）；校验失败不留下变更 |
| `xadmin-client/src/plugins/i18n.ts` → `unregisterRuntimeExtensionLocales` | `(extensionId) -> void`；等价 `replaceRuntimeExtensionLocales(extensionId, [])`，清空该扩展注入的全部词条 |
| `xadmin-client/src/plugins/runtimeExtensions.ts` → `getRuntimeExtensionsInitState` / `retryRuntimeExtensionsInit` / `resetRuntimeExtensionsHost` | 初始化诊断与重试：`getRuntimeExtensionsInitState() -> {status, attempts, error?}`；`retryRuntimeExtensionsInit(options?) -> Promise<void>`；`resetRuntimeExtensionsHost()` 中止在途初始化、清理未决重试计时器并复位状态（测试辅助，不卸载已加载扩展） |
| `xadmin-client/src/plugins/runtimeExtensions.ts` → `rescanRuntimeExtensions` | `(options?) -> Promise<RuntimeExtensionsInitState>`；重新扫描扩展索引（管理面板安装 / 移除 / 刷新后的联动入口）：中止在途初始化并重新拉取 `index.json`、逐个加载；已加载的扩展按新索引重新校验加载，索引中已不存在的已加载扩展被卸载；返回结束后的状态快照 |
| `xadmin-client/src/plugins/runtimeExtensions.ts` → `getRuntimeExtensionLoadStates` | `() -> Array<{id, version, status: "loaded" \| "failed", code?, error?}>`；最近一轮初始化中每个扩展的加载结果（按索引顺序，返回副本）；单条失败只告警、不拖垮其余扩展，失败原因可读 |
| `xadmin-client/src/plugins/runtimeExtensions.ts` → `whenRuntimeExtensionsSettled` / `isRuntimeExtensionsSettled` | `() -> Promise<RuntimeExtensionsInitState>` / `() -> boolean`；等待（或同步判断）初始化结束，只等待、不发起初始化；供动态路由把「组件未匹配」的判定推迟到扩展加载完成之后 |

- 词条语言仅支持 `zh-CN`（`zh` 归一）与 `en`；词条值仅接受字符串 / 数组 / 对象嵌套；顶层命名空间归属表用于冲突定位与安全移除。
- 加载路径：`loadRuntimeExtension` 成功后由宿主接入或 `reloadRuntimeExtension` 调 `syncRuntimeExtensionLocales`；`unloadRuntimeExtension`
  自动调 `unregisterRuntimeExtensionLocales`；`resetRuntimeExtensions` 卸载全部条目并注销各自词条。
- 静态扩展词条（`src/extensions/<ext>/locales/{zh-CN,en}.yaml`，构建期合并）与 runtime 词条（加载期 JSON，动态注册）分属两套来源，
  但共用同一顶层键归属检查，冲突即 fail-fast / 告警。

## 五、宿主接入与协议边界

- `xadmin-client/src/plugins/runtimeExtensions.ts` → `initRuntimeExtensions(options?)`：**默认开启**，仅当 `VITE_RUNTIME_EXTENSIONS`
  显式为 `"0"` / `"false"`（忽略大小写与首尾空白）时关闭（判定收敛在 `isRuntimeExtensionsEnabled()`，`main.ts` 与共享运行时注入
  `build/runtimeExtensionShared.ts` 共用同一语义）；开启时拉取 `${baseUrl}/index.json`（形状 `{"extensions": [manifest, ...]}`）并逐个
  `loadRuntimeExtension` + `syncRuntimeExtensionLocales`；单条清单非法 / 加载失败只告警跳过，不阻塞启动；重复调用复用同一 Promise（幂等）。
  **索引级失败重试**：网络 / HTTP / 超时 / 非法格式失败按 `retryDelaysMs`（默认 `[1000, 2000, 4000]`，最多重试 3 次；传 `[]` 关闭；负数 / 非有限值被忽略，超大值钳制到 `setTimeout` 安全上限 `2147483647`）做有界退避重试；
  重试耗尽后状态置 `failed` 并清空在途 Promise 缓存（失败不永久缓存，再次调用可重新发起）。
  `getRuntimeExtensionsInitState()` 返回 `{status: "idle" | "loading" | "ready" | "failed", attempts, error?}` 快照；
  `retryRuntimeExtensionsInit(options?)` 手动重试（加载中复用 Promise、已就绪不重复拉取、空闲 / 失败重新发起）；
  单扩展失败不触发整批重试。`resetRuntimeExtensionsHost()` 为测试辅助（递增代次、中止在途初始化请求并清理未决重试计时器、重置幂等标记与状态，不卸载已加载扩展）；外部 `signal` 已中止时不发起索引请求并回到 `idle`。
- 资产路径：`/api/xadmin/extensions/<id>/<version>/<relative_path>`（与清单 `files` 校验和协议配套）；同源托管，`baseUrl` 可用 `options.baseUrl` 覆盖。
  **资产地址带内容哈希**：清单为入口提供 SHA-256 时为 `…/<entry>?v=<sha256 前 16 位>`，样式 / 词条 / `files` 资产同样按对应文件哈希追加（缺项保持原地址）；校验和拉取、样式 `<link href>`、词条拉取与资产加载共用同一带哈希地址，内容变化即地址变化，同版本重发不会命中浏览器模块映射里的旧实例。
  **入口校验字节即执行字节**：校验通过的入口响应字节经 `Blob`（`text/javascript`）blob URL 执行并在结束后 revoke（入口 fetch 只拉取一次，同入口 URL 复用已校验模块不重复求值）；环境无 `URL.createObjectURL`、CSP 禁止 `blob:` 或入口含相对导入（非自包含）时回退入口 URL 动态导入并告警一次。清单未提供哈希时地址不带查询串（需升版本）；
  **发布新内容请升版本**（同版本重发须重新签名并在服务端覆盖安装，`xadmin-ext` 对「同版本覆盖且内容已变」给出告警）。
- 清单 `signature` 前端只做结构校验（`algorithm="ed25519"`、`keyId`、base64 `value`），**验签以服务端信任策略为准**。
- 版本兼容：`hostVersion` 默认取构建注入 `__XADMIN_HOST_VERSION__`（`XADMIN_HOST_VERSION` 环境变量 > `package.json` 的 `version`；
  未注入回退 `VITE_APP_VERSION` 再 `"0.0.0"`，不再硬编码 `5.1.1`），`sdkVersion` 默认 `PLUGIN_SDK_VERSION`；`host` / `sdk` 范围在加载前校验，
  不满足返回 `XADM-EXT-003`。区间由前端 `src/sdk/plugin/runtimeVersion.ts` 自行解析（npm 语义化版本子集：`^ ~ >= < ||`，预发布段只做字符串比较），
  与后端 `host` / `sdk.backend` 的区间解析不是同一套实现，算符差异以后端插件作者文档为准。
- 超时：`timeoutMs` 为**单阶段**超时（拉取资源、读取响应体、校验和、动态加载解析、索引拉取均有各自计时），非整个加载总时长；
  `loadRuntimeExtension` / `reloadRuntimeExtension` 默认 `15000`，`runtimeExtensionLocales` 未指定时默认 `5000`（`options.timeoutMs` 可覆盖两者）。
- 取消：`options.signal` 中止或 `unloadRuntimeExtension` / `resetRuntimeExtensions` 触发代次取消时返回 `XADM-EXT-009`（`cancelled: true`），
  不提交状态、保留旧版本与旧词条；在途请求通过链接后的 `AbortController.signal` 中止，永不 resolve 的 `loadModule` 取消后立即结束不堵塞队列。
