# acme-demo runtime 扩展（源码样例）

第三方 runtime 扩展的源码样例：不改宿主源码，经 `xadmin-ext` 构建成宿主可加载的版本化产物。
仓内 `xadmin-server/extensions/acme-demo/1.0.0/` 是**已签名产物**（E2E、单测与文档以它为样例），
只演示了 `shellSlots` 与词条；本目录是对应的源码，并补齐了 runtime 扩展的四类能力。

> 签名私钥不在仓内，已签名产物无法由本目录逐字节复现。这里只保证「能用你自己的密钥构建并签名」。

## 目录

```
acme-demo/
├── xadmin.extension.json   # 清单：id / version / host / sdk 兼容范围 / entry / styles / locales
├── entry.ts                # 入口（也可是 .js / .jsx / .tsx / .vue）
├── style.css               # 样式，类名以 acme-demo- 前缀隔离
└── locales/
    ├── zh-CN.json          # 词条，顶层键 acmeDemo 即命名空间
    └── en.json             # zh-CN / en 必须成对
```

## 入口演示的四类能力

| 能力 | 入口里的写法 | 生效方式 |
| --- | --- | --- |
| 壳层插槽 | `contributions.shellSlots: [{ slot: "navbar-actions", component }]` | 宿主顶栏动作区渲染组件 |
| 页面贡献 | `pages: { "extensions/acme-demo/index": AcmeDemoPage }` | 菜单种子的 `component` 写 `extensions/acme-demo/index` 即命中，无需改前端路由 |
| 扩展点贡献 | `contributions.extensionPoints["acme-demo.greeting"]: [{ id, handler, priority }]` | 其它代码用 `invokeExtensionPoint` 调用 |
| 扩展点定义 | `registerExtensionPoint(def, { owner: "acme-demo" })` | 入口求值期执行；`owner` 让卸载 / 重载时由加载器清理，重载后再次注册不会抛「扩展点已注册」 |

入口只从宿主共享运行时导入：`vue`、`element-plus`、`@xadmin-io/sdk`（完整清单见
`xadmin-client/packages/xadmin-cli/src/runtime-shared.json`）。这些说明符在产物中保持外置，由宿主
import map 提供，扩展不会带进第二份 Vue。普通 npm 依赖只要能在本目录（或其上层）解析，就会被打进
单文件 `entry.js`；宿主内部路径（`@/`、`@build/`、`@xadmin-io/sdk/*` 子路径）不可用，构建期直接报错。

## 构建与签名

在 `xadmin-client/` 下执行（全局安装过 `@xadmin-io/cli` 时可直接用 `xadmin-ext`）：

```bash
# 1. 生成自己的 Ed25519 密钥（私钥不要入库）
openssl genpkey -algorithm ed25519 -out /path/to/signing.pem
openssl pkey -in /path/to/signing.pem -pubout -out /path/to/acme-demo.pub

# 2. 构建并签名，产物写入 <out>/acme-demo/1.0.0/
node packages/xadmin-cli/bin/xadmin-ext.mjs \
  ../xadmin-server/examples/extensions/acme-demo \
  --out /path/to/dist --sign-key /path/to/signing.pem --key-id acme-demo --json

# 3. 把公钥放到宿主可信目录（文件名 = keyId），否则验签不通过
#    <BASE_DIR>/extensions/trusted_keys/acme-demo.pub
```

- `--key-id` 缺省取私钥文件名（去掉扩展名）：私钥叫 `signing.pem` 时 keyId 就是 `signing`，
  宿主必须有 `trusted_keys/signing.pub`。建议像上面这样显式传 `--key-id`。
- 清单的 `files` 校验和与 `signature` 由构建工具重算，不要手改产物；改了内容就重新构建签名。
- 开发 / 测试环境默认 `allow-unsigned`，可省略 `--sign-key` 先验证功能；生产默认 `signed-only`。

### 发布新内容请升版本

宿主按 `<id>/<version>` 地址缓存扩展资产。入口地址会带清单里的文件哈希（`entry.js?v=<sha256 前 16 位>`），
所以**同版本重发**时已打开的页面能拿到新入口模块；但样式、词条仍按原地址缓存，签名也必须重做并在
服务端覆盖安装。构建工具检测到「同版本覆盖且内容已变」会给出告警。发布新内容请改清单 `version`
（或传 `--version x.y.z`）。

## 安装与菜单

```bash
# 校验并安装到宿主扩展目录（也可以用 zip 经「代码生成 → 扩展管理」上传）
python manage.py xadmin extension verify  /path/to/dist/acme-demo/1.0.0
python manage.py xadmin extension install /path/to/dist/acme-demo/1.0.0
```

页面贡献需要一条菜单：在所属应用 / 插件包的 `seeds/menu.json` 里登记页面菜单，
`component` 写 `extensions/acme-demo/index`，灌种子后即可在导航中看到「Acme 示例页面」。
没有这条菜单时，顶栏的 `shellSlots` 组件与扩展点仍然生效，只是没有入口打开示例页面。

安装 / 移除后，在「代码生成 → 扩展管理」抽屉里会自动重新扫描索引，新装或已移除的扩展在当前页面
即时生效，抽屉里的「本页加载状态」列可以看到每个扩展在当前页面的加载结果。

## 相关文档

- 构建工具：`xadmin-client/packages/xadmin-cli/README.md`
- 宿主前端接入与导入边界：`xadmin-client/src/extensions/README.md`
- SDK 门面与扩展贡献 API：`xadmin-server/docs/guide/plugin-api-reference-frontend.md`
