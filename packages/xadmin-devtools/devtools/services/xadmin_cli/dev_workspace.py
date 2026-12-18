#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev init`` / ``dev up`` 共用的最小开发工作区模板与写入."""

from __future__ import annotations

from pathlib import Path

__all__ = [
    "DEFAULT_WORKSPACE_DIRNAME",
    "_WORKSPACE_CONFIG_TEMPLATE",
    "_WORKSPACE_README_TEMPLATE",
    "_workspace_files",
    "_write_workspace",
    "workspace_next_steps",
]

DEFAULT_WORKSPACE_DIRNAME = "xadmin-dev"

_WORKSPACE_CONFIG_TEMPLATE = """# xadmin 开发工作区最小配置（由 xadmin dev init 生成；可合并到宿主 config.yml）
# 模块裁剪预设：core / standard / full
MODULE_PRESET: {preset}
# 宿主内置应用清单；安装二开插件后由 xadmin package install 追加
XADMIN_APPS: []
# 本地插件运行时目录与状态后端（开发期用文件状态；亦可用同名环境变量覆盖）
XADMIN_PLUGIN_RUNTIME_DIR: {runtime_dir}
XADMIN_PLUGIN_RUNTIME_STATE_BACKEND: file
"""

_WORKSPACE_README_TEMPLATE = """# xadmin 开发工作区

由 `xadmin dev init` 生成的最小开发工作区（预设：`{preset}`）。

## 目录结构

- `config.yml`：最小宿主配置片段（`MODULE_PRESET` / `XADMIN_APPS` / 运行时插件目录与状态后端）
- `plugins/`：插件源码目录（每个插件一个子目录，含 `xadmin.json`）
- `plugins_runtime/`：本地运行时插件目录（安装 / 启停后的插件落在这里）

## 下一步

1. 新建或放入插件源码：`python manage.py xadmin package create my-plugin --path {root}/plugins/my-plugin`
2. 本地调试插件：`python manage.py xadmin dev {root}/plugins/my-plugin --once`
3. 启动最小宿主：在宿主 `xadmin-server` 目录执行 `bash ops/dev_up.sh --hot`（或 `docker compose up -d`），
   并把本目录 `config.yml` 的配置项合并到宿主 `config.yml`（或设置同名环境变量）
4. 需要写库 / 菜单时：在宿主目录执行 `python manage.py xadmin package install {root}/plugins/my-plugin`

> 本文件由 `xadmin dev init` 生成；重复生成请加 `--force`。
"""


def _workspace_files(root: Path, preset: str) -> dict[str, str]:
    """工作区相对路径 → 文件内容（``.gitkeep`` 内容为空）。"""

    return {
        "config.yml": _WORKSPACE_CONFIG_TEMPLATE.format(preset=preset, runtime_dir=root / "plugins_runtime"),
        "README.md": _WORKSPACE_README_TEMPLATE.format(preset=preset, root=root),
        "plugins/.gitkeep": "",
        "plugins_runtime/.gitkeep": "",
    }


def _write_workspace(root: Path, files: dict[str, str]) -> None:
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def workspace_next_steps(root: Path, preset: str) -> list[str]:
    """``xadmin dev init`` 的下一步提示（含无宿主最小运行时一键启动命令）。"""

    plugin_root = root / "plugins"
    return [
        f"将插件源码放入 {plugin_root}（或 python manage.py xadmin package create my-plugin --path {plugin_root / 'my-plugin'}）",
        f"本地调试：python manage.py xadmin dev {plugin_root / '<插件目录>'} --once",
        f"把 {root / 'config.yml'} 合并到宿主 xadmin-server 的 config.yml（MODULE_PRESET={preset}）",
        f"无宿主一键启动最小运行时：xadmin dev up --dir {root}（找到宿主 manage.py 时走宿主模式）",
        "启动最小宿主：cd xadmin-server && bash ops/dev_up.sh --hot（或 docker compose up -d）",
    ]
