#!/bin/bash
# xadmin 开发环境一键启动（幂等，可重复执行）：
#   1) 启动后端 compose 全栈（nginx / postgresql / redis / server / celery×3 / db-backup）
#   2) 等待健康检查通过 → 容器内执行 init_data（幂等；升级后同样适用）
#   3) --plugin：容器内可编辑安装二开插件 → xadmin package install 注册/迁移/种子 → 重启 celery
#   4) 启动前端 dev server（存在 ../xadmin-client 时；Ctrl+C 仅退出前端）
#
# 插件容器内可见性：仓库内插件由 ./:/data/xadmin-server 直接可见；仓外插件自动生成
# 临时 compose override，把插件目录读写挂到 /data/xadmin-plugins/<序号>-<id>，
# 并在 docker compose up 时追加 -f <override>（脚本退出/完成时清理临时文件）。
#
# 依赖：docker（含 compose v2）、curl；启动前端需 Node >= 22.22.1 与 pnpm >= 11
# 用法：bash ops/dev_up.sh [--with-demo] [--backend-only] [--hot] \
#                         [--plugin <path>]... [--plugin-dry-run]
set -euo pipefail

cd "$(dirname "$0")/.."
REPO_ROOT="$(pwd -P)"

WITH_DEMO=0
BACKEND_ONLY=0
HOT=0
PLUGIN_DRY_RUN=0
# --plugin 入参（宿主路径，按命令行出现顺序）
PLUGINS=()
# 解析结果（与 PLUGINS 同序）：宿主绝对路径 / 容器内路径 / 清单文件 / app id / 是否仓外(0|1)
PLUGIN_DIRS=()
PLUGIN_PATHS=()
PLUGIN_MANIFESTS=()
PLUGIN_IDS=()
PLUGIN_OUTSIDE=()

# 容器侧约定：docker-compose.yml 的 ./:/data/xadmin-server 挂载与 Dockerfile-dev 的 venv
CONTAINER_REPO="/data/xadmin-server"
CONTAINER_PLUGIN_ROOT="/data/xadmin-plugins"
CONTAINER_PYTHON="/data/py3/bin/python"
PLUGIN_CONTAINERS=(xadmin-server xadmin-celery-worker xadmin-celery-heavy xadmin-celery-beat)
PLUGIN_SERVICES=(server celery-worker celery-heavy celery-beat)
CELERY_CONTAINERS=(xadmin-celery-worker xadmin-celery-heavy xadmin-celery-beat)
# 仓外插件使用的临时 compose override（为空表示无仓外插件，启动命令不带 -f）
PLUGIN_OVERRIDE_FILE=""

usage() {
  cat <<'EOF'
用法: bash ops/dev_up.sh [选项]

选项:
  --with-demo       初始化后追加演示数据（组织 / 审批 / 表单 / 聊天 / 知识库等，耗时约 1-2 分钟）
  --backend-only    仅启动后端，不启动前端 dev server
  --hot             开发热加载（DEBUG=true，web 容器改后端代码自动重载；celery/beat 与配置变更仍需 restart）
  --plugin <path>   安装并启用二开插件（含 xadmin.json 的插件根；可重复多次；支持仓外路径）
                    仓外插件自动生成临时 compose override（读写 bind mount，退出时清理）并追加 -f
                    流程：server/celery×3 容器内可编辑安装 → xadmin package install 注册/迁移/种子 → 重启 celery
  --plugin-dry-run  只打印 --plugin 将执行的命令（不启动容器、不装包、不改配置；用于 CI / 文档验证）
  -h, --help        显示本帮助
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --with-demo) WITH_DEMO=1 ;;
    --backend-only) BACKEND_ONLY=1 ;;
    --hot) HOT=1 ;;
    --plugin-dry-run) PLUGIN_DRY_RUN=1 ;;
    --plugin=*)
      if [ -z "${1#*=}" ]; then
        echo "[dev-up] --plugin 需要一个插件路径"
        usage
        exit 1
      fi
      PLUGINS+=("${1#*=}")
      ;;
    --plugin)
      shift
      if [ "$#" -eq 0 ] || [ -z "$1" ]; then
        echo "[dev-up] --plugin 需要一个插件路径"
        usage
        exit 1
      fi
      PLUGINS+=("$1")
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "[dev-up] 未知参数: $1"
      usage
      exit 1
      ;;
  esac
  shift
done

# ------------------------------------------------------------------ 插件工具

die() {
  echo "[dev-up] $*" >&2
  exit 1
}

# 宿主绝对路径 → 容器内路径（仓库根映射为 /data/xadmin-server）
container_path() {
  printf '%s/%s' "$CONTAINER_REPO" "${1#"$REPO_ROOT"/}"
}

# 定位插件清单：清单与插件 apps.py 同级，故兼容 <插件根>/xadmin.json 与 <插件根>/<包>/xadmin.json
find_manifest() {
  local dir="$1" candidate
  for candidate in "$dir/xadmin.json" "$dir"/*/xadmin.json; do
    if [ -f "$candidate" ]; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  return 1
}

# app id：清单的 id 优先，缺失时按目录名归一（my-plugin / my_plugin → my_plugin）
plugin_app_id() {
  local manifest="$1" fallback="$2" id=""
  if [ -n "$manifest" ]; then
    id="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("id") or "")' "$manifest" 2>/dev/null || true)"
  fi
  if [ -z "$id" ]; then
    id="$(printf '%s' "$fallback" | tr '[:upper:]' '[:lower:]' | tr '-' '_' | sed -E 's/[^a-z0-9_]+/_/g; s/^_+//; s/_+$//')"
  fi
  printf '%s' "$id"
}

# 校验并归一 --plugin 入参：存在 → 有清单 → 推导 app id → 映射容器内路径
resolve_plugins() {
  local raw abs manifest id index outside cpath
  for index in "${!PLUGINS[@]}"; do
    raw="${PLUGINS[$index]}"
    if [ -d "$raw" ]; then
      abs="$(cd "$raw" && pwd -P)"
    elif [ -f "$raw" ] && [ "$(basename "$raw")" = "xadmin.json" ]; then
      abs="$(cd "$(dirname "$raw")" && pwd -P)"
    else
      die "插件路径不存在或不是插件根：${raw}（骨架可用 python manage.py xadmin package create <name> 生成）"
    fi
    if [ "$abs" = "$REPO_ROOT" ]; then
      die "插件路径不能是仓库根：$raw"
    fi
    manifest="$(find_manifest "$abs" || true)"
    if [ -z "$manifest" ]; then
      if [ "$PLUGIN_DRY_RUN" = "1" ]; then
        echo "[dev-up] 警告：$abs 下未找到 xadmin.json（清单须与插件 apps.py 同级）；dry-run 继续，按目录名推导 app id" >&2
      else
        die "插件目录缺少 xadmin.json：$abs
  清单须与插件 apps.py 同级（字段见 docs/guide/plugin-development.md）；
  python manage.py xadmin package create <name> 生成的骨架自带清单，安装也依赖它。"
      fi
    fi
    id="$(plugin_app_id "$manifest" "$(basename "$abs")")"
    if [ -z "$id" ]; then
      die "无法推导插件 app id：${raw}（请在 xadmin.json 声明 id）"
    fi
    case "$abs" in
      "$REPO_ROOT"/*)
        outside="0"
        cpath="$(container_path "$abs")"
        ;;
      *)
        outside="1"
        cpath="${CONTAINER_PLUGIN_ROOT}/$((index + 1))-${id}"
        ;;
    esac
    PLUGIN_DIRS+=("$abs")
    PLUGIN_PATHS+=("$cpath")
    PLUGIN_MANIFESTS+=("${manifest:-}")
    PLUGIN_IDS+=("$id")
    PLUGIN_OUTSIDE+=("$outside")
  done
}

# 容器内可编辑安装命令（uv 优先，缺 uv 回落 pip；可用环境变量 XADMIN_PLUGIN_INSTALL_CMD 覆盖，{path} 为容器内路径）
plugin_editable_install_cmd() {
  local cpath="$1"
  if [ -n "${XADMIN_PLUGIN_INSTALL_CMD:-}" ]; then
    printf '%s' "${XADMIN_PLUGIN_INSTALL_CMD//\{path\}/$cpath}"
    return 0
  fi
  printf "if command -v uv >/dev/null 2>&1; then uv pip install --python %s -e '%s'; else %s -m pip install -e '%s'; fi" \
    "$CONTAINER_PYTHON" "$cpath" "$CONTAINER_PYTHON" "$cpath"
}

# 是否存在仓外插件（需要临时 compose override）
has_external_plugins() {
  local index
  for index in "${!PLUGIN_OUTSIDE[@]}"; do
    if [ "${PLUGIN_OUTSIDE[$index]}" = "1" ]; then
      return 0
    fi
  done
  return 1
}

# 临时 override 文件所在目录（TMPDIR 末尾斜杠归一，空值回落 /tmp）
plugin_tmp_dir() {
  local dir="${TMPDIR:-/tmp}"
  dir="${dir%/}"
  printf '%s' "${dir:-/tmp}"
}

# YAML 双引号字符串转义（路径可能含空格 / 引号 / 反斜杠）
yaml_quote() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  printf '"%s"' "$s"
}

# 生成 compose override 内容：4 个应用服务各追加仓外插件目录的读写 bind mount
plugin_override_content() {
  local index service source_yaml target_yaml
  echo "services:"
  for service in "${PLUGIN_SERVICES[@]}"; do
    echo "  ${service}:"
    echo "    volumes:"
    for index in "${!PLUGIN_PATHS[@]}"; do
      [ "${PLUGIN_OUTSIDE[$index]}" = "1" ] || continue
      source_yaml="$(yaml_quote "${PLUGIN_DIRS[$index]}")"
      target_yaml="$(yaml_quote "${PLUGIN_PATHS[$index]}")"
      echo "      - type: bind"
      echo "        source: ${source_yaml}"
      echo "        target: ${target_yaml}"
      echo "        read_only: false"
    done
  done
}

cleanup_plugin_override() {
  if [ -n "${PLUGIN_OVERRIDE_FILE:-}" ]; then
    rm -f "$PLUGIN_OVERRIDE_FILE" 2>/dev/null || true
    PLUGIN_OVERRIDE_FILE=""
  fi
}

# 落盘临时 override（mktemp 放系统临时目录，不污染仓库），失败即中止
create_plugin_override() {
  local tmp_dir
  tmp_dir="$(plugin_tmp_dir)"
  if ! PLUGIN_OVERRIDE_FILE="$(mktemp "${tmp_dir}/xadmin-dev-up-plugins.XXXXXX")"; then
    PLUGIN_OVERRIDE_FILE=""
    die "无法创建临时 compose override 文件（目录: ${tmp_dir}）"
  fi
  trap cleanup_plugin_override EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  plugin_override_content > "$PLUGIN_OVERRIDE_FILE"
}

# 仓外插件挂载条目（宿主 → 容器，读写，生效服务）
print_plugin_mount_entries() {
  local index
  for index in "${!PLUGIN_PATHS[@]}"; do
    [ "${PLUGIN_OUTSIDE[$index]}" = "1" ] || continue
    echo "  ${PLUGIN_DIRS[$index]} → ${PLUGIN_PATHS[$index]}（读写，服务: ${PLUGIN_SERVICES[*]}）"
  done
}

# --plugin-dry-run：把将执行的命令原样打印出来（不落盘、不装包、不碰容器）
print_plugin_plan() {
  local index cont line
  echo "[dev-up] dry-run 将跳过：docker compose up -d / 健康检查 / ops/init_data.py / doctor"
  if has_external_plugins; then
    echo "[dev-up] 仓外插件挂载计划（临时 compose override，读写 bind mount）:"
    print_plugin_mount_entries
    echo "[dev-up] 等价启动命令:"
    echo "  docker compose -f docker-compose.yml -f $(plugin_tmp_dir)/xadmin-dev-up-plugins.XXXXXX up -d"
    echo "[dev-up] override 内容（运行时用 mktemp 生成，退出/完成时自动清理）:"
    plugin_override_content | sed 's/^/  /'
  fi
  for index in "${!PLUGIN_PATHS[@]}"; do
    line="$(plugin_editable_install_cmd "${PLUGIN_PATHS[$index]}")"
    echo "[dev-up] 插件 $((index + 1))/${#PLUGIN_PATHS[@]}：${PLUGIN_IDS[$index]}"
    echo "  宿主路径: ${PLUGIN_DIRS[$index]}"
    echo "  容器路径: ${PLUGIN_PATHS[$index]}"
    if [ "${PLUGIN_OUTSIDE[$index]}" = "1" ]; then
      echo "  挂载: 仓外插件 → 临时 compose override 读写 bind mount"
    fi
    echo "  清单: ${PLUGIN_MANIFESTS[$index]:-未找到（仅 dry-run 允许）}"
    echo "  1) 可编辑安装（server / celery-worker / celery-heavy / celery-beat 各一次）:"
    for cont in "${PLUGIN_CONTAINERS[@]}"; do
      echo "     docker exec ${cont} bash -c \"${line}\""
    done
    echo "  2) 注册 XADMIN_APPS / 迁移 / 种子 / 自检:"
    echo "     docker exec xadmin-server python manage.py xadmin package install ${PLUGIN_PATHS[$index]} --no-install"
    echo "  3) 重启 celery 三件套:"
    echo "     docker restart ${CELERY_CONTAINERS[*]}"
  done
}

# 收尾提示：插件页入口、热加载边界、卸载方式
print_plugin_hints() {
  local index server_note
  if [ "$HOT" = "1" ]; then
    server_note="server 未重启：--hot 下由 gunicorn reload 接管（XADMIN_APPS 变更未生效时 docker restart xadmin-server）"
  else
    server_note="server 未重启：当前未开 --hot，插件路由/配置需 docker restart xadmin-server（或下次用 --hot 启动）"
  fi
  echo "[dev-up] 插件已安装：${PLUGIN_IDS[*]}"
  echo "[dev-up] 插件页：前端 http://127.0.0.1:8848 的插件菜单（种子 component 形如 extensions/<前端扩展目录>/index，"
  echo "[dev-up]         授权后可见）；后端 API 前缀见插件 config.py，模块开关核对: docker exec xadmin-server python manage.py xadmin module list"
  echo "[dev-up] 热加载边界：--hot 只让 web（gunicorn）随 .py 变更重载；插件路由 / 模块声明 / XADMIN_APPS 与 celery 任务变更须重启进程"
  echo "[dev-up] 已重启 ${CELERY_CONTAINERS[*]}；${server_note}"
  for index in "${!PLUGIN_IDS[@]}"; do
    echo "[dev-up] 卸载 ${PLUGIN_IDS[$index]}：从 config.yml 的 XADMIN_APPS 移除该项 → docker restart xadmin-server；"
    echo "[dev-up]         表数据默认保留，确需清理: docker exec xadmin-server python manage.py migrate ${PLUGIN_IDS[$index]} zero（不可逆，先备份）"
  done
}

# 真实安装流程：四个容器各装一次 → xadmin package install --no-install → 重启 celery 三件套
install_plugins() {
  local index cont line cpath
  for index in "${!PLUGIN_PATHS[@]}"; do
    cpath="${PLUGIN_PATHS[$index]}"
    echo "[dev-up] 插件 $((index + 1))/${#PLUGIN_PATHS[@]}：${PLUGIN_IDS[$index]}（${cpath}）"
    line="$(plugin_editable_install_cmd "$cpath")"
    for cont in "${PLUGIN_CONTAINERS[@]}"; do
      echo "[dev-up]   ${cont}: 可编辑安装"
      docker exec "$cont" bash -c "$line"
    done
    echo "[dev-up]   注册 XADMIN_APPS / 迁移 / 种子 / 自检..."
    if ! docker exec xadmin-server python manage.py xadmin package install "$cpath" --no-install; then
      echo "[dev-up] 警告：xadmin package install 未全部成功（见上方输出）；修复后重跑本脚本或手工执行同一条命令" >&2
    fi
  done
  echo "[dev-up] 重启 celery 三件套使插件任务与模块声明生效..."
  docker restart "${CELERY_CONTAINERS[@]}"
  print_plugin_hints
}

# ---- dry-run 放在 docker 检查之前：无 Docker 环境也能验证命令序列 ----
if [ "$PLUGIN_DRY_RUN" = "1" ]; then
  echo "[dev-up] --plugin-dry-run：只打印将执行的命令，不启动容器、不装包、不改配置"
  if [ "${#PLUGINS[@]}" -eq 0 ]; then
    echo "[dev-up] 未提供 --plugin，无插件命令可打印。示例："
    echo "  bash ops/dev_up.sh --plugin-dry-run --plugin examples/plugins/xadmin-demo-plugin --backend-only"
    exit 0
  fi
  resolve_plugins
  print_plugin_plan
  exit 0
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "[dev-up] 未找到 docker，请先安装 Docker Desktop（macOS）或 docker-ce（Linux）"
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "[dev-up] 未找到 docker compose（v2），请升级 Docker 后重试"
  exit 1
fi

# 插件入参的非 dry-run 校验（尽早失败，不留半起的栈）；有仓外插件时生成临时 compose override
if [ "${#PLUGINS[@]}" -gt 0 ]; then
  resolve_plugins
  if has_external_plugins; then
    create_plugin_override
  fi
fi

# 凭据解析：config.yml 为唯一定义处；同步 .env 派生缓存（绕过脚本直接操作
# docker compose 的命令也依赖它），进程内 export 以 config.yml 为准
# shellcheck disable=SC1091  # 动态路径 source：shellcheck 无法静态跟随，文件已存在
. "$(dirname "$0")/compose_env.sh"

if [ "$HOT" = "1" ]; then
  # 取值链 config.yml > 环境变量：config.yml 显式 DEBUG=true 时热加载本就生效
  # （gunicorn 按 settings.DEBUG 追加 --reload），只需一条准确提示；
  # 显式 false 时 env 注入无法覆盖，热加载不可用，须提示先改配置
  if grep -qE '^DEBUG:[[:space:]]*true[[:space:]]*$' config.yml 2>/dev/null; then
    echo "[dev-up] config.yml 已启用 DEBUG=true，热加载已生效（无需环境变量注入）"
  elif grep -qE '^DEBUG:' config.yml 2>/dev/null; then
    echo "[dev-up] 警告：config.yml 显式设置了 DEBUG=false，环境变量不生效——热加载不可用；请改为 true 或注释该行后重跑 --hot"
  fi
  export DEBUG=true
  echo "[dev-up] 热加载模式（DEBUG=true）：web 容器改后端代码自动重载；"
  echo "[dev-up] celery / beat 与 config.yml、XADMIN_APPS 等配置变更仍需: docker compose restart server celery-worker celery-heavy celery-beat"
fi

echo "[dev-up] 1/3 启动后端容器（首次运行会自动构建镜像，可能需要数分钟）..."
sync_compose_credentials
if [ -n "$PLUGIN_OVERRIDE_FILE" ]; then
  echo "[dev-up] 仓外插件挂载（临时 compose override: ${PLUGIN_OVERRIDE_FILE}）:"
  print_plugin_mount_entries
  echo "[dev-up] docker compose -f docker-compose.yml -f ${PLUGIN_OVERRIDE_FILE} up -d"
  docker compose -f docker-compose.yml -f "$PLUGIN_OVERRIDE_FILE" up -d
else
  docker compose up -d
fi

HEALTH_URL="http://127.0.0.1:8896/api/common/api/health"
echo "[dev-up] 2/3 等待服务就绪（${HEALTH_URL}）..."
ready=0
for _ in $(seq 1 60); do
  if curl -fs "$HEALTH_URL" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 5
done
if [ "$ready" != "1" ]; then
  echo "[dev-up] 服务未在 5 分钟内就绪，请排查：docker compose logs server"
  exit 1
fi

INIT_ARGS=""
if [ "$WITH_DEMO" = "1" ]; then
  INIT_ARGS="--with-demo"
fi
echo "[dev-up] 初始化 / 补全数据（幂等；随机初始密码仅打印一次，请留意下方输出）..."
# shellcheck disable=SC2086  # INIT_ARGS 为固定白名单参数，需按词拆分传参
docker exec xadmin-server python ops/init_data.py ${INIT_ARGS}

echo "[dev-up] 环境自检（doctor；失败不阻塞启动，按输出中的修复命令处理）..."
docker exec xadmin-server python manage.py doctor || true

if [ "${#PLUGINS[@]}" -gt 0 ]; then
  install_plugins
fi

echo "[dev-up] 后端就绪: http://127.0.0.1:8896  (API 文档: /api-docs/swagger/)"

if [ "$BACKEND_ONLY" = "1" ]; then
  echo "[dev-up] --backend-only：跳过前端启动；停止后端: bash ops/dev_down.sh"
  exit 0
fi

FRONT_DIR="../xadmin-client"
if [ ! -f "${FRONT_DIR}/package.json" ]; then
  echo "[dev-up] 未找到 ${FRONT_DIR}，跳过前端。请在 xadmin-client 目录执行: pnpm install && pnpm dev"
  exit 0
fi
if ! command -v pnpm >/dev/null 2>&1; then
  echo "[dev-up] 未找到 pnpm（要求 Node >= 22.22.1 / pnpm >= 11），请手动启动前端: cd ${FRONT_DIR} && pnpm dev"
  exit 0
fi

cd "${FRONT_DIR}"
if [ ! -d node_modules ]; then
  echo "[dev-up] 安装前端依赖（pnpm install）..."
  pnpm install
fi

echo "[dev-up] 3/3 启动前端 dev server: http://127.0.0.1:8848"
echo "[dev-up] Ctrl+C 仅退出前端；后端容器保持运行（停止: bash xadmin-server/ops/dev_down.sh）"
# exec 会替换当前 shell，EXIT trap 不再执行；先清理临时 override（容器挂载在 up 时已生效）
cleanup_plugin_override
trap - EXIT INT TERM
exec pnpm dev
