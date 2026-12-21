# devpi-server（PyPI 兼容索引）参考镜像：固定版本并从 PyPI 安装，便于内网镜像/离线构建。
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

ARG DEVPI_SERVER_VERSION=6.22.0
ARG DEVPI_CLIENT_VERSION=7.4.0
ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEVPISERVER_SERVERDIR=/data

RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" \
        "devpi-server==${DEVPI_SERVER_VERSION}" \
        "devpi-client==${DEVPI_CLIENT_VERSION}" \
 && useradd --system --uid 10001 --home-dir /home/devpi --create-home --shell /usr/sbin/nologin devpi \
 && mkdir -p /data \
 && chown -R devpi:devpi /data /home/devpi

COPY entrypoint.sh /usr/local/bin/devpi-entrypoint
RUN chmod 0755 /usr/local/bin/devpi-entrypoint

USER 10001:0
EXPOSE 3141
ENTRYPOINT ["/usr/local/bin/devpi-entrypoint"]
