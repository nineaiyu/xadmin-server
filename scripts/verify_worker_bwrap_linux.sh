#!/usr/bin/env bash
# 插件 worker 内置 bwrap 隔离的真实 Linux 验证编排（OrbStack 特权容器；手工/CI 复跑，不接入默认 CI）
set -euo pipefail

export HOME="${XADMIN_VERIFY_HOME:-/Users/isummer}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
IMAGE="${XADMIN_VERIFY_IMAGE:-xadmin-server:latest}"
CONTAINER="xadmin-verify-bwrap-$$"
MOUNT_DIR="/workspace"
WORK_DIR="/srv/xadmin-verify-bwrap"

# OrbStack 三关前置检查：context / endpoint / 禁止 DOCKER_HOST
context="$(docker context show)"
if [ "${context}" != "orbstack" ]; then
  echo "[FAIL] docker context 必须是 orbstack，当前为 ${context}" >&2
  exit 2
fi
if [ -n "${DOCKER_HOST:-}" ]; then
  echo "[FAIL] 禁止设置 DOCKER_HOST（当前 ${DOCKER_HOST}）" >&2
  exit 2
fi
endpoint="$(docker context ls --format '{{.Name}}	{{.DockerEndpoint}}' | awk -F '	' '$1=="orbstack"{print $2}')"
if [ "${endpoint}" != "unix:///Users/isummer/.orbstack/run/docker.sock" ]; then
  echo "[FAIL] orbstack endpoint 不符合预期：${endpoint}" >&2
  exit 2
fi

cleanup() {
  docker rm -f "${CONTAINER}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker rm -f "${CONTAINER}" >/dev/null 2>&1 || true
echo "[setup] 启动特权验证容器 ${CONTAINER}（镜像 ${IMAGE}，工作区只读挂载 ${SERVER_DIR} -> ${MOUNT_DIR}）"
docker run -d --name "${CONTAINER}" --privileged --entrypoint sleep \
  -v "${SERVER_DIR}:${MOUNT_DIR}:ro" "${IMAGE}" infinity >/dev/null

if ! docker exec -u 0 "${CONTAINER}" sh -c 'command -v bwrap >/dev/null 2>&1'; then
  echo "[setup] 容器内安装 bubblewrap ..."
  docker exec -u 0 "${CONTAINER}" sh -c 'apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq bubblewrap'
fi
docker exec -u 0 "${CONTAINER}" bwrap --version

docker exec -u 0 "${CONTAINER}" sh -c 'mkdir -p /host-secret /srv/xadmin-verify-bwrap && printf "HOST_SECRET=verify-bwrap\n" > /host-secret/config.yml && chmod 644 /host-secret/config.yml'

PYTHON_BIN="/data/py3/bin/python"
if ! docker exec -u 0 "${CONTAINER}" test -x "${PYTHON_BIN}"; then
  PYTHON_BIN="python3"
fi
echo "[run] 执行真实 bwrap 验证脚本（${PYTHON_BIN}）"
docker exec -u 0 \
  -e PYTHONPATH="${MOUNT_DIR}/packages/xadmin-common" \
  -e VERIFY_WORK_ROOT="${WORK_DIR}" \
  -e VERIFY_HOST_SECRET_PATH="/host-secret/config.yml" \
  -e VERIFY_WORKSPACE_SECRET_PATH="${MOUNT_DIR}/config.yml" \
  "${CONTAINER}" "${PYTHON_BIN}" "${MOUNT_DIR}/scripts/verify_worker_bwrap_linux.py"
