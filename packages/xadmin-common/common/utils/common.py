#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : common
# author : ly_13
# date : 9/14/2024

import logging
import os
import secrets
import socket
from typing import Any

import html2text
import psutil


def get_logger(name: str = "") -> logging.Logger:
    if "/" in name:
        name = os.path.basename(name).replace(".py", "")
    return logging.getLogger(f"xadmin.{name}")


def get_disk_usage(path: str) -> float:
    return float(psutil.disk_usage(path=path).percent)


def get_boot_time() -> float:
    return float(psutil.boot_time())


def get_cpu_percent() -> float:
    return float(psutil.cpu_percent())


def get_cpu_load() -> float:
    cpu_load_1, cpu_load_5, cpu_load_15 = psutil.getloadavg()
    cpu_count = psutil.cpu_count() or 1
    single_cpu_load_1 = cpu_load_1 / cpu_count
    single_cpu_load_1 = f"{single_cpu_load_1:.2f}"
    return float(single_cpu_load_1)


def get_docker_mem_usage_if_limit() -> float | None:
    # cgroup v2 优先（v1 路径在 v2 主机上不存在，旧实现会直接走异常分支）
    try:
        with open("/sys/fs/cgroup/memory.max") as f:
            raw_limit = f.readline().strip()
        if raw_limit and raw_limit != "max":
            limit_bytes = int(raw_limit)
            total = psutil.virtual_memory().total
            if limit_bytes < total:
                with open("/sys/fs/cgroup/memory.current") as f:
                    usage_bytes = int(f.readline())
                inactive_file = 0
                try:
                    with open("/sys/fs/cgroup/memory.stat") as f:
                        for line in f:
                            if line.startswith("inactive_file "):
                                inactive_file = int(line.split()[1])
                                break
                except OSError:
                    inactive_file = 0
                return ((usage_bytes - inactive_file) / limit_bytes) * 100
    except (OSError, ValueError, psutil.Error):
        pass
    try:
        with open("/sys/fs/cgroup/memory/memory.limit_in_bytes") as f:
            limit_in_bytes = int(f.readline())
            total = psutil.virtual_memory().total
            if limit_in_bytes >= total:
                raise ValueError("Not limit")

        with open("/sys/fs/cgroup/memory/memory.usage_in_bytes") as f:
            usage_in_bytes = int(f.readline())

        with open("/sys/fs/cgroup/memory/memory.stat") as f:
            inactive_file_v1: int | str = 0
            for line in f:
                if line.startswith("total_inactive_file"):
                    name, inactive_file_v1 = line.split()
                    break

                if line.startswith("inactive_file"):
                    name, inactive_file_v1 = line.split()
                    continue

            inactive_file_v1 = int(inactive_file_v1)
        return ((usage_in_bytes - inactive_file_v1) / limit_in_bytes) * 100

    except (OSError, ValueError, TypeError, IndexError, ZeroDivisionError, psutil.Error):
        # 容量/用量读取失败（含 psutil 采样异常）：返回 None，调用方按「未知」处理（监控非关键路径）
        return None


def get_memory_usage() -> float:
    usage = get_docker_mem_usage_if_limit()
    if usage is not None:
        return usage
    return float(psutil.virtual_memory().percent)


def get_net_io_bytes() -> tuple[int, int]:
    """网卡累计收发字节 (sent, recv)；采集失败返回 (0, 0) 不中断心跳。

    注意这是累计计数器（进程/系统重启后归零），速率必须由调用方按时间差换算。
    """
    try:
        net = psutil.net_io_counters()
        return int(net.bytes_sent), int(net.bytes_recv)
    except psutil.Error:
        # 网卡计数不可用：返回零值（监控采集降级，不阻断心跳）
        return 0, 0


def test_ip_connectivity(host: str, port: int | str, timeout: float = 0.5) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    result = sock.connect_ex((host, int(port)))
    sock.close()
    if result == 0:
        connectivity = True
    else:
        connectivity = False
    return connectivity


TRUE_BOOL_STRINGS = frozenset({"1", "true", "yes", "on"})
FALSE_BOOL_STRINGS = frozenset({"0", "false", "no", "off", ""})


def parse_bool(value: Any) -> bool:
    """解析布尔入参：bool / 0|1 / 常见字符串；无法识别抛 ValueError。

    不能直接用 ``bool(value)``——``bool("false")`` 为 True，会把停用请求当启用执行。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in TRUE_BOOL_STRINGS:
            return True
        if normalized in FALSE_BOOL_STRINGS:
            return False
    raise ValueError(f"invalid boolean value: {value!r}")


def constant_time_equals(left: Any, right: Any) -> bool:
    """常量时间比较（先按 UTF-8 字节化）：非 ASCII 凭据不得抛 TypeError。

    ``secrets.compare_digest`` 对含非 ASCII 字符的 ``str`` 会抛 TypeError，而
    state / 验证码 / SCIM token / WebAuthn challenge 都可能来自客户端。统一转字节
    比较（孤立代理字符用 ``surrogatepass`` 兜住），长度不同也走完整比较。
    """
    left_bytes = str(left if left is not None else "").encode("utf-8", "surrogatepass")
    right_bytes = str(right if right is not None else "").encode("utf-8", "surrogatepass")
    return secrets.compare_digest(left_bytes, right_bytes)


def convert_html_to_markdown(html_str: str) -> str:
    h = html2text.HTML2Text()
    h.body_width = 0
    h.ignore_links = False

    markdown = str(h.handle(html_str))
    markdown = markdown.replace("\n\n", "\n")
    markdown = markdown.replace("\n ", "\n")
    return markdown
