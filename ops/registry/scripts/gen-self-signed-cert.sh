#!/usr/bin/env bash
# 生成内网/测试用自签 CA + 服务端证书（输出 ca.crt / tls.crt / tls.key）。
# 生产环境请改用受信 CA 签发的证书（直接替换 tls.crt / tls.key，无需 ca.crt）。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

PYPI_DOMAIN="${PYPI_DOMAIN:-pypi.registry.localhost}"
NPM_DOMAIN="${NPM_DOMAIN:-npm.registry.localhost}"
TLS_CERT_DIR="${TLS_CERT_DIR:-./config/certs}"
TLS_EXTRA_SANS="${TLS_EXTRA_SANS:-}"

mkdir -p "$TLS_CERT_DIR"

SAN="DNS:${PYPI_DOMAIN},DNS:${NPM_DOMAIN},DNS:localhost,IP:127.0.0.1"
if [ -n "$TLS_EXTRA_SANS" ]; then
  SAN="${SAN},${TLS_EXTRA_SANS}"
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

openssl genrsa -out "$TMP_DIR/ca.key" 2048 >/dev/null 2>&1
openssl req -x509 -new -nodes -key "$TMP_DIR/ca.key" -sha256 -days 3650 \
  -subj "/CN=xadmin-registry-internal-ca" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -out "$TLS_CERT_DIR/ca.crt" 2>/dev/null

openssl genrsa -out "$TMP_DIR/server.key" 2048 >/dev/null 2>&1
openssl req -new -key "$TMP_DIR/server.key" -subj "/CN=${PYPI_DOMAIN}" -out "$TMP_DIR/server.csr" 2>/dev/null

cat > "$TMP_DIR/ext.cnf" <<EOF
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=${SAN}
EOF

openssl x509 -req -in "$TMP_DIR/server.csr" -CA "$TLS_CERT_DIR/ca.crt" -CAkey "$TMP_DIR/ca.key" \
  -CAserial "$TMP_DIR/ca.srl" -CAcreateserial -out "$TLS_CERT_DIR/tls.crt" \
  -days 825 -sha256 -extfile "$TMP_DIR/ext.cnf" >/dev/null 2>&1

cp "$TMP_DIR/server.key" "$TLS_CERT_DIR/tls.key"
chmod 600 "$TLS_CERT_DIR/tls.key"
chmod 644 "$TLS_CERT_DIR/tls.crt" "$TLS_CERT_DIR/ca.crt"

echo "已生成自签证书：$TLS_CERT_DIR/{ca.crt,tls.crt,tls.key}"
echo "SAN: $SAN"
