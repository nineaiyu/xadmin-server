#!/usr/bin/env bash
# 备份持久卷（devpi-data / verdaccio-data）与配置（config/，含 TLS 证书；若存在 .env 一并打包）。
# 为保证 sqlite 与文件一致性，备份期间短暂停止 registry 服务，结束后恢复。
# 产物包含凭据/私钥（chmod 600），请加密保存。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

OUT_DIR="${1:-$ROOT_DIR/backups}"
mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
NAME="registry-backup-${STAMP}.tar.gz"
ARCHIVE="${OUT_DIR}/${NAME}"

compose() { docker compose "$@"; }

restore_services() {
  compose start devpi verdaccio proxy >/dev/null 2>&1 || true
}
trap restore_services EXIT

echo "==> 停止服务以保证数据一致（devpi / verdaccio / proxy）"
compose stop proxy devpi verdaccio

echo "==> 打包数据卷与配置"
compose --profile tools run --rm --no-deps -T \
  -e BACKUP_NAME="$NAME" \
  --volume "${OUT_DIR}:/export" \
  tools sh -euc '
    rm -rf /stage && mkdir -p /stage
    cp -a /volumes/devpi-data /stage/devpi-data
    cp -a /volumes/verdaccio-data /stage/verdaccio-data
    cp -a /workspace/config /stage/config
    if [ -f /workspace/.env ]; then cp -a /workspace/.env /stage/.env; fi
    tar -czf "/export/${BACKUP_NAME}" -C /stage .
  '

chmod 600 "$ARCHIVE"
echo "备份完成：${ARCHIVE}"
echo "注意：归档包含 .env / htpasswd / TLS 私钥等敏感内容，请加密后异地保存。"
