#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""从主仓导出最小核心源码树（server + client），供第三方二次开发与按需安装源码插件.

用法::

    python scripts/export_minimal_source.py --out /tmp/xadmin-minimal [--force] [--json]

导出内容：
- server：核心 host（server/、manage.py、loadjson/、locale/、ops/、scripts/ 等）、7 个核心
  root app、核心包（common / devtools / cli / io / auth-extras）、精简 pyproject.toml、最小配置；
  被移除的可选官方包（10 个）仅保留剥离前端声明的 ``xadmin.json`` 存根，并写入显式 ``PACKAGE_DISABLE``；
- client：宿主壳、核心页面 / 组件 / API / 构建与门禁脚本、剔除可选包模块归属文件与 src/extensions
  插件源码，并按最小服务端清单重新生成 ``src/modules/manifest.json``。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
CLIENT_ROOT = (REPO_ROOT.parent / "xadmin-client").resolve()

CORE_ROOT_APPS = ("identity", "system", "file", "audit", "task", "settings", "notifications")
CORE_PACKAGES = ("xadmin-common", "xadmin-devtools", "xadmin-cli", "xadmin-io", "xadmin-auth-extras")
OPTIONAL_MANIFESTS = (
    "packages/xadmin-ai/ai/xadmin.json",
    "packages/xadmin-approval/approval/xadmin.json",
    "packages/xadmin-chat/message/xadmin.json",
    "packages/xadmin-dataset/dataset/xadmin.json",
    "packages/xadmin-integrations/integrations/xadmin.json",
    "packages/xadmin-open-platform/open_platform/xadmin.json",
    "packages/xadmin-market/plugin_market/xadmin.json",
    "packages/xadmin-ldap/ldap/xadmin.json",
    "packages/xadmin-ops/ops_monitor/xadmin.json",
    "packages/xadmin-datamask/datamask/xadmin.json",
)
DEMO_MANIFESTS = (
    "packages/xadmin-demo/demo/xadmin.json",
    "packages/xadmin-demo-seed/demo_seed/xadmin.json",
)
OPTIONAL_DISTS = (
    "xadmin-ai",
    "xadmin-approval",
    "xadmin-chat",
    "xadmin-dataset",
    "xadmin-integrations",
    "xadmin-open-platform",
    "xadmin-market",
    "xadmin-ldap",
    "xadmin-ops",
    "xadmin-datamask",
    "xadmin-demo",
    "xadmin-demo-seed",
)
OPTIONAL_PACKAGE_IDS = (
    "ai",
    "approval",
    "dataset",
    "integrations",
    "message",
    "open_platform",
    "plugin_market",
    "ldap",
    "ops_monitor",
    "datamask",
)
SERVER_TOP_FILES = (
    "manage.py",
    "entrypoint.sh",
    "config_example.yml",
    "Dockerfile",
    "Dockerfile-base",
    "Dockerfile-dev",
)
SERVER_DIRS = ("server", "loadjson", "locale", "ops", "scripts", "examples/plugin-templates")
CLIENT_TOP_FILES = (
    "package.json",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "vite.config.ts",
    "tsconfig.json",
    "tsconfig.app.json",
    "tsconfig.node.json",
    "index.html",
    "postcss.config.js",
    "eslint.config.js",
    "stylelint.config.js",
    "prettier.config.js",
    ".prettierrc.js",
    ".browserslistrc",
    ".env.development",
    ".env.production",
    ".env.staging",
    "nginx.conf",
    "Dockerfile",
    "Dockerfile-base",
    "build.sh",
)
CLIENT_DIRS = ("src", "build", "scripts", "contract", "locales", "public", "types", "packages", "mock")
SKIP_PARTS = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".DS_Store", ".git", "node_modules"}
)
MINIMAL_CONFIG_BLOCK = """\

# ==================== 最小核心默认配置（xadmin minimal source） ====================
# 功能通过源码插件按需安装：xadmin plugin install <目录|压缩包|git-url>
# 最小核心默认开发配置：正式环境部署前请按需改为 DEBUG: false 并配置 ALLOWED_HOSTS / DB / Redis
DEBUG: true
ALLOWED_HOSTS:
  - "*"
MODULE_PRESET: core
MODULE_ENABLE:
  - plugin_runtime
PACKAGE_DISABLE:
  - ai
  - approval
  - dataset
  - integrations
  - message
  - open_platform
  - plugin_market
  - ldap
  - ops_monitor
  - datamask
XADMIN_APPS: []
"""
CONFIG_STRIP_KEYS = (
    "MODULE_PRESET",
    "MODULE_ENABLE",
    "MODULE_DISABLE",
    "PACKAGE_DISABLE",
    "PACKAGE_PROFILE",
    "XADMIN_APPS",
)


def _ignore(_directory: str, names: list[str]) -> set[str]:
    return {name for name in names if name in SKIP_PARTS or name.endswith(".pyc")}


def _copy_tree(source: Path, destination: Path, *, skip: Callable[[str], bool] | None = None) -> None:
    source_root = Path(source)
    if not source_root.is_dir():
        return
    for path in sorted(source_root.rglob("*")):
        relative = path.relative_to(source_root)
        if any(part in SKIP_PARTS for part in relative.parts) or path.is_symlink():
            continue
        if skip is not None and skip(relative.as_posix()):
            continue
        target = Path(destination) / relative
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def _copy_path(source: Path, destination: Path) -> None:
    if not source.exists():
        return
    if source.is_dir():
        shutil.copytree(source, destination, ignore=_ignore, symlinks=False, dirs_exist_ok=True)
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _read_manifest(relative: str) -> dict[str, Any]:
    return json.loads((REPO_ROOT / relative).read_text(encoding="utf-8"))


def _removed_modules() -> set[str]:
    modules: set[str] = set()
    for relative in (*OPTIONAL_MANIFESTS, *DEMO_MANIFESTS):
        data = _read_manifest(relative)
        for module in data.get("modules") or []:
            if isinstance(module, dict) and module.get("id"):
                modules.add(str(module["id"]))
    return modules


def _stub_manifest(relative: str) -> dict[str, Any]:
    payload = _read_manifest(relative)
    backend = payload.get("backend")
    if isinstance(backend, dict):
        # 存根目录仅保留 xadmin.json，不随包导出 settings.schema.json 等附属文件
        backend.pop("settingsSchema", None)
    frontend = payload.get("frontend")
    if isinstance(frontend, dict):
        frontend.pop("package", None)
        for key in ("i18n", "contributions", "extensions"):
            frontend[key] = ""
        frontend["mode"] = "bundled"
    for module in payload.get("modules") or []:
        if isinstance(module, dict):
            module.pop("frontend", None)
    return payload


def _strip_config_keys(text: str, keys: tuple[str, ...]) -> str:
    updated = text
    for key in keys:
        pattern = re.compile(rf"(?ms)^{re.escape(key)}:.*?(?=^\S|\Z)")
        updated = pattern.sub("", updated)
    return updated


def _minimal_config_text() -> str:
    original = (REPO_ROOT / "config_example.yml").read_text(encoding="utf-8")
    stripped = _strip_config_keys(original, CONFIG_STRIP_KEYS).rstrip("\n")
    return stripped + "\n" + MINIMAL_CONFIG_BLOCK


def _minimal_pyproject_text() -> str:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    section = ""
    members = "[" + ", ".join(f'"packages/{name}"' for name in CORE_PACKAGES) + "]"
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped
        if section == "[tool.uv.workspace]" and stripped.startswith("members"):
            out.append(f"members = {members}\n")
            continue
        if section == "[project]" and stripped.startswith("dependencies"):
            # dependencies 数组内部后续行也按单个条目清理
            out.append(line)
            continue
        if section == "[project]" and any(
            stripped == f'"{dist}",' or stripped.startswith(f'"{dist}=') for dist in OPTIONAL_DISTS
        ):
            continue
        if section == "[tool.uv.sources]" and any(stripped.startswith(f"{dist} =") for dist in OPTIONAL_DISTS):
            continue
        cleaned = line
        for dist in OPTIONAL_DISTS:
            for path_fragment in (
                f"packages/{dist}/",
                f"packages/{dist}",
            ):
                cleaned = cleaned.replace(f'"{path_fragment}", ', "")
                cleaned = cleaned.replace(f'"{path_fragment}",', "")
        out.append(cleaned)
    return "".join(out)


def _write_server(output: Path) -> None:
    server = output / "xadmin-server"
    server.mkdir(parents=True, exist_ok=True)
    for name in SERVER_TOP_FILES:
        _copy_path(REPO_ROOT / name, server / name)
    for name in SERVER_DIRS:
        _copy_path(REPO_ROOT / name, server / name)
    for app in CORE_ROOT_APPS:
        _copy_path(REPO_ROOT / app, server / app)
    for package in CORE_PACKAGES:
        _copy_path(REPO_ROOT / "packages" / package, server / "packages" / package)
    for relative in OPTIONAL_MANIFESTS:
        target = server / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(_stub_manifest(relative), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (server / "pyproject.toml").write_text(_minimal_pyproject_text(), encoding="utf-8")
    config_text = _minimal_config_text()
    (server / "config_example.yml").write_text(config_text, encoding="utf-8")
    (server / "config.yml").write_text(config_text, encoding="utf-8")
    (server / "plugins").mkdir(exist_ok=True)
    (server / "plugins" / ".gitkeep").write_text("", encoding="utf-8")


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    escaped = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
    return re.compile(f"^{escaped}$")


def _removed_client_patterns(removed_modules: set[str]) -> tuple[list[re.Pattern[str]], set[str]]:
    manifest_path = CLIENT_ROOT / "src" / "modules" / "manifest.json"
    if not manifest_path.is_file():
        return [], removed_modules
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    ownership = data.get("ownership") or {}
    patterns: list[re.Pattern[str]] = []
    for module in removed_modules:
        for kind, prefix in (("views", "src/views"), ("api", "src/api")):
            for glob in (ownership.get(kind) or {}).get(module, []) or []:
                patterns.append(_glob_to_regex(f"{prefix}/{glob}"))
                # 目录本身也要匹配：`foo/**` 不会命中 `foo` 目录，否则生成空目录触发清单校验失败
                root_prefix = glob.split("*", 1)[0].rstrip("/")
                if root_prefix:
                    patterns.append(_glob_to_regex(f"{prefix}/{root_prefix}"))
        patterns.append(_glob_to_regex(f"src/modules/{module}"))
        patterns.append(_glob_to_regex(f"src/modules/{module}/**"))
    return patterns, removed_modules


def _write_client(output: Path, removed_modules: set[str]) -> None:
    client = output / "xadmin-client"
    client.mkdir(parents=True, exist_ok=True)
    patterns, _removed = _removed_client_patterns(removed_modules)

    def skip(relative: str) -> bool:
        if relative == "src/extensions" or relative.startswith("src/extensions/"):
            return True
        # 只按清单归属 glob / src/modules/<id> 剔除可选文件；不能按路径段匹配模块名，
        # 否则会误删宿主共享契约（如 src/api/ai/ai.ts、src/api/approval/approval.ts、
        # src/api/chat/sharedTypes.ts —— 核心欢迎页/审批徽章/WS 协议仍在消费）。
        return any(pattern.match(relative) for pattern in patterns)

    for name in CLIENT_TOP_FILES:
        source = CLIENT_ROOT / name
        if source.is_file():
            _copy_path(source, client / name)
    for name in CLIENT_DIRS:

        def dir_skip(relative: str, base: str = name) -> bool:
            return skip(f"{base}/{relative}")

        _copy_tree(CLIENT_ROOT / name, client / name, skip=dir_skip)
    # vite.config.ts 引用 e2e/insecure-host.ts 常量；只带这个共享常量，不带 E2E 测试套件
    insecure_host = CLIENT_ROOT / "e2e" / "insecure-host.ts"
    if insecure_host.is_file():
        target = client / "e2e" / "insecure-host.ts"
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy_path(insecure_host, target)
    extensions = client / "src" / "extensions"
    extensions.mkdir(parents=True, exist_ok=True)
    (extensions / ".gitkeep").write_text("", encoding="utf-8")
    node = shutil.which("node")
    if not node:
        raise RuntimeError("未找到 node，无法重新生成最小客户端模块清单（src/modules/manifest.json）")
    sync_script = (CLIENT_ROOT / "scripts" / "module-manifest-sync.mjs").as_uri()
    check_script = (CLIENT_ROOT / "scripts" / "check-module-manifest.mjs").as_uri()
    client_js = json.dumps(str(client))
    server_js = json.dumps(str(output / "xadmin-server"))
    script = (
        f"import {{ writeModuleManifestFromOfficial }} from {json.dumps(sync_script)};\n"
        f"import {{ checkModuleManifest }} from {json.dumps(check_script)};\n"
        f"const written = await writeModuleManifestFromOfficial({{ rootDir: {client_js}, serverDir: {server_js} }});\n"
        "if (!written.ok) { console.error(JSON.stringify(written)); process.exit(1); }\n"
        f"const result = checkModuleManifest({{ rootDir: {client_js}, serverDir: {server_js} }});\n"
        "if (!result.ok) { console.error(JSON.stringify(result.errors)); process.exit(1); }\n"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=str(CLIENT_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-1500:]
        raise RuntimeError(f"生成最小客户端模块清单失败：{detail}")


def _write_readme(output: Path) -> None:
    text = """# xadmin 最小核心源码（minimal source）

本目录由 `xadmin-server/scripts/export_minimal_source.py` 生成：只包含内核 + 运行底座，
AI / 聊天 / 数据分析 / 审批流 / 开放平台 / 插件市场 / LDAP / 运维监控 / 数据脱敏等官方功能以源码插件包按需安装。

## 安装源码插件

在 `xadmin-server/` 目录执行：

```bash
python manage.py xadmin plugin install <插件目录|插件压缩包|git-url> \\
  --server-dir . --client-dir ../xadmin-client [--ref <tag/branch>] [--restart]
```

- 后端复制到 `plugins/<id>/`，前端 `frontend/` 复制到 `xadmin-client/src/extensions/<ext>/`；
- 自动更新 `config.yml`、`uv pip install -e`、`migrate`、`load_init_json`、权限检查与 `doctor`；
- 安装完成后按提示重启后端进程；前端开发服务 `cd xadmin-client && pnpm dev` 会直接加载新扩展；
- 卸载：`python manage.py xadmin plugin remove <id> --confirm <id>`；查看台账：`xadmin plugin list`。

## 首次初始化

```bash
cd xadmin-server && uv sync --all-groups
# 按需修改 config.yml（数据库 / Redis 等；默认已是 DEBUG=true 开发配置，
# 正式部署前请改 DEBUG: false 并配置 ALLOWED_HOSTS 与 SECRET_KEY）
uv run python manage.py check
uv run python manage.py migrate
uv run python manage.py load_init_json
docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy
```
"""
    (output / "README-MINIMAL.md").write_text(text, encoding="utf-8")


def export_minimal_source(output_dir: Path, *, force: bool = False) -> dict[str, Any]:
    output = Path(output_dir).expanduser().resolve()
    if output.exists() and any(output.iterdir()) and not force:
        raise SystemExit(f"输出目录已存在且非空：{output}（加 --force 覆盖）")
    if output.exists() and force:
        shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)
    removed_modules = _removed_modules()
    _write_server(output)
    _write_client(output, removed_modules)
    _write_readme(output)
    return {
        "ok": True,
        "output": str(output),
        "server_dir": str(output / "xadmin-server"),
        "client_dir": str(output / "xadmin-client"),
        "core_root_apps": list(CORE_ROOT_APPS),
        "core_packages": list(CORE_PACKAGES),
        "optional_package_ids": list(OPTIONAL_PACKAGE_IDS),
        "removed_modules": sorted(removed_modules),
        "problems": [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出 xadmin 最小核心源码（server + client）")
    parser.add_argument("--out", required=True, help="输出目录（将生成 xadmin-server/ 与 xadmin-client/）")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的非空输出目录")
    parser.add_argument("--json", action="store_true", dest="json_output", help="以 JSON 输出结果")
    args = parser.parse_args(argv)
    try:
        payload = export_minimal_source(Path(args.out), force=bool(args.force))
    except (SystemExit, RuntimeError, OSError, ValueError) as exc:
        if args.json_output:
            print(json.dumps({"ok": False, "error": str(exc), "problems": []}, ensure_ascii=False, indent=2))
            return 1
        print(str(exc), file=sys.stderr)
        return 1
    if args.json_output:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"[export_minimal_source] 已导出最小核心源码：{payload['output']}")
        print(f"  server: {payload['server_dir']}")
        print(f"  client: {payload['client_dir']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
