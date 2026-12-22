# 插件市场上架与安装（管理员 · 第三方开发者）

> 串起「打包 → 生成索引 → 托管/配置源 → 安装授权启用」的闭环。协议字段、信任边界与 HTTP 端点见
> [plugin-distribution-and-ops.md](plugin-distribution-and-ops.md) §八 与
> [ADR-112](../adr/ADR-112-self-hosted-plugin-market-and-source-protocol.md)。

## 一、先分清「模块」「插件」「插件市场」

| 概念 | 是什么 | 入口 / 命令 |
| --- | --- | --- |
| 模块 | 内置功能开关（启停裁剪，不安装新代码） | 系统管理 → 模块管理；`xadmin module list/enable/disable` |
| 插件 | 可安装扩展（runtime `.xadminpkg` / 源码插件） | 系统管理 → 插件管理（上传 / 启停 / 授权 / 健康）；`xadmin runtime ...` / `xadmin plugin install` |
| 插件市场 | 管理员自托管的插件目录（多源发现 / 在线安装升级 / 评价） | 系统管理 → 插件市场（市场 / 插件源 / 评价审核）；`xadmin market index ...` |

演示账号 `admin` 仅只读浏览以上三页（不含安装、上传、授权、启停、源写入）；安装与授权请用管理员账号。

## 二、第三方开发者：从源码到可安装索引

命令在宿主 `xadmin-server/` 下用 `uv run python manage.py xadmin ...` 或已安装的 `xadmin ...` 执行；文件类命令零宿主可用。

```bash
# ① 生成骨架并本地调试（fullstack-runtime 免宿主前端仓；Django app 型用 --template fullstack）
xadmin package create acme-notes --template fullstack-runtime --with-demo-model
xadmin package validate plugins/acme-notes --deep --json
xadmin dev plugins/acme-notes --once --json

# ② 构建前端 runtime 扩展（@xadmin-io/cli 的 xadmin-ext；宿主仓内可用 pnpm build:runtime-extension）
xadmin-ext plugins/acme-notes/frontend --out dist-ext --version 0.1.0

# ③ 打包并签名（归档内含 manifest.json / checksums.txt / sbom.json / signature.ed25519）
xadmin package build plugins/acme-notes/acme_notes \
  --frontend-dir dist-ext/acme-notes/0.1.0 \
  --output dist/acme_notes-0.1.0.xadminpkg \
  --sign-key release.priv --key-id acme-release --force --json
xadmin package verify dist/acme_notes-0.1.0.xadminpkg --json

# ④ 生成插件市场索引（扫描目录内所有 .xadminpkg；同 id 多版本自动聚合，latest 按 PEP 440 取最大值）
xadmin market index build --dir dist --output dist/xadmin-plugin-index.json \
  --source-id acme --source-name "Acme 插件源" \
  --base-url https://plugins.example.com/acme \
  --generated-at 2026-12-22T00:00:00Z --force --json
xadmin market index verify dist/xadmin-plugin-index.json --json
```

- `--base-url` 用于拼接版本 `downloadUrl`（`<base-url>/<归档文件名>`）；省略时写相对文件名，由源索引 URL 解析。
- 带 `signature.ed25519` 的归档会自动写入索引版本的 `signature{algorithm,keyId,value}`；未签名归档不写该字段。
- 索引字段与上限以 `plugin_market/services/index_protocol.py` 为准（`schemaVersion: 1`）；`market index verify` 可本地自检，
  服务端刷新源时仍会按同一协议再次校验（`XADM-PKG-441`）。

### 托管索引源

1. **静态索引源**：把 `dist/*.xadminpkg` 与 `xadmin-plugin-index.json` 放到同一静态目录（对象存储 / 内网 nginx），
   保证索引 URL 与 `downloadUrl` 主机在同一主机或 `allowed_hosts` 白名单内。
2. **GitHub Releases 源**：在 Release 上传 `.xadminpkg` 资产（附 `digest`、同名 `.sha256` 或源配置 `pinned_sha256` 三者之一，
   否则条目不可安装）；仅解析 Release 资产，不支持源码分支直装。

### 官方索引维护

- **默认官方源地址**：`https://docs.dvcloud.xin/plugins/xadmin-plugin-index.json`（`DEFAULT_OFFICIAL_INDEX_URL`），
  优先级为环境变量 `XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL` → 同名 Django settings → 默认地址；初始条目为官方示例
  runtime 插件 `xadmin_runtime_plugin`（`examples/plugins/xadmin-runtime-plugin`）。索引与 `.xadminpkg` 放在文档站静态目录
  `xadmin-docs/public/plugins/`，随文档站发布。
- **签名与信任**：官方签名私钥不入仓（keyId `official-market`），公钥为 `extensions/trusted_keys/official-market.pub`；
  CI 从 secret `XADMIN_OFFICIAL_MARKET_SIGNING_KEY` 读取私钥。
- **构建命令**：

```bash
python scripts/build_official_plugin_market_index.py \
  --output-dir dist/official-plugin-market \
  --sign-key ~/.config/xadmin/official-market.key \
  --docs-dir ../xadmin-docs --force --json
```

  默认输入 `examples/plugins/xadmin-runtime-plugin`、`--base-url https://docs.dvcloud.xin/plugins`、
  `--source-id official`、`--source-name "xadmin 官方插件源"`；脚本生成确定性签名 `.xadminpkg`，用 `--trusted-keys`
  可信公钥目录强制验签，再复用 `xadmin market index build/verify` 生成并校验 `xadmin-plugin-index.json`。
- **更新流程**：本地执行上条命令并提交/同步到 `xadmin-docs/public/plugins/`（或手动触发
  `.github/workflows/build-official-plugin-market-index.yml` 下载 `official-plugin-market` artifact）→ 将
  `xadmin-plugin-index.json` 与 `.xadminpkg` 同步到 `xadmin-docs/public/plugins/` → 随文档站发布。

## 三、管理员：配置源、安装、授权与启用

1. **插件源**：系统管理 → 插件市场 → 插件源 → 新增：选「静态索引」填索引 URL，或选「GitHub Releases」填 `owner/repo`；
   保存后点「测试 / 刷新」。内网或回环地址需显式勾选允许私网（SSRF 防护默认拒绝）。
2. **在线安装**：插件市场 → 选插件 → 安装；后端依次校验摘要、包内清单与 Ed25519 签名，走既有授权与沙箱链路。
3. **本机上传**：系统管理 → 插件管理 → 上传 `.xadminpkg`（≤20 MiB）→ 启用 / 升级 / 生成权限授权。
4. **命令行等价**：

```bash
xadmin runtime install dist/acme_notes-0.1.0.xadminpkg --enable --json
xadmin package grant acme_notes extension.register --json
xadmin runtime enable acme_notes --json
```

- 生产严格模式默认开启：先 `runtime install` 托管，再 `package grant` 授权，最后 `runtime enable`；未签名归档需显式
  `allow-unsigned`（不推荐生产）。
- 官方内置包（`builtin` 只读投影）不走在线安装，在「模块管理」启停；第三方 runtime 插件才出现在市场可安装条目中。

## 四、常见问题

| 现象 | 处理 |
| --- | --- |
| 市场看不到可安装插件 | 官方源默认指向 `https://docs.dvcloud.xin/plugins/xadmin-plugin-index.json`（含官方示例 runtime 插件），索引暂不可达时只写 `last_error`；可用 `XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL` 覆盖默认地址，离线/内网走自定义源（勾选 `allow_private_network`）或 GitHub Releases 源，也可在「插件管理」本机上传；官方内置包仍是只读表（不走在线安装） |
| 刷新源报 `XADM-PKG-441` | 索引 JSON 不合协议或字段越界；用 `xadmin market index verify <index.json>` 定位后重新生成 |
| 安装报 `XADM-PKG-443` | 归档 sha256 或包内清单 `id`/`version` 与索引不一致；重新生成索引并确认下载的是同一文件 |
| 安装报 `XADM-PKG-403` | 签名策略为 `signed-only` 但归档未签名或验签失败；用可信私钥重签并配置可信公钥 |
| 启用报 `XADM-PKG-410` | 严格模式下未授权；`xadmin package grant <id> <permissions...>` 后重载/启用 |
| 演示账号看不到插件 / 模块入口 | 演示角色仅只读开放三个页面；安装与写操作需管理员账号（见 [permissions.py](../../packages/xadmin-demo-seed/demo_seed/permissions.py)） |
