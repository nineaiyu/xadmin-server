#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin plugin`` 公共路径解析：server/client 目录与宿主版本。"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any


class PluginCommandError(RuntimeError):
    """插件命令参数 / 目标目录不合法。"""

    def __init__(self, message: str, *, code: str = "XADM-PKG-001") -> None:
        super().__init__(message)
        self.code = code


def resolve_server_dir(options: dict[str, Any]) -> Path:
    """定位宿主 server 目录：``--server-dir`` > ``XADMIN_SERVER_DIR`` > 当前工程 / cwd。"""

    raw = str(options.get("server_dir") or os.environ.get("XADMIN_SERVER_DIR") or "").strip()
    if raw:
        path = Path(raw).expanduser().resolve()
    else:
        path = Path.cwd().resolve()
        try:
            from django.conf import settings

            project_dir = getattr(settings, "PROJECT_DIR", "")
            if project_dir:
                path = Path(str(project_dir)).resolve()
        except Exception:  # noqa: BLE001 未配置 Django 时按 cwd
            pass
    if not (path / "manage.py").is_file():
        raise PluginCommandError(
            f"不是 xadmin-server 项目目录（缺少 manage.py）：{path}；请用 --server-dir 指定 server 目录"
        )
    return path


def resolve_client_dir(options: dict[str, Any], server_dir: Path, *, required: bool = False) -> Path | None:
    """定位宿主 client 目录：``--client-dir`` > ``XADMIN_CLIENT_DIR`` > 同级 xadmin-client。"""

    raw = str(options.get("client_dir") or os.environ.get("XADMIN_CLIENT_DIR") or "").strip()
    candidate = Path(raw).expanduser().resolve() if raw else (server_dir.parent / "xadmin-client").resolve()
    if candidate.is_dir():
        if not (candidate / "package.json").is_file():
            raise PluginCommandError(f"客户端目录缺少 package.json：{candidate}")
        return candidate
    if required:
        raise PluginCommandError(
            f"未找到 xadmin-client 目录（{candidate}）；请用 --client-dir 指定（需包含 package.json）"
        )
    return None


def host_version(server_dir: Path) -> str:
    """读取目标 server 的宿主版本（``server/const.py`` 的 VERSION；读不到返回空串跳过区间校验）。"""

    const_file = Path(server_dir) / "server" / "const.py"
    try:
        text = const_file.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(r'(?m)^VERSION\s*=\s*["\']([^"\']+)["\']', text)
    return match.group(1).strip() if match else ""


__all__ = ["PluginCommandError", "host_version", "resolve_client_dir", "resolve_server_dir"]
