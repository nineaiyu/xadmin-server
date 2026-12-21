#!/usr/bin/env bash
# 部署/初始化参考脚本：启动 compose，创建 devpi 发布账号与索引，创建 verdaccio 发布账号。
# 前置：cp .env.example .env 并替换全部 CHANGE_ME_* 占位符；准备 TLS 证书。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [ ! -f .env ]; then
  echo "缺少 .env：请先 cp .env.example .env 并替换占位符后再执行" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1091
. ./.env
set +a

: "${DEVPI_ROOT_PASSWORD:?DEVPI_ROOT_PASSWORD 未设置}"
: "${DEVPI_PUBLISH_PASSWORD:?DEVPI_PUBLISH_PASSWORD 未设置}"
: "${VERDACCIO_PUBLISH_PASSWORD:?VERDACCIO_PUBLISH_PASSWORD 未设置}"
DEVPI_PUBLISH_USER="${DEVPI_PUBLISH_USER:-xadmin-publisher}"
DEVPI_PUBLISH_EMAIL="${DEVPI_PUBLISH_EMAIL:-publisher@example.invalid}"
DEVPI_INDEX="${DEVPI_INDEX:-xadmin}"
VERDACCIO_PUBLISH_USER="${VERDACCIO_PUBLISH_USER:-xadmin-publisher}"
TLS_CERT_DIR="${TLS_CERT_DIR:-./config/certs}"
PYPI_DOMAIN="${PYPI_DOMAIN:-pypi.registry.localhost}"
NPM_DOMAIN="${NPM_DOMAIN:-npm.registry.localhost}"
PROXY_HTTPS_PORT="${PROXY_HTTPS_PORT:-8443}"

for value in "$DEVPI_ROOT_PASSWORD" "$DEVPI_PUBLISH_PASSWORD" "$VERDACCIO_PUBLISH_PASSWORD"; do
  case "$value" in
    CHANGE_ME_*|"")
      echo "检测到占位符或空口令，请修改 .env 中的凭据" >&2
      exit 1
      ;;
  esac
done

if [ ! -f "${TLS_CERT_DIR}/tls.crt" ] || [ ! -f "${TLS_CERT_DIR}/tls.key" ]; then
  cat >&2 <<EOF
缺少 TLS 证书：${TLS_CERT_DIR}/tls.crt 或 ${TLS_CERT_DIR}/tls.key
- 内网/自签：先在 .env 设置 PYPI_DOMAIN / NPM_DOMAIN，再执行 scripts/gen-self-signed-cert.sh
- 生产：将受信 CA 签发的证书放到 ${TLS_CERT_DIR}/tls.crt 与 tls.key
EOF
  exit 1
fi

if ! grep -Eq "^[[:space:]]*publish:[[:space:]]*${VERDACCIO_PUBLISH_USER}[[:space:]]*$" config/verdaccio/config.yaml; then
  echo "VERDACCIO_PUBLISH_USER=${VERDACCIO_PUBLISH_USER} 与 config/verdaccio/config.yaml 的 @xadmin-io/* publish ACL 不一致" >&2
  exit 1
fi

compose() { docker compose "$@"; }

echo "==> 启动服务并等待健康检查"
compose up -d --wait

echo "==> 初始化 devpi（root 登录 / 发布账号 / 索引 root/${DEVPI_INDEX}）"
compose exec -T devpi sh -eu -c '
  devpi use http://127.0.0.1:3141 >/dev/null
  devpi login root --password="$DEVPI_ROOT_PASSWORD" >/dev/null
  if [ -n "${DEVPI_PYPI_MIRROR_URL:-}" ]; then
    devpi index root/pypi mirror_url="$DEVPI_PYPI_MIRROR_URL" >/dev/null
  fi
  if ! devpi user "$DEVPI_PUBLISH_USER" >/dev/null 2>&1; then
    devpi user -c "$DEVPI_PUBLISH_USER" password="$DEVPI_PUBLISH_PASSWORD" email="${DEVPI_PUBLISH_EMAIL:-}" >/dev/null
    echo "devpi user created: $DEVPI_PUBLISH_USER"
  else
    echo "devpi user exists: $DEVPI_PUBLISH_USER"
  fi
  if ! devpi index "root/$DEVPI_INDEX" >/dev/null 2>&1; then
    devpi index -c "$DEVPI_INDEX" type=stage bases=root/pypi volatile=False acl_upload="root,$DEVPI_PUBLISH_USER" >/dev/null
    echo "devpi index created: root/$DEVPI_INDEX"
  else
    echo "devpi index exists: root/$DEVPI_INDEX"
  fi
'

echo "==> 初始化 verdaccio htpasswd 账号：${VERDACCIO_PUBLISH_USER}"
printf '%s\n%s\n' "$VERDACCIO_PUBLISH_USER" "$VERDACCIO_PUBLISH_PASSWORD" |
  compose run --rm --no-deps -T --entrypoint node verdaccio /verdaccio/conf/ensure-user.mjs

echo "==> 初始化完成"
echo "PyPI Simple : https://${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}/root/${DEVPI_INDEX}/+simple/"
echo "PyPI Upload : https://${PYPI_DOMAIN}:${PROXY_HTTPS_PORT}/root/${DEVPI_INDEX}/"
echo "npm Registry: https://${NPM_DOMAIN}:${PROXY_HTTPS_PORT}/"
