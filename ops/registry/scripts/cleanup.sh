#!/usr/bin/env bash
# 停止并移除本参考部署创建的容器、网络与命名卷（-v）。
# 不删除 .env、TLS 证书、backups 与本地文件；彻底清理见 README「清理步骤」。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

docker compose --profile tools down -v --remove-orphans
echo "已移除容器、网络与命名卷（devpi-data / verdaccio-data / caddy-data / caddy-config）。"
echo "如需彻底清理，请手动移除 .env、config/certs/ 与 backups/ 中的敏感文件。"
