#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件宿主安装级矩阵公共工具：镜像规格解析、容器 / 独立库操作与结果判定。

供 ``run_plugin_host_matrix.py`` 与单测复用；不依赖 Django，不打印凭据。
"""

from __future__ import annotations

import json
import re
import subprocess
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

DEFAULT_NETWORK = "xadmin-test_default"
DEFAULT_PG_CONTAINER = "xadmin-test-pg"
DEFAULT_REDIS_HOST = "xadmin-test-redis"
DEFAULT_REDIS_PORT = 6379
DEFAULT_PG_HOST = "xadmin-test-pg"
DEFAULT_PG_PORT = 5432
DEFAULT_PG_USER = "server"
CONTAINER_PREFIX = "xadmin-verify-matrix-"
DATABASE_PREFIX = "xadmin_matrix_"
CONFIG_MOUNT = "/data/xadmin-server/config.yml"
WORK_MOUNT = "/work"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
VERSION_RE = re.compile(r'^VERSION\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)
DATABASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class HostSpec:
    """宿主镜像与目标版本。"""

    image: str
    version: str


@dataclass(frozen=True)
class HostPlan:
    """单个宿主的容器 / 独立库 / Redis 逻辑库分配。"""

    image: str
    version: str
    slug: str
    container: str
    database: str
    cache_ids: tuple[int, int, int]


def parse_host_image_spec(raw: str) -> HostSpec:
    """解析 ``repo:tag=version`` 或 ``repo:tag``（版本从 tag 推断）。"""

    text = str(raw or "").strip()
    if not text:
        raise ValueError("宿主镜像不能为空")
    if "=" in text:
        image, version = text.rsplit("=", 1)
        image = image.strip()
        version = version.strip().lstrip("v")
    else:
        image = text
        tail = image.rsplit("/", 1)[-1]
        if ":" not in tail:
            raise ValueError(f"无法从镜像名推断版本，请使用 repo:tag=version：{text}")
        version = tail.rsplit(":", 1)[1].strip().lstrip("v")
    if not image or not version:
        raise ValueError(f"宿主镜像或版本为空：{text}")
    try:
        Version(version)
    except InvalidVersion as exc:
        raise ValueError(f"版本号不是合法的 PEP 440 版本：{version}") from exc
    return HostSpec(image=image, version=version)


def parse_host_image_specs(host_images: Sequence[str], image_specs: Sequence[str]) -> list[HostSpec]:
    """合并 ``--host-images``（逗号分隔）与 ``--image``（可重复），按出现顺序去重。"""

    raw_items: list[str] = []
    for group in host_images:
        raw_items.extend(item.strip() for item in str(group).split(",") if item.strip())
    for item in image_specs:
        raw_items.extend(part.strip() for part in str(item).split(",") if part.strip())
    specs: list[HostSpec] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_items:
        spec = parse_host_image_spec(item)
        key = (spec.image, spec.version)
        if key in seen:
            continue
        seen.add(key)
        specs.append(spec)
    if not specs:
        raise ValueError("至少需要一个宿主镜像（--host-images 或 --image）")
    return specs


def slug_for_version(version: str) -> str:
    """版本号转容器 / 库名后缀（5.1.0 → 510）。"""

    slug = re.sub(r"[^a-z0-9]+", "", version.lower())
    return slug or "host"


def build_host_plans(specs: Sequence[HostSpec]) -> list[HostPlan]:
    """按宿主列表生成容器名、独立库名与 Redis 逻辑库号。"""

    plans: list[HostPlan] = []
    used_slugs: dict[str, int] = {}
    for index, spec in enumerate(specs):
        base_slug = slug_for_version(spec.version)
        count = used_slugs.get(base_slug, 0) + 1
        used_slugs[base_slug] = count
        slug = base_slug if count == 1 else f"{base_slug}-{count}"
        if index >= 4:
            raise ValueError("宿主数量超过 4 个：Redis 逻辑库号将越界（默认 16 库）")
        plans.append(
            HostPlan(
                image=spec.image,
                version=spec.version,
                slug=slug,
                container=f"{CONTAINER_PREFIX}{slug}",
                database=f"{DATABASE_PREFIX}{slug.replace('-', '_')}",
                cache_ids=(5 + index * 3, 6 + index * 3, 7 + index * 3),
            )
        )
    return plans


def render_host_config(
    plan: HostPlan,
    *,
    db_password: str,
    secret_key: str,
    captcha_secret: str,
    pg_host: str,
    pg_port: int,
    pg_user: str,
    redis_host: str,
    redis_port: int,
) -> str:
    """生成宿主容器挂载的临时 config.yml（值用 JSON 引号转义）。"""

    def quote(value: str) -> str:
        return json.dumps(value, ensure_ascii=False)

    cache_default, cache_channel, cache_broker = plan.cache_ids
    lines = [
        f"SECRET_KEY: {quote(secret_key)}",
        f"CAPTCHA_TICKET_SECRET: {quote(captcha_secret)}",
        "DEBUG: false",
        'ALLOWED_HOSTS: ["*"]',
        "DB_ENGINE: postgresql",
        f"DB_HOST: {quote(pg_host)}",
        f"DB_PORT: {pg_port}",
        f"DB_USER: {quote(pg_user)}",
        f"DB_PASSWORD: {quote(db_password)}",
        f"DB_DATABASE: {quote(plan.database)}",
        f"REDIS_HOST: {quote(redis_host)}",
        f"REDIS_PORT: {redis_port}",
        'REDIS_PASSWORD: ""',
        f"DEFAULT_CACHE_ID: {cache_default}",
        f"CHANNEL_LAYERS_CACHE_ID: {cache_channel}",
        f"CELERY_BROKER_CACHE_ID: {cache_broker}",
        'XADMIN_APPS: ["demo"]',
        'LOG_LEVEL: "WARNING"',
    ]
    return "\n".join(lines) + "\n"


ARCHIVE_MANIFEST_ENTRIES = ("manifest.json", "files/xadmin.json", "xadmin.json")


def read_archive_manifest(archive: Path) -> dict[str, Any]:
    """读取 ``.xadminpkg`` 内的清单（根 ``manifest.json`` 优先，兼容 ``files/xadmin.json``）。"""

    raw: bytes | None = None
    try:
        with zipfile.ZipFile(archive) as bundle:
            names = set(bundle.namelist())
            for entry in ARCHIVE_MANIFEST_ENTRIES:
                if entry in names:
                    raw = bundle.read(entry)
                    break
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise ValueError(f"无法读取归档清单 {archive}：{exc}") from exc
    if raw is None:
        raise ValueError(f"归档缺少清单条目（{' / '.join(ARCHIVE_MANIFEST_ENTRIES)}）：{archive}")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"归档清单不是合法 JSON：{archive}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"归档清单必须是 JSON 对象：{archive}")
    return payload


def check_host_constraint(host_specifier: str, target_version: str) -> dict[str, Any]:
    """静态校验清单 host 约束是否包含目标宿主版本。"""

    specifier = str(host_specifier or "").strip()
    result: dict[str, Any] = {"specifier": specifier, "version": target_version, "ok": False, "message": ""}
    if not specifier:
        result["ok"] = True
        result["message"] = "清单未声明 host 约束"
        return result
    try:
        parsed_spec = SpecifierSet(specifier)
        target = Version(target_version)
    except (InvalidSpecifier, InvalidVersion) as exc:
        result["message"] = f"约束或版本非法：{exc}"
        return result
    if parsed_spec.contains(target, prereleases=True):
        result["ok"] = True
        result["message"] = f"host 约束 {specifier} 包含 {target_version}"
    else:
        result["message"] = f"host 约束 {specifier} 不包含 {target_version}"
    return result


def parse_cli_json(text: str) -> dict[str, Any] | None:
    """从命令输出中提取 JSON 对象（容忍前后日志噪声）。"""

    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        payload = json.loads(raw)
        return payload if isinstance(payload, dict) else None
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    found: dict[str, Any] | None = None
    for index, char in enumerate(raw):
        if char != "{":
            continue
        try:
            payload, _ = decoder.raw_decode(raw, index)
        except ValueError:
            continue
        if isinstance(payload, dict):
            found = payload
    return found


def extract_version_from_const(text: str) -> str | None:
    """从 ``server/const.py`` 文本解析 ``VERSION``。"""

    matched = VERSION_RE.search(str(text or ""))
    return matched.group(1).strip() if matched else None


def sanitize_tail(text: str, limit: int = 600) -> str:
    """清理 ANSI 控制码并截取尾部，用于证据字段。"""

    cleaned = ANSI_RE.sub("", str(text or "")).strip()
    return cleaned[-limit:]


def run_cmd(args: Sequence[str], *, timeout: int = 120, env: dict[str, str] | None = None) -> dict[str, Any]:
    """执行外部命令并返回结构化结果（不抛异常）。"""

    try:
        proc = subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "returncode": 124,
            "stdout": sanitize_tail(exc.stdout or ""),
            "stderr": f"命令超时（{timeout}s）",
        }
    except OSError as exc:
        return {"ok": False, "returncode": 127, "stdout": "", "stderr": str(exc)}
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": sanitize_tail(proc.stdout),
        "stderr": sanitize_tail(proc.stderr),
    }


def docker_inspect_env(container: str) -> dict[str, str]:
    """读取容器环境变量（仅用于取测试库凭据，不打印）。"""

    result = run_cmd(["docker", "inspect", container, "--format", "{{json .Config.Env}}"], timeout=30)
    if not result["ok"]:
        return {}
    try:
        items = json.loads(result["stdout"])
    except ValueError:
        return {}
    if not isinstance(items, list):
        return {}
    parsed: dict[str, str] = {}
    for item in items:
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            parsed[key] = value
    return parsed


def create_database(pg_container: str, database: str) -> dict[str, Any]:
    """在测试栈 PG 创建独立库（已存在则先强删）。"""

    if not DATABASE_RE.match(database):
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": f"非法库名：{database}"}
    shell = (
        'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 '
        f'-c "DROP DATABASE IF EXISTS {database} WITH (FORCE);" '
        f'-c "CREATE DATABASE {database};"'
    )
    return run_cmd(["docker", "exec", pg_container, "sh", "-c", shell], timeout=60)


def drop_database(pg_container: str, database: str) -> dict[str, Any]:
    """清理独立库。"""

    if not DATABASE_RE.match(database):
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": f"非法库名：{database}"}
    shell = (
        'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 '
        f'-c "DROP DATABASE IF EXISTS {database} WITH (FORCE);"'
    )
    return run_cmd(["docker", "exec", pg_container, "sh", "-c", shell], timeout=60)


def remove_container(container: str) -> dict[str, Any]:
    """删除临时容器（仅允许本脚本前缀的容器名）。"""

    if not container.startswith(CONTAINER_PREFIX):
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": "拒绝删除非矩阵容器"}
    return run_cmd(["docker", "rm", "-f", container], timeout=60)


def start_container(
    plan: HostPlan,
    *,
    config_path: Path,
    package_path: Path,
    public_key_path: Path | None,
    incompatible_path: Path | None,
    network: str,
) -> dict[str, Any]:
    """启动临时宿主容器（sleep 保活，后续逐条 docker exec 执行管理命令）。"""

    remove_container(plan.container)
    args = [
        "run",
        "-d",
        "--name",
        plan.container,
        "--network",
        network,
        "--label",
        "xadmin-verify-matrix=1",
        "-v",
        f"{config_path.resolve()}:{CONFIG_MOUNT}:ro",
        "-v",
        f"{package_path.resolve()}:{WORK_MOUNT}/package.xadminpkg:ro",
    ]
    if public_key_path is not None:
        args.extend(["-v", f"{public_key_path.resolve()}:{WORK_MOUNT}/signing.pub:ro"])
    if incompatible_path is not None:
        args.extend(["-v", f"{incompatible_path.resolve()}:{WORK_MOUNT}/incompatible.xadminpkg:ro"])
    args.extend(["--entrypoint", "sleep", plan.image, "365d"])
    return run_cmd(["docker", *args], timeout=120)


def exec_host(container: str, command: Sequence[str], *, timeout: int) -> dict[str, Any]:
    return run_cmd(["docker", "exec", container, *command], timeout=timeout)


def probe_host_version(container: str, timeout: int) -> str | None:
    """在容器内读取 ``server/const.py`` 的 VERSION（不启动 Django）。"""

    code = (
        "import pathlib,re;"
        "m=re.search(r'^VERSION\\s*=\\s*[\"\\']([^\"\\']+)[\"\\']',"
        "pathlib.Path('server/const.py').read_text(),re.M);"
        "print(m.group(1) if m else '')"
    )
    result = exec_host(container, ["python", "-c", code], timeout=min(timeout, 60))
    if not result["ok"]:
        return None
    lines = [line.strip() for line in result["stdout"].splitlines() if line.strip()]
    return lines[-1] if lines and lines[-1] != "None" else None


def json_step(result: dict[str, Any]) -> dict[str, Any]:
    """把命令结果转成 JSON 步骤记录。"""

    payload = parse_cli_json(result.get("stdout", ""))
    error_text = sanitize_tail(result.get("stderr", "") or result.get("stdout", ""), 400)
    return {
        "ok": bool(result["ok"] and (payload is None or payload.get("ok", True))),
        "returncode": result["returncode"],
        "payload": payload,
        "error": error_text if not result["ok"] else "",
    }


def xadmin_args(*parts: str) -> list[str]:
    return ["python", "manage.py", "xadmin", *parts]


def host_record(plan: HostPlan, manifest: dict[str, Any], *, incompatible_package: bool) -> dict[str, Any]:
    return {
        "image": plan.image,
        "expected_version": plan.version,
        "host_version": None,
        "container": plan.container,
        "database": plan.database,
        "cache_ids": list(plan.cache_ids),
        "static_compat": check_host_constraint(str(manifest.get("host") or ""), plan.version),
        "migrate": {"ok": False, "returncode": None, "error": ""},
        "load_init_json": {"ok": False, "returncode": None, "error": ""},
        "plugin_cli": {"available": False, "returncode": None, "message": ""},
        "install": {"ok": False, "returncode": None, "payload": None, "error": ""},
        "grants": {"ok": None, "payload": None, "error": ""},
        "enable": {"ok": False, "payload": None, "error": ""},
        "status": {"ok": False, "payload": None, "error": ""},
        "health": {"ok": False, "payload": None, "error": ""},
        "verify": {"ok": False, "payload": None, "error": ""},
        "incompatible": {"checked": False, "rejected": None, "reason": ""},
        "outcome": "failed",
        "errors": [],
    }


def evaluate_outcome(record: dict[str, Any], *, incompatible_package: bool) -> str:
    """汇总单个宿主结果：ok / host_unsupported / failed。"""

    if not record["plugin_cli"]["available"]:
        return "host_unsupported"
    checks = [
        record["install"]["ok"],
        record["enable"]["ok"],
        record["status"]["ok"],
        record["health"]["ok"],
        record["verify"]["ok"],
    ]
    status_payload = record["status"].get("payload") or {}
    if status_payload:
        checks.append(bool(status_payload.get("enabled")))
        checks.append(bool(status_payload.get("available")))
    health_payload = record["health"].get("payload") or {}
    counts = health_payload.get("counts") if isinstance(health_payload, dict) else None
    if isinstance(counts, dict):
        checks.append(int(counts.get("errors", 0) or 0) == 0)
    if incompatible_package:
        checks.append(bool(record["incompatible"].get("rejected")))
    return "ok" if all(checks) else "failed"
