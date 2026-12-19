#!/usr/bin/env bash
# Read-only startup fact collector for xadmin code review.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: collect_startup_facts.sh [--workspace PATH] [--date YYYY-MM-DD]

Read-only. Prints KEY=VALUE facts for the xadmin code-review startup card.
Defaults: workspace=$XADMIN_WORKSPACE or current directory; date=today.
EOF
}

WORKSPACE="${XADMIN_WORKSPACE:-$PWD}"
DATE="$(date +%F)"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --workspace)
      [ "$#" -ge 2 ] || { echo "missing value for --workspace" >&2; exit 2; }
      WORKSPACE="$2"
      shift 2
      ;;
    --date)
      [ "$#" -ge 2 ] || { echo "missing value for --date" >&2; exit 2; }
      DATE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "$DATE" in
  [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
  *)
    echo "invalid --date (expected YYYY-MM-DD): $DATE" >&2
    exit 2
    ;;
esac

if [ ! -d "$WORKSPACE" ]; then
  echo "workspace does not exist: $WORKSPACE" >&2
  exit 2
fi
WORKSPACE="$(cd "$WORKSPACE" && pwd -P)"
SERVER="$WORKSPACE/xadmin-server"
CLIENT="$WORKSPACE/xadmin-client"

if [ ! -d "$SERVER" ] || [ ! -d "$CLIENT" ]; then
  echo "invalid workspace (need xadmin-server/ and xadmin-client/): $WORKSPACE" >&2
  exit 2
fi

is_git_repo() {
  git -C "$1" rev-parse --is-inside-work-tree >/dev/null 2>&1
}

git_head() {
  if is_git_repo "$1"; then
    git -C "$1" rev-parse --short HEAD 2>/dev/null || echo unknown
  else
    echo unknown
  fi
}

git_dirty_count() {
  if is_git_repo "$1"; then
    local count
    count="$(git -C "$1" status --short 2>/dev/null | wc -l | tr -d ' ')" || count=unknown
    echo "${count:-unknown}"
  else
    echo unknown
  fi
}

count_find() {
  local dir="$1"
  shift
  if [ -d "$dir" ]; then
    local count
    count="$(find "$dir" "$@" 2>/dev/null | wc -l | tr -d ' ')" || count=0
    echo "${count:-0}"
  else
    echo 0
  fi
}

workspace_git=no
if is_git_repo "$WORKSPACE"; then
  workspace_git=yes
fi

server_version="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$SERVER/server/const.py" 2>/dev/null | head -n 1 || true)"
[ -n "$server_version" ] || server_version=unknown

client_version=""
if command -v node >/dev/null 2>&1 && [ -f "$CLIENT/package.json" ]; then
  client_version="$(node -e 'const fs=require("fs");const p=JSON.parse(fs.readFileSync(process.argv[1],"utf8"));process.stdout.write(String(p.version||""))' "$CLIENT/package.json" 2>/dev/null || true)"
fi
if [ -z "$client_version" ] && [ -f "$CLIENT/package.json" ]; then
  client_version="$(sed -n 's/^[[:space:]]*"version": "\([^"]*\)".*/\1/p' "$CLIENT/package.json" | head -n 1 || true)"
fi
[ -n "$client_version" ] || client_version=unknown

views_vue_count="$(count_find "$CLIENT/src/views" -type f -name '*.vue')"
views_top_dirs="$(count_find "$CLIENT/src/views" -mindepth 1 -maxdepth 1 -type d)"
component_entry_count="$(count_find "$CLIENT/src/components" -mindepth 1 -maxdepth 1 ! -name '__tests__' ! -name 'README.md' ! -name 'overlay')"
hooks_file_count="$(count_find "$CLIENT/src/hooks" -type f)"

server_apps="$(
  {
    find "$SERVER" -mindepth 2 -maxdepth 2 -name 'apps.py' \
      -not -path '*/packages/*' -not -path '*/tests/*' -not -path '*/examples/*' -print 2>/dev/null || true
  } | while IFS= read -r path; do
        rel="${path#"$SERVER"/}"
        printf '%s\n' "${rel%/apps.py}"
      done \
    | sort \
    | tr '\n' ' '
)"
server_apps="${server_apps% }"
server_app_count="$(printf '%s' "$server_apps" | awk '{print NF}')"

active_docs="$(
  if [ -d "$SERVER/docs/plans" ]; then
    find "$SERVER/docs/plans" -maxdepth 1 -type f -name 'code-review-*' -print 2>/dev/null || true
  fi
)"
active_docs="$(printf '%s\n' "$active_docs" | sed '/^$/d' | sort)"
active_review_doc_count="$(printf '%s\n' "$active_docs" | sed '/^$/d' | wc -l | tr -d ' ')"

active_review_doc_files=""
while IFS= read -r path; do
  [ -n "$path" ] || continue
  name="$(basename "$path")"
  active_review_doc_files="${active_review_doc_files}${active_review_doc_files:+,}${name}"
done < <(printf '%s\n' "$active_docs")

target_a="$SERVER/docs/plans/code-review-fullstack-$DATE.md"
target_b="$SERVER/docs/plans/code-review-frontend-$DATE.md"

target_status() {
  if [ -f "$1" ]; then
    echo exists
  else
    echo missing
  fi
}

printf 'WORKSPACE=%s\n' "$WORKSPACE"
printf 'DATE=%s\n' "$DATE"
printf 'WORKSPACE_GIT=%s\n' "$workspace_git"
printf 'SERVER_HEAD=%s\n' "$(git_head "$SERVER")"
printf 'SERVER_DIRTY_COUNT=%s\n' "$(git_dirty_count "$SERVER")"
printf 'CLIENT_HEAD=%s\n' "$(git_head "$CLIENT")"
printf 'CLIENT_DIRTY_COUNT=%s\n' "$(git_dirty_count "$CLIENT")"
printf 'SERVER_VERSION=%s\n' "$server_version"
printf 'CLIENT_VERSION=%s\n' "$client_version"
printf 'VIEWS_VUE_COUNT=%s\n' "$views_vue_count"
printf 'VIEWS_TOP_DIRS=%s\n' "$views_top_dirs"
printf 'COMPONENT_ENTRY_COUNT=%s\n' "$component_entry_count"
printf 'HOOKS_FILE_COUNT=%s\n' "$hooks_file_count"
printf 'SERVER_APP_COUNT=%s\n' "$server_app_count"
printf 'SERVER_APPS=%s\n' "$server_apps"
printf 'ACTIVE_REVIEW_DOCS=%s\n' "$active_review_doc_count"
printf 'ACTIVE_REVIEW_DOC_FILES=%s\n' "$active_review_doc_files"
printf 'TARGET_A=%s\n' "$(target_status "$target_a")"
printf 'TARGET_A_PATH=%s\n' "$target_a"
printf 'TARGET_B=%s\n' "$(target_status "$target_b")"
printf 'TARGET_B_PATH=%s\n' "$target_b"
