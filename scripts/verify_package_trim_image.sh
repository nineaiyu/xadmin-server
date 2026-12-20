#!/usr/bin/env bash
# 生产镜像摘包态验证：
#   1) 以 --build-arg PACKAGE_DISABLE=<list> 构建生产镜像（--no-build 可复用已有镜像）；
#   2) 验证镜像内被摘包源码 .py 已硬剥离、xadmin.json 清单保留；
#   3) 启动临时 PostgreSQL / Redis / 服务容器，执行 check / migrate / load_init_json
#      种子与超管创建，验证健康检查、登录、菜单、模块管理与被摘包 API 404；
#   4) 重启服务容器一次验证幂等；
#   5) 退出清理全部临时容器 / 网络 / 卷（--keep 可保留排障）。
#
# 只创建带唯一前缀的临时资源，不触碰已有 xadmin-test-*、开发栈或其它容器。
# 用法见 `bash scripts/verify_package_trim_image.sh --help`。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

usage() {
  cat <<'EOF'
用法: bash scripts/verify_package_trim_image.sh [选项]

选项:
  --image <ref>        生产镜像名称/标签（默认: xadmin-server:package-trim-verify）
  --version <ver>      构建时写入镜像的 VERSION（默认读取 server/const.py）
  --disable <list>     摘除的官方包，逗号分隔（默认: open_platform；approval 须与 dataset 同摘）
  --port <port>        宿主机映射的后端端口（默认: 18896）
  --no-build           跳过 docker build，直接验证已有 --image
  --keep               保留临时容器/网络/卷（排障用；结束时打印清理命令）
  --pg-image <ref>     临时 PostgreSQL 镜像（默认: pgvector/pgvector:pg17）
  --redis-image <ref>  临时 Redis 镜像（默认: redis:8.10.4）
  -h, --help           显示本帮助

说明:
  - 需要本机 Docker 可用，并能拉取/已缓存构建、PG、Redis 所需镜像。基础镜像缺失或
    网络不可用时构建会失败并给出明确提示；离线环境可先构建或导入镜像，再以
    `--image <ref> --no-build` 运行。
  - 若 Dockerfile 未支持 PACKAGE_DISABLE 构建参数，镜像内被摘包源码 .py 的硬剥离
    断言会失败并输出 [HINT]（属预期失败，不是脚本错误）。
  - 需要宿主机有 curl（健康探针）。
EOF
}

IMAGE="xadmin-server:package-trim-verify"
VERSION=""
DISABLE="open_platform"
HOST_PORT="18896"
NO_BUILD=0
KEEP=0
PG_IMAGE="pgvector/pgvector:pg17"
REDIS_IMAGE="redis:8.10.4"

need_value() {
  [ "$#" -ge 2 ] || { echo "[ERROR] $1 需要参数" >&2; exit 2; }
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --image) need_value "$@"; IMAGE="$2"; shift 2 ;;
    --version) need_value "$@"; VERSION="$2"; shift 2 ;;
    --disable) need_value "$@"; DISABLE="$2"; shift 2 ;;
    --port) need_value "$@"; HOST_PORT="$2"; shift 2 ;;
    --pg-image) need_value "$@"; PG_IMAGE="$2"; shift 2 ;;
    --redis-image) need_value "$@"; REDIS_IMAGE="$2"; shift 2 ;;
    --no-build) NO_BUILD=1; shift ;;
    --keep) KEEP=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[ERROR] 未知参数：$1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ ! -d "${SERVER_DIR}/packages" ] && [ ! -f "${SERVER_DIR}/Dockerfile" ]; then
  echo "[ERROR] 未在 ${SERVER_DIR} 找到服务端仓库（缺少 Dockerfile）" >&2
  exit 2
fi
if [ -z "$VERSION" ]; then
  VERSION="$(sed -n "s/^VERSION = ['\"]\([^'\"]*\)['\"].*/\1/p" "${SERVER_DIR}/server/const.py" | head -n 1)"
  VERSION="${VERSION:-dev}"
fi
DISABLE="$(printf '%s' "$DISABLE" | tr -d '[:space:]')"
case "$DISABLE" in
  ''|,*|*,|*,,*)
    echo "[ERROR] --disable 必须是非空逗号分隔包 id 列表（如 open_platform 或 open_platform,message）" >&2
    exit 2
    ;;
esac
case "$HOST_PORT" in
  ''|*[!0-9]*)
    echo "[ERROR] --port 必须是数字：${HOST_PORT}" >&2
    exit 2
    ;;
esac

IFS=',' read -r -a DISABLED_PACKAGES <<< "$DISABLE"
if [ "${#DISABLED_PACKAGES[@]}" -eq 0 ]; then
  echo "[ERROR] --disable 解析为空" >&2
  exit 2
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "[ERROR] 未找到 docker 命令；本脚本需要 Docker 验证生产镜像。" >&2
  exit 2
fi
if ! docker info >/dev/null 2>&1; then
  echo "[ERROR] Docker daemon 不可用，请先启动 Docker 后重试。" >&2
  exit 2
fi
if ! command -v curl >/dev/null 2>&1; then
  echo "[ERROR] 未找到 curl 命令（健康探针依赖）。" >&2
  exit 2
fi

RUN_ID="xadmin-trim-verify-$(date +%s)-$$"
NET="${RUN_ID}-net"
PG_C="${RUN_ID}-pg"
REDIS_C="${RUN_ID}-redis"
SERVER_C="${RUN_ID}-server"
DATA_VOL="${RUN_ID}-data"

cleanup() {
  if [ "$KEEP" = "1" ]; then
    echo "[keep] 已保留临时资源：容器 ${SERVER_C} / ${PG_C} / ${REDIS_C}，网络 ${NET}，卷 ${DATA_VOL}"
    echo "[keep] 清理命令：docker rm -f ${SERVER_C} ${PG_C} ${REDIS_C} >/dev/null 2>&1 || true; docker volume rm ${DATA_VOL} >/dev/null 2>&1 || true; docker network rm ${NET} >/dev/null 2>&1 || true"
    return 0
  fi
  docker rm -f "${SERVER_C}" "${PG_C}" "${REDIS_C}" >/dev/null 2>&1 || true
  docker volume rm "${DATA_VOL}" >/dev/null 2>&1 || true
  docker network rm "${NET}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

random_hex() {
  local bytes="${1:-16}"
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex "$bytes"
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c 'import secrets,sys; print(secrets.token_hex(int(sys.argv[1])))' "$bytes"
  else
    echo "[ERROR] 既无 openssl 也无 python3，无法生成临时凭据" >&2
    exit 2
  fi
}

DB_PASSWORD="$(random_hex 16)"
REDIS_PASSWORD="$(random_hex 16)"
SECRET_KEY="$(random_hex 32)"
CAPTCHA_TICKET_SECRET="$(random_hex 32)"
ADMIN_PASSWORD="Trim-$(random_hex 8)!"

ensure_image() {
  local ref="$1"
  if ! docker image inspect "$ref" >/dev/null 2>&1; then
    echo "[setup] 拉取镜像 ${ref} ..."
    if ! docker pull "$ref"; then
      echo "[ERROR] 无法获取镜像 ${ref}；离线环境请先 docker load 或通过参数指定本地镜像" >&2
      exit 1
    fi
  fi
}

if [ "$NO_BUILD" = "0" ]; then
  if ! grep -q "PACKAGE_DISABLE" "${SERVER_DIR}/Dockerfile"; then
    echo "[warn] Dockerfile 未见 PACKAGE_DISABLE 构建参数；随后硬剥离断言预计失败（WP3 待落地）"
  fi
  echo "[build] 构建生产镜像 ${IMAGE}（VERSION=${VERSION}，PACKAGE_DISABLE=${DISABLE}）"
  if ! docker build -f "${SERVER_DIR}/Dockerfile" \
    --build-arg "VERSION=${VERSION}" \
    --build-arg "PACKAGE_DISABLE=${DISABLE}" \
    -t "${IMAGE}" "${SERVER_DIR}"; then
    echo "[ERROR] 生产镜像构建失败。" >&2
    echo "[HINT] 请确认：1) Docker 可用；2) 基础镜像可拉取或已本地缓存；" >&2
    echo "[HINT] 3) 网络与 PyPI/APT 镜像源可用。离线环境可先完成构建/导入镜像，" >&2
    echo "[HINT] 再用 --image <ref> --no-build 运行验证；仅检查脚本语法可用 bash -n。" >&2
    exit 1
  fi
else
  echo "[build] 跳过构建，使用已有镜像 ${IMAGE}"
  if ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
    echo "[ERROR] 镜像不存在：${IMAGE}（--no-build 需要已有镜像）" >&2
    echo "[HINT] 去掉 --no-build 先构建，或通过 --image 指定已存在的镜像。" >&2
    exit 1
  fi
fi

echo "[verify] 检查镜像内被摘包源码硬剥离与 xadmin.json 清单保留（${DISABLE}）"
if ! docker run --rm -i --entrypoint python "${IMAGE}" - "${DISABLED_PACKAGES[@]}" <<'PY'
import json, pathlib, sys
wanted = [part.strip() for arg in sys.argv[1:] for part in arg.split(",") if part.strip()]
root = pathlib.Path("/data/xadmin-server")
manifests = {}
for path in root.rglob("xadmin.json"):
    if any(part in {"node_modules", ".venv", "examples"} for part in path.parts):
        continue
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        continue
    package_id = payload.get("id")
    if package_id in wanted and package_id not in manifests:
        manifests[package_id] = path
failed = False
for package_id in wanted:
    manifest = manifests.get(package_id)
    if manifest is None:
        print(f"[FAIL] {package_id}: 未找到保留的 xadmin.json 清单")
        failed = True
        continue
    py_files = sorted(manifest.parent.rglob("*.py"))
    if py_files:
        print(f"[FAIL] {package_id}: 源码 .py 仍存在 {len(py_files)} 个（示例：{py_files[0].relative_to(root)}）")
        failed = True
    else:
        print(f"[OK]   {package_id}: 源码 .py 已剥离，清单保留于 {manifest.relative_to(root)}")
if failed:
    print("[HINT] 当前 Dockerfile 可能尚未支持 PACKAGE_DISABLE 构建参数，或构建参数未被消费；请确认 Dockerfile 消费 ARG PACKAGE_DISABLE 后重试。", file=sys.stderr)
sys.exit(1 if failed else 0)
PY
then
  echo "[ERROR] 镜像硬剥离校验失败（见上方 [FAIL] / [HINT]）" >&2
  exit 1
fi

ensure_image "$PG_IMAGE"
ensure_image "$REDIS_IMAGE"
echo "[setup] 创建临时网络/卷并启动 PostgreSQL 与 Redis"
docker network create "${NET}" >/dev/null
docker volume create "${DATA_VOL}" >/dev/null

docker run -d --name "${PG_C}" --network "${NET}" --network-alias postgres \
  -e POSTGRES_USER=server \
  -e POSTGRES_PASSWORD="${DB_PASSWORD}" \
  -e POSTGRES_DB=xadmin \
  "${PG_IMAGE}" >/dev/null
docker run -d --name "${REDIS_C}" --network "${NET}" --network-alias redis \
  "${REDIS_IMAGE}" redis-server --requirepass "${REDIS_PASSWORD}" --appendonly no >/dev/null

wait_pg() {
  local i
  for i in $(seq 1 60); do
    if docker exec "${PG_C}" pg_isready -U server -d xadmin >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}
wait_redis() {
  local i
  for i in $(seq 1 60); do
    if docker exec -e "REDISCLI_AUTH=${REDIS_PASSWORD}" "${REDIS_C}" redis-cli ping 2>/dev/null | grep -q PONG; then
      return 0
    fi
    sleep 1
  done
  return 1
}
if ! wait_pg; then
  echo "[ERROR] 临时 PostgreSQL 未就绪" >&2
  docker logs "${PG_C}" >&2 || true
  exit 1
fi
if ! wait_redis; then
  echo "[ERROR] 临时 Redis 未就绪" >&2
  docker logs "${REDIS_C}" >&2 || true
  exit 1
fi

# 预置占位 IP 库（>1000 字节）避免服务启动时联网下载 ~70MB 文件；本验证不校验 IP 归属
docker run --rm -u 0 -v "${DATA_VOL}:/data/xadmin-server/data" --entrypoint /bin/bash "${IMAGE}" -c '
  mkdir -p /data/xadmin-server/data/system
  head -c 4096 /dev/zero > /data/xadmin-server/data/system/GeoLite2-City.mmdb
  head -c 4096 /dev/zero > /data/xadmin-server/data/system/ipipfree.ipdb
  chown -R 1001:1001 /data/xadmin-server/data
'

COMMON_ENV=(
  -e "SECRET_KEY=${SECRET_KEY}"
  -e "CAPTCHA_TICKET_SECRET=${CAPTCHA_TICKET_SECRET}"
  -e 'ALLOWED_HOSTS=["*"]'
  -e "DB_ENGINE=postgresql"
  -e "DB_HOST=${PG_C}"
  -e "DB_PORT=5432"
  -e "DB_USER=server"
  -e "DB_PASSWORD=${DB_PASSWORD}"
  -e "DB_DATABASE=xadmin"
  -e "REDIS_HOST=${REDIS_C}"
  -e "REDIS_PORT=6379"
  -e "REDIS_PASSWORD=${REDIS_PASSWORD}"
  -e "PACKAGE_DISABLE=${DISABLE}"
  -e "SECURITY_LOGIN_CAPTCHA_ENABLED=false"
  -e "SECURITY_LOGIN_ENCRYPTED_ENABLED=false"
  -e "GUNICORN_MAX_WORKER=1"
  -e "LOG_LEVEL=WARNING"
)

echo "[init] check → migrate → 创建超管 → load_init_json"
if ! docker run --rm --network "${NET}" "${COMMON_ENV[@]}" "${IMAGE}" check; then
  echo "[ERROR] manage.py check 失败" >&2
  exit 1
fi
if ! docker run --rm --network "${NET}" "${COMMON_ENV[@]}" "${IMAGE}" migrate; then
  echo "[ERROR] manage.py migrate 失败" >&2
  exit 1
fi
if ! docker run --rm -i --network "${NET}" "${COMMON_ENV[@]}" \
  -e "TRIM_VERIFY_ADMIN_PASSWORD=${ADMIN_PASSWORD}" \
  --entrypoint python "${IMAGE}" - <<'PY'
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "server.settings")
django.setup()

from identity.models import UserInfo  # noqa: E402

if not UserInfo.objects.filter(username="xadmin").exists():
    UserInfo.objects.create_superuser(
        username="xadmin",
        email="xadmin@example.com",
        password=os.environ["TRIM_VERIFY_ADMIN_PASSWORD"],
        nickname="xadmin",
    )
print("admin user ready")
PY
then
  echo "[ERROR] 创建超管失败" >&2
  exit 1
fi
if ! docker run --rm --network "${NET}" "${COMMON_ENV[@]}" "${IMAGE}" load_init_json; then
  echo "[ERROR] load_init_json 种子装载失败" >&2
  exit 1
fi
if ! docker run --rm --network "${NET}" "${COMMON_ENV[@]}" "${IMAGE}" load_init_json --check; then
  echo "[ERROR] load_init_json --check 校验失败" >&2
  exit 1
fi

echo "[start] 启动服务容器（宿主机 127.0.0.1:${HOST_PORT} → 8896）"
docker run -d --name "${SERVER_C}" --network "${NET}" \
  -p "127.0.0.1:${HOST_PORT}:8896" \
  -v "${DATA_VOL}:/data/xadmin-server/data" \
  "${COMMON_ENV[@]}" \
  "${IMAGE}" start web >/dev/null

wait_health() {
  local i
  for i in $(seq 1 90); do
    if curl -fsS "http://127.0.0.1:${HOST_PORT}/api/common/api/health" >/dev/null 2>&1; then
      return 0
    fi
    if [ "$(docker inspect -f '{{.State.Running}}' "${SERVER_C}" 2>/dev/null || echo false)" != "true" ]; then
      echo "[ERROR] 服务容器已退出" >&2
      docker logs "${SERVER_C}" >&2 || true
      return 1
    fi
    sleep 2
  done
  return 1
}

run_api_checks() {
  docker exec -i \
    -e "TRIM_VERIFY_ADMIN_PASSWORD=${ADMIN_PASSWORD}" \
    -e "TRIM_VERIFY_DISABLE=${DISABLE}" \
    "${SERVER_C}" python - <<'PY'
import json, os, sys, urllib.error, urllib.request
BASE = "http://127.0.0.1:8896"
ADMIN_PASSWORD = os.environ["TRIM_VERIFY_ADMIN_PASSWORD"]
DISABLED = [item.strip() for item in os.environ.get("TRIM_VERIFY_DISABLE", "").split(",") if item.strip()]
HEADERS = {"User-Agent": "xadmin-trim-verify/1.0", "Accept": "application/json"}

class VerifyError(RuntimeError):
    pass

def request(method, path, *, data=None, headers=None):
    all_headers = {**HEADERS, **(headers or {})}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        all_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=body, headers=all_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"raw": raw[:300]}
        return exc.code, payload

def check(condition, message):
    if not condition:
        raise VerifyError(message)
    print(f"[OK] {message}")

def main():
    status, body = request("GET", "/api/common/api/health")
    check(status == 200, f"health HTTP {status}")
    check(bool(body.get("db_status")), "health.db_status=true")
    check(bool(body.get("redis_status")), "health.redis_status=true")
    check(bool(body.get("status")), "health.status=true")
    status, temp = request("GET", "/api/identity/auth/token")
    check(status == 200, f"临时令牌 HTTP {status}")
    temp_token = temp.get("token") or (temp.get("data") or {}).get("token")
    check(bool(temp_token), "临时令牌已签发")
    status, login_body = request(
        "POST",
        "/api/identity/login/basic",
        data={"username": "xadmin", "password": ADMIN_PASSWORD, "token": temp_token},
    )
    check(status == 200, f"登录 HTTP {status}")
    data = login_body.get("data") or {}
    access = data.get("access") or login_body.get("access")
    check(bool(access), "登录返回 access token")
    auth = {"Authorization": f"Bearer {access}", **HEADERS}
    status, routes_body = request("GET", "/api/system/routes", headers=auth)
    check(status == 200, f"routes HTTP {status}")
    flat = []
    def walk(nodes):
        for node in nodes:
            flat.append(node)
            walk(node.get("children") or [])
    walk(routes_body.get("data") or [])
    paths = {str(node.get("path") or "") for node in flat}
    titles = {str((node.get("meta") or {}).get("title") or "") for node in flat}
    titles |= {str(node.get("title") or "") for node in flat}
    check(any(path == "/system/user/index" or path.endswith("/system/user/index") for path in paths), "内核菜单 /system/user/index 存在")
    for path in ("/integration/api-app/index", "/integration/subscription/index", "/integration/delivery/index"):
        check(not any(p == path or p.endswith(path) for p in paths), f"菜单不含 {path}")
    removed_titles = {"menus.apiApp", "menus.webhookSubscription", "menus.webhookDelivery"}
    check(not (titles & removed_titles), "菜单标题不含开放平台词条")
    status, modules_body = request("GET", "/api/system/modules", headers=auth)
    check(status == 200, f"modules HTTP {status}")
    modules = (modules_body.get("data") or {}).get("modules") or []
    by_id = {str(item.get("id")): item for item in modules}
    if "open_platform" in DISABLED:
        for module_id in ("open_platform", "webhook"):
            row = by_id.get(module_id)
            check(row is not None, f"模块清单包含 {module_id}")
            check(bool(row.get("package_disabled")), f"模块 {module_id} 标记 package_disabled")
            check(not row.get("enabled"), f"模块 {module_id} 恒停用")
        core_row = by_id.get("core_auth") or {}
        check(not core_row.get("package_disabled") and bool(core_row.get("enabled")), "内核模块 core_auth 保持启用")
        for path, module_id in (
            ("/api/identity/api-applications", "open_platform"),
            ("/api/identity/open/token", "open_platform"),
            ("/api/task/webhooks/subscriptions", "webhook"),
        ):
            status, payload = request("GET", path, headers=auth)
            check(status == 404, f"{path} 返回 404（HTTP {status}）")
            check(payload.get("module") == module_id, f"{path} 命中模块网关 {module_id}")
    else:
        print(f"[skip] DISABLE={','.join(DISABLED)} 不含 open_platform，跳过开放平台专项断言")
    status, _ = request("GET", "/api/identity/user?page=1&size=1", headers=auth)
    check(status == 200, f"/api/identity/user HTTP {status}")
    print("ALL CHECKS PASSED")

if __name__ == "__main__":
    try:
        main()
    except VerifyError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        sys.exit(1)
PY
}

if ! wait_health; then
  echo "[ERROR] 服务容器未在预期时间内通过健康检查" >&2
  docker logs --tail 120 "${SERVER_C}" >&2 || true
  exit 1
fi
echo "[verify] 首次启动 API 校验"
if ! run_api_checks; then
  echo "[ERROR] 首次启动 API 校验失败" >&2
  docker logs --tail 200 "${SERVER_C}" >&2 || true
  exit 1
fi

echo "[verify] 重启服务容器验证幂等"
docker restart -t 40 "${SERVER_C}" >/dev/null
if ! wait_health; then
  echo "[ERROR] 重启后健康检查未通过" >&2
  docker logs --tail 120 "${SERVER_C}" >&2 || true
  exit 1
fi
if ! run_api_checks; then
  echo "[ERROR] 重启后 API 校验失败" >&2
  docker logs --tail 200 "${SERVER_C}" >&2 || true
  exit 1
fi

echo "[done] 生产镜像摘包态验证通过（image=${IMAGE}, disable=${DISABLE}）"
