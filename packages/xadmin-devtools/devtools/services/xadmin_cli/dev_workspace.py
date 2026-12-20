#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev init`` / ``dev up`` 共用的最小开发工作区模板与写入."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from common.core.package import Problem

__all__ = [
    "DEFAULT_WORKSPACE_DIRNAME",
    "_WORKSPACE_CONFIG_TEMPLATE",
    "_WORKSPACE_README_TEMPLATE",
    "_workspace_files",
    "_write_workspace",
    "run_dev_init",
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
3. 启动开发宿主（两条路，二选一）：
   - `xadmin dev up --dir {root}`：本 CLI 独立准备并启动开发宿主（无宿主 `manage.py` 时走最小运行时容器），
     不依赖宿主仓的 `ops/dev_up.sh`；默认直接改写当前数据库，如需隔离请加 `--isolated-db`；
   - `cd xadmin-server && bash ops/dev_up.sh --hot`：宿主仓的源码开发栈脚本（docker compose + 热加载），
     与 `xadmin dev up` 相互独立；使用它时请把本目录 `config.yml` 的配置项合并到宿主 `config.yml`（或设同名环境变量）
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
        f"用本 CLI 独立启动开发宿主：xadmin dev up --dir {root}（默认改写当前库，隔离库加 --isolated-db；走最小运行时容器）",
        "或用宿主仓脚本启动源码开发栈：cd xadmin-server && bash ops/dev_up.sh --hot（与 dev up 相互独立，二选一）",
    ]


def _workspace_problem(message: str, root: Path) -> Problem:
    return Problem(code="XADM-PKG-429", message=message, path=str(root))


def _emit_workspace(stdout: Any, stderr: Any, payload: dict[str, Any], json_output: bool) -> None:
    problem_lines = _format_problem_lines(payload)
    if json_output:
        stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
    elif payload.get("ok"):
        lines = [
            f"[xadmin dev init] 工作区已生成：{payload['root']}（预设 {payload['preset']}）",
            "  文件：",
        ]
        lines.extend(f"    - {item}" for item in payload.get("files") or [])
        lines.append("下一步：")
        lines.extend(f"  {index}. {step}" for index, step in enumerate(payload.get("next_steps") or [], start=1))
        for line in lines:
            stdout.write(line)
    for line in problem_lines:
        stderr.write(line)


def _format_problem_lines(payload: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for item in payload.get("problems") or []:
        if isinstance(item, dict):
            code = str(item.get("code") or "")
            message = str(item.get("message") or "")
            lines.append(f"[{code}] {message}" if code else message)
    return lines


def run_dev_init(options: dict[str, Any], stdout: Any, stderr: Any) -> int:
    """``xadmin dev init``：生成最小开发工作区并输出文件清单与下一步提示。"""

    from devtools.services.plugin_runtime_store import problem_dict

    json_output = bool(options.get("json_output"))
    preset = str(options.get("preset") or "core")
    raw_dir = str(options.get("dir") or "").strip()
    root = (Path(raw_dir).expanduser() if raw_dir else Path.cwd() / DEFAULT_WORKSPACE_DIRNAME).resolve()
    files = _workspace_files(root, preset)
    problems: list[Problem] = []
    if root.exists() and not root.is_dir():
        problems.append(_workspace_problem(f"目标路径不是目录：{root}", root))
    elif root.is_dir() and any(root.iterdir()) and not options.get("force"):
        problems.append(_workspace_problem(f"目标目录非空：{root}（确认覆盖请加 --force）", root))
    else:
        try:
            _write_workspace(root, files)
        except OSError as exc:
            problems.append(_workspace_problem(f"写入工作区失败：{exc}", root))
    if problems:
        payload: dict[str, Any] = {
            "ok": False,
            "root": str(root),
            "preset": preset,
            "files": [],
            "next_steps": [],
            "problems": [problem_dict(item) for item in problems],
        }
        _emit_workspace(stdout, stderr, payload, json_output)
        return 1
    payload = {
        "ok": True,
        "root": str(root),
        "preset": preset,
        "files": list(files),
        "next_steps": workspace_next_steps(root, preset),
    }
    _emit_workspace(stdout, stderr, payload, json_output)
    return 0
