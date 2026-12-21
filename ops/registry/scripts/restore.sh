#!/usr/bin/env bash
# 从 backup.sh 产物恢复数据卷（devpi-data / verdaccio-data）与配置（config/、.env）。
# 用法：scripts/restore.sh <backup.tar.gz> --yes
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [ $# -lt 1 ]; then
  echo "用法: $0 <backup.tar.gz> --yes" >&2
  exit 2
fi

ARCHIVE="$1"
if [ ! -f "$ARCHIVE" ]; then
  echo "备份文件不存在: $ARCHIVE" >&2
  exit 1
fi
ARCHIVE="$(cd "$(dirname "$ARCHIVE")" && pwd)/$(basename "$ARCHIVE")"

if [ "${2:-}" != "--yes" ] && [ "${FORCE_RESTORE:-0}" != "1" ]; then
  echo "恢复会覆盖 devpi/verdaccio 数据卷、config/ 与 .env；确认请追加 --yes" >&2
  exit 1
fi

compose() { docker compose "$@"; }

start_services() {
  compose up -d --wait >/dev/null 2>&1 || true
}
trap start_services EXIT

echo "==> 停止服务"
compose stop proxy devpi verdaccio

echo "==> 校验并恢复数据卷与配置"
compose --profile tools run --rm --no-deps -T \
  --volume "${ARCHIVE}:/restore.tar.gz:ro" \
  tools sh -euc '
    rm -rf /restore && mkdir -p /restore
    tar -xzf /restore.tar.gz -C /restore
    for dir in devpi-data verdaccio-data config; do
      [ -d "/restore/${dir}" ] || { echo "备份缺少目录: ${dir}" >&2; exit 1; }
    done

    rm -rf /volumes/devpi-data/* /volumes/devpi-data/.[!.]* /volumes/devpi-data/..?* 2>/dev/null || true
    cp -a /restore/devpi-data/. /volumes/devpi-data/

    rm -rf /volumes/verdaccio-data/* /volumes/verdaccio-data/.[!.]* /volumes/verdaccio-data/..?* 2>/dev/null || true
    cp -a /restore/verdaccio-data/. /volumes/verdaccio-data/

    rm -rf /workspace/config/* /workspace/config/.[!.]* /workspace/config/..?* 2>/dev/null || true
    cp -a /restore/config/. /workspace/config/

    if [ -f /restore/.env ]; then
      cp -a /restore/.env /workspace/.env
    fi
  '

echo "==> 重启服务并等待健康检查"
compose up -d --wait
echo "恢复完成。"
