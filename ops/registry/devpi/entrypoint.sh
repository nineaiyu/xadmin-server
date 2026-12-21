#!/bin/sh
set -eu

SERVERDIR="${DEVPISERVER_SERVERDIR:-/data}"

# 首次启动由环境变量注入 root 口令完成初始化；之后不再读取该口令。
if [ ! -f "${SERVERDIR}/.serverversion" ]; then
    if [ -z "${DEVPI_ROOT_PASSWORD:-}" ]; then
        echo "DEVPI_ROOT_PASSWORD is required to initialize a new devpi serverdir" >&2
        exit 1
    fi
    devpi-init --serverdir "${SERVERDIR}" --root-passwd "${DEVPI_ROOT_PASSWORD}"
fi

set -- devpi-server \
    --serverdir "${SERVERDIR}" \
    --host 0.0.0.0 \
    --port 3141 \
    --restrict-modify=root \
    --absolute-urls

if [ -n "${DEVPI_REQUEST_TIMEOUT:-}" ]; then
    set -- "$@" --request-timeout "${DEVPI_REQUEST_TIMEOUT}"
fi

exec "$@"
