# 自建 PyPI / npm 仓库参考部署（devpi + Verdaccio + Caddy）

本目录是 [自建 PyPI / npm 仓库方案](../../docs/ops/self-hosted-registry.md) 的**参考部署资产**：
单机 Docker Compose 编排 `devpi-server`（PyPI 兼容索引）+ `Verdaccio`（npm registry）+ `Caddy`
（TLS / 反向代理 / 写接口来源限制），带持久卷、健康检查、初始化与备份恢复脚本。

> 状态：参考部署与验证资产；不包含真实域名、证书、口令或 CI 配置变更。
> 生产落地前仍需确认方案文档 §十一 的开放决策（正式域名、读写权限、发布策略、运维归属等）。

## 目录结构

```text
ops/registry/
├── docker-compose.yml              # devpi / verdaccio / proxy / tools 编排与持久卷、健康检查
├── .env.example                    # 域名/端口/来源白名单/凭据占位符模板
├── .gitignore                      # 忽略 .env、backups/、config/certs/
├── devpi/
│   ├── Dockerfile                  # 固定版本 devpi-server + devpi-client 镜像
│   └── entrypoint.sh               # 首次启动用 DEVPI_ROOT_PASSWORD 执行 devpi-init
├── config/
│   ├── caddy/Caddyfile             # 反代、HTTP/HTTPS、写接口与 devpi 管理端点来源限制
│   └── verdaccio/
│       ├── config.yaml             # uplink 公共 npm、htpasswd/JWT、仅 @xadmin-io/* 可发布
│       └── ensure-user.mjs         # 初始化 htpasswd（bcrypt）的一次性脚本
└── scripts/
    ├── gen-self-signed-cert.sh     # 生成内网/测试用自签 CA + 服务端证书
    ├── init.sh                     # 启动 + devpi 账号/索引 + verdaccio 账号初始化（幂等）
    ├── backup.sh                   # 备份数据卷 + config（含证书与可选 .env）
    ├── restore.sh                  # 从备份恢复并重启
    └── cleanup.sh                  # down -v 移除容器/网络/卷（保留本地文件）
```

## 部署拓扑与安全边界

| 服务 | 容器内端口 | 宿主机端口（默认） | 说明 |
|---|---|---|---|
| `devpi` | `3141` | `127.0.0.1:3141`（调试用） | PyPI Simple API + 上传端点；仅 `root` 可建用户/索引；索引 `volatile=False` 不可覆盖已发布版本 |
| `verdaccio` | `4873` | `127.0.0.1:4873`（调试用） | npm 协议；`@xadmin-io/*` 仅发布账号可写，其它 scope 只读并代理 npmjs；`max_users=-1` 禁止注册 |
| `proxy`（Caddy） | `8080` / `8443` | `0.0.0.0:8080`（HTTP）/ `0.0.0.0:8443`（HTTPS） | 按 Host 路由 `PYPI_DOMAIN` / `NPM_DOMAIN`；写方法与管理端点限制来源 |

边界约定：

- **读取**：`GET/HEAD` 默认公开（可按内网防火墙 / 来源白名单进一步收紧）；`@xadmin-io/*` 不配置 uplink 代理。
- **写入**：`POST/PUT/PATCH/DELETE` 仅允许 `WRITE_ALLOWED_CIDRS` 中的来源（默认仅回环），否则 Caddy 返回 `403`；
  放行后仍由 devpi（Basic 账号）与 Verdaccio（发布账号 / JWT token）校验，禁止匿名上传。
- **管理端点**：devpi `/+status`、`/+api*`、`/+login`、`/+logout`、`/+admin*` 同样限制到 `WRITE_ALLOWED_CIDRS`。
- **上游代理**：索引 `root/${DEVPI_INDEX}` 以 `root/pypi` 为 base，第三方依赖通过 devpi 上游代理/缓存解析；
  上游地址由 `DEVPI_PYPI_MIRROR_URL` 控制（默认 `https://pypi.org/simple/`，受限网络可改为内部/区域镜像后重跑 `scripts/init.sh`）。
- **TLS**：`8443` 使用挂载证书（真实证书或自签）；`8080` 仅供受信内网/回环或迁移期使用，生产建议只暴露 `8443` 或前置防火墙。
- **凭据**：全部通过 `.env` / 密钥管理系统注入；仓库中只保留 `CHANGE_ME_*` 占位符。`.env` 建议 `chmod 600`。

### 来源 IP 与 Docker userland-proxy（必须确认）

Caddy 的来源限制基于 TCP 对端地址（`remote_ip`）。Linux 上 Docker 默认启用 `userland-proxy` 时，
经 `docker-proxy` 端口映射的请求源地址会被改写为 Docker 网桥网关（如 `172.18.0.1`），
**无法区分真实客户端**，导致 `WRITE_ALLOWED_CIDRS` 不能按真实来源生效。

建议在部署机 `/etc/docker/daemon.json` 设置并重启 Docker（恢复原状时移除该配置并再次重启）：

```json
{ "userland-proxy": false }
```

之后请求经 iptables DNAT 保留真实源 IP（可用 Caddy 访问日志里的 `remote_ip` 核对）。
若暂不能修改 Docker 守护配置，只能把网桥网段加入 `WRITE_ALLOWED_CIDRS` 作为本地验证，
但该模式下所有经端口映射的来源都会折叠为网关 IP，**不能视为来源隔离**，应改用 host 网络或前置四层代理。

## 前置要求

- Docker Engine 24+ 与 Docker Compose v2（支持 `docker compose up --wait` / `run --volume`）。
- 宿主机可访问 PyPI（首次构建 devpi 镜像与 uplink 代理；离线环境可用 `PIP_INDEX_URL` 指向内网镜像）与公共 npm。
- `openssl`（仅生成自签证书时需要）。
- 域名解析 / 证书：由团队统一提供；本目录不包含任何真实域名或证书。

## 部署步骤

```bash
cd xadmin-server/ops/registry     # 或部署副本目录

# 1. 准备环境文件并替换所有占位符（域名、口令、来源白名单）
cp .env.example .env
chmod 600 .env
# 编辑 .env：
#   PYPI_DOMAIN / NPM_DOMAIN              例如 pypi.registry.internal / npm.registry.internal
#   WRITE_ALLOWED_CIDRS                   仅填 CI runner / 跳板机 / 管理网段
#   DEVPI_ROOT_PASSWORD / DEVPI_PUBLISH_PASSWORD / VERDACCIO_PUBLISH_PASSWORD  强随机口令

# 2. 准备 TLS 证书（二选一）
# 2a. 内网/测试：生成自签 CA（ca.crt）与服务端证书（tls.crt/tls.key），SAN 自动含两个域名与 127.0.0.1
scripts/gen-self-signed-cert.sh
# 2b. 生产：将受信 CA 签发的证书放到 ${TLS_CERT_DIR}/tls.crt 与 tls.key（目录由 TLS_CERT_DIR 指定）

# 3. 启动并初始化账号 / 索引（幂等，可重复执行）
scripts/init.sh
```

`init.sh` 会依次执行：

1. `docker compose up -d --wait` 启动服务并等待健康检查；
2. 以 `DEVPI_ROOT_PASSWORD` 登录 devpi `root`，按 `DEVPI_PYPI_MIRROR_URL` 设置 `root/pypi` 上游地址，
   并创建发布账号 `${DEVPI_PUBLISH_USER}` 与索引 `root/${DEVPI_INDEX}`
   （`type=stage`、`bases=root/pypi`、`volatile=False`、`acl_upload=root,<发布账号>`）；
3. 用 `bcrypt` 写入 Verdaccio `htpasswd`（`${VERDACCIO_PUBLISH_USER}`，必须与
   `config/verdaccio/config.yaml` 中 `@xadmin-io/*` 的 `publish` ACL 一致）。

> devpi 首次初始化口令只在数据卷为空时由 `DEVPI_ROOT_PASSWORD` 注入；修改 root 口令请使用
> `docker compose exec devpi devpi-passwd root`（交互式）并同步更新密钥记录。

## 初始化账号 / Token

### PyPI（devpi）

- 读取：`https://${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}/root/${DEVPI_INDEX}/+simple/`（匿名可读；如需私有读取可再在反代加鉴权/IP 白名单）。
- 上传：`https://${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}/root/${DEVPI_INDEX}/`，使用 Basic 账号
  `${DEVPI_PUBLISH_USER}` + `${DEVPI_PUBLISH_PASSWORD}`（devpi 不使用 PyPI API token）。
- 发布账号只拥有该索引的 `acl_upload` 权限；`volatile=False` 时重复上传同版本/同文件返回 `409`，版本不可覆盖。

### npm（Verdaccio）

htpasswd 账号由 `init.sh` 写入持久卷 `/verdaccio/storage/htpasswd`。使用 npm 账号登录换取 JWT token（有效期 30d）：

```bash
# 方式 A（推荐，非交互）：调用 npm login API 获取 token（口令从环境变量读取，避免进入 shell 历史）
# 注意：Verdaccio 6 对已有账号登录要求 Basic 头（-u）；缺少 Basic 头会被当成新用户注册，
# 而 max_users=-1 会返回 409 "user registration disabled"。
export NPM_REGISTRY="https://${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/"
export NODE_EXTRA_CA_CERTS=/path/to/ca.crt    # 自签 CA 时需要；受信证书可省略
export NPM_USER="xadmin-publisher"
read -rs NPM_PASSWORD                         # 输入 ${VERDACCIO_PUBLISH_PASSWORD}，不回显
NPM_TOKEN="$(curl -fsS -u "${NPM_USER}:${NPM_PASSWORD}" -X PUT \
  -H 'Content-Type: application/json' \
  -d "{\"name\":\"${NPM_USER}\",\"password\":\"${NPM_PASSWORD}\",\"email\":\"publisher@example.invalid\"}" \
  "${NPM_REGISTRY}-/user/org.couchdb.user:${NPM_USER}" | node -pe 'JSON.parse(require("fs").readFileSync(0,"utf8")).token')"
unset NPM_PASSWORD
```

> 也可以交互执行 `npm login --registry "${NPM_REGISTRY}" --userconfig ~/.npmrc`；发布与客户端配置应使用
> `${XADMIN_NPM_TOKEN}` 之类环境变量注入，不要把 token 写入仓库。不同 Verdaccio / npm 版本的 login 端点以实际返回为准。

## 发布端配置示例

以下变量名称与现有发布脚本口径对齐（`UV_PUBLISH_USERNAME` / `UV_PUBLISH_PASSWORD` / `UV_PUBLISH_TOKEN`，
`XADMIN_*_PUBLISH_URL` 等）；真实值来自 CI secrets。

### PyPI（`uv publish` / 现有脚本）

```bash
# 在 xadmin-server 仓库构建（示例：xadmin-common；版本事实源仍是包内/脚本定义）
uv build --package xadmin-common --out-dir dist

export UV_PUBLISH_URL="https://${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}/root/${DEVPI_INDEX}/"
export UV_PUBLISH_USERNAME="xadmin-publisher"
export UV_PUBLISH_PASSWORD="<from secret>"     # 或 .netrc / keyring，勿写入命令行参数与仓库

uv publish --publish-url "$UV_PUBLISH_URL" dist/xadmin_common-*.whl dist/xadmin_common-*.tar.gz
# 现有脚本也可复用：
#   XADMIN_PYPI_PUBLISH_URL="$UV_PUBLISH_URL" python scripts/release_pypi_package.py publish --package ... --upload
#   XADMIN_COMMON_PUBLISH_URL="$UV_PUBLISH_URL" python scripts/release_kernel.py publish --upload
```

使用 `twine` 时：`twine upload --repository-url "$UV_PUBLISH_URL" -u "$UV_PUBLISH_USERNAME" -p "$UV_PUBLISH_PASSWORD" dist/*`。
如自签 CA，为 uv / pip 指定信任（见下文「客户端使用」）。

### npm（`npm publish`）

```bash
# 待发布 tarball 可由 npm pack 生成（在 xadmin-client/packages/xadmin-sdk 下）
npm pack --pack-destination /tmp/registry-dist

# 项目级 .npmrc（chmod 600，不提交；token 由环境变量注入）：
cat > /tmp/publish.npmrc <<EOF
@xadmin-io:registry=https://${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/
//${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/:_authToken=\${XADMIN_NPM_TOKEN}
EOF
chmod 600 /tmp/publish.npmrc

export XADMIN_NPM_TOKEN="<from secret>"       # 由上文登录 API / CI secret 获取
export NODE_EXTRA_CA_CERTS=/path/to/ca.crt     # 仅自签 CA 时需要
npm publish /tmp/registry-dist/xadmin-io-sdk-*.tgz \
  --registry="https://${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/" \
  --userconfig=/tmp/publish.npmrc \
  --access public
```

> 仅 `@xadmin-io/*` 允许发布；发布到其它包名会被 Verdaccio 拒绝（`403`）。Verdaccio 自建源不支持
> GitHub OIDC provenance，按方案文档 §5.2 需在 CI 侧显式记录 provenance 策略（本目录不改现有 workflow）。

## 客户端使用示例

### pip

```bash
pip install \
  --index-url "https://${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}/root/${DEVPI_INDEX}/+simple/" \
  --cert /path/to/ca.crt \
  xadmin-common
# --cert 仅自签/内部 CA 需要；系统信任库已导入可省略
```

- 若索引已配置 `bases=root/pypi`，第三方依赖通过该索引代理解析，无需 `--extra-index-url`。
- 受限/弱网环境若上游镜像很慢，可先把 `DEVPI_PYPI_MIRROR_URL` 指向可达的内部/区域 PyPI 镜像并重跑
  `scripts/init.sh`；仅验证包本体下载/导入时可用 `--no-deps`（生产验证仍应解析依赖并校验 hash）。
- 禁止用 `--trusted-host` 绕过 TLS 校验（生产必须有效 TLS；自签请显式信任 `ca.crt`）。
- 私有只读场景将凭据放入 `~/.netrc` / keyring / CI secret，不写入命令行与仓库。

### uv

```bash
uv pip install \
  --index-url "https://${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}/root/${DEVPI_INDEX}/+simple/" \
  xadmin-common
# 自签/内部 CA：把 ca.crt 导入系统信任库，或：
export SSL_CERT_FILE=/path/to/ca.crt
export UV_SYSTEM_CERTS=1
```

或在 `pyproject.toml` 配置索引（占位示例）：

```toml
[[tool.uv.index]]
name = "xadmin"
url = "https://${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}/root/${DEVPI_INDEX}/+simple/"
default = true
```

### npm / pnpm

`~/.npmrc` 或项目 `.npmrc`（权限 600，不提交）：

```ini
@xadmin-io:registry=https://${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/
//${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/:_authToken=${XADMIN_NPM_TOKEN}
```

公共依赖仍然走默认 `https://registry.npmjs.org/`（如需单入口可配置 `registry=https://${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/`
走 Verdaccio uplink 代理）。自签/内部 CA：

```bash
export NODE_EXTRA_CA_CERTS=/path/to/ca.crt
# npm
npm view @xadmin-io/sdk --registry="https://${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/"
npm install @xadmin-io/sdk
# pnpm
pnpm add @xadmin-io/sdk
```

### 自签证书验证示例（curl）

```bash
# 在可解析域名的客户端；或用 --resolve 指向部署机 IP（占位符替换为实际内网地址）
REGISTRY_HOST_IP="10.0.0.10"
curl -fsS --cacert config/certs/ca.crt \
  --resolve "${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}:${REGISTRY_HOST_IP}" \
  "https://${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}/healthz"
curl -fsS --cacert config/certs/ca.crt \
  --resolve "${NPM_DOMAIN}:${PROXY_HTTPS_PORT}:${REGISTRY_HOST_IP}" \
  "https://${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/-/ping"
```

## 健康检查

```bash
docker compose ps                     # 三个服务应为 healthy
# 代理健康检查（按 Host 路由；HTTP/HTTPS 均可）
curl -fsS -H "Host: ${PYPI_DOMAIN}:8080" http://127.0.0.1:8080/healthz
curl -fsS --cacert config/certs/ca.crt --resolve "${PYPI_DOMAIN}:8443:127.0.0.1" \
  "https://${PYPI_DOMAIN}:8443/healthz"
# devpi 状态（仅允许来源访问）与 Simple API
curl -fsS -H "Host: ${PYPI_DOMAIN}:8080" http://127.0.0.1:8080/root/${DEVPI_INDEX}/+simple/
# Verdaccio 存活探针
curl -fsS -H "Host: ${NPM_DOMAIN}:8080" http://127.0.0.1:8080/-/ping
```

## 备份与恢复

```bash
# 备份（会短暂停止 devpi/verdaccio/proxy 以保证一致性，结束后自动恢复）
scripts/backup.sh                     # 输出到 ./backups/registry-backup-<UTC>.tar.gz（chmod 600）
# 或指定输出目录
scripts/backup.sh /path/to/backups

# 恢复（覆盖数据卷与 config/、.env；需显式确认）
scripts/restore.sh ./backups/registry-backup-*.tar.gz --yes
```

- 备份内容：`devpi-data` 数据卷、`verdaccio-data` 数据卷（含 htpasswd 与包存储）、`config/`（含证书与反代/Verdaccio 配置）、
  以及存在时的 `.env`（凭据）。
- 归档含敏感信息（口令、htpasswd、TLS 私钥、.env），务必加密后存放并限制访问。
- 恢复前建议先备份当前状态；恢复后验证健康检查、已有包可安装与新增发布 dry-run。
- 演练口径：临时部署 → 上传包 → 备份 → 删除容器/卷 → 用备份恢复 → 校验包元数据与下载 hash 一致。

## 清理步骤

```bash
# 停止并移除容器、网络与命名卷（不可恢复，先确保已备份）
scripts/cleanup.sh
# 等价于：docker compose --profile tools down -v --remove-orphans

# 彻底清理本地敏感文件/生成物（按需手动执行；确认不再需要备份与证书）
rm -f .env config/certs/* backups/*
rmdir config/certs backups 2>/dev/null || true
# 如曾在本机导入自签 CA，请同步从系统信任库移除
# 如为来源限制修改过 /etc/docker/daemon.json（userland-proxy），按原状恢复后重启 Docker
```

## 生产化注意事项（未在本目录实现）

- 正式域名、DNS、受信 TLS 证书与自动续期由团队统一管理；本目录只提供自签脚本与参数化证书路径。
- 多副本 / 高可用、对象存储、监控告警（401/403/5xx、磁盘、上游回源失败、备份失败）需按方案文档 §八另行建设；
  本参考为单机部署。
- CI workflow 指向自建源（PyPI `*_PUBLISH_URL` / Basic Auth 可选 secrets、npm `XADMIN_NPM_REGISTRY_URL` / `XADMIN_NPM_PUBLISH_TOKEN`）、
  provenance 策略与发布后干净环境核验已随 2026-12-21 批次落地（见方案文档 §六 / §十二 与 `docs/ops/release-channels.md`）；
  离线导出/导入演练、真实域名/TLS/公网访问与仓库运维归属仍属后续确认项。
- Phase 0 开放决策推荐默认值与待业务确认项登记在 `docs/ops/self-hosted-registry.md` §十二。
