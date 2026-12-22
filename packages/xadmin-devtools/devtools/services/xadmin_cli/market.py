#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin market index`` 子命令：从 ``.xadminpkg`` 生成 / 校验插件市场索引.

命令形态::

    xadmin market index build  --dir <dir> --output <index.json>
        [--source-id <id>] [--source-name <name>] [--base-url <http(s)://host/path>]
        [--generated-at <iso>] [--force] [--json]
    xadmin market index verify <index.json> [--json]

产物遵循插件市场索引协议 ``xadmin-plugin-index.json``（``schemaVersion: 1``），
字段与上限以 ``plugin_market.services.index_protocol`` 为准；索引是不可信元数据，
安装时仍以归档内清单、摘要与签名信任链为准。本命令只做本地文件操作，零宿主可用。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from packaging.version import InvalidVersion, Version

from common.core.package import Problem, is_valid_declared_permission_name

from .output import CliResult, format_problem, problem_to_dict
from .package_archive import read_archive_manifest

__all__ = ["register_market_parsers", "run_market_command"]

SCHEMA_VERSION = 1
CODE_INVALID = "XADM-PKG-441"
CODE_NOT_FOUND = "XADM-PKG-301"
CODE_CONFLICT = "XADM-PKG-409"
MAX_PLUGINS = 500
MAX_VERSIONS = 50
MAX_LIST_ITEMS = 50
MAX_LIST_ITEM_LENGTH = 64
MAX_PACKAGE_ID_LENGTH = 128
MAX_NAME_LENGTH = 200
MAX_SUMMARY_LENGTH = 2000
MAX_DESCRIPTION_BYTES = 8 * 1024
MAX_CHANGELOG_BYTES = 8 * 1024
MAX_TEXT_LENGTH = 512
MAX_URL_LENGTH = 2048
MAX_SPECIFIER_LENGTH = 128
ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
HASH_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")


def _add_market_index_parsers(actions: Any, add_json_flag: Callable[[Any], None]) -> None:
    index_parser = actions.add_parser("index", help="插件市场索引：build 生成 / verify 校验")
    sub = index_parser.add_subparsers(dest="index_action", required=True, metavar="<action>")

    build = sub.add_parser("build", help="扫描目录内 .xadminpkg 生成 xadmin-plugin-index.json")
    build.add_argument("--dir", default=".", help="包含 .xadminpkg 的目录（默认当前目录）")
    build.add_argument("--output", required=True, help="输出的索引 JSON 路径")
    build.add_argument("--source-id", default="", dest="source_id", help="索引 source.id（可选）")
    build.add_argument("--source-name", default="", dest="source_name", help="索引 source.name（可选）")
    build.add_argument(
        "--base-url",
        default="",
        dest="base_url",
        help="归档下载地址前缀（如 https://example.com/plugins；缺省写相对文件名）",
    )
    build.add_argument(
        "--generated-at",
        default="",
        dest="generated_at",
        help="索引 generatedAt（缺省当前 UTC 时间；传固定值可复现构建）",
    )
    build.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
    add_json_flag(build)

    verify = sub.add_parser("verify", help="校验 xadmin-plugin-index.json 结构与上限")
    verify.add_argument("file", help="索引 JSON 文件路径")
    add_json_flag(verify)


def register_market_parsers(groups: Any, add_json_flag: Callable[[Any], None]) -> None:
    """注册 ``xadmin market`` 子命令组。"""

    market = groups.add_parser(
        "market",
        help="插件市场：index build / verify（从 .xadminpkg 生成并校验市场索引）",
    )
    actions = market.add_subparsers(dest="action", required=True, metavar="<action>")
    _add_market_index_parsers(actions, add_json_flag)


def run_market_command(action: str, options: dict[str, Any]) -> CliResult:
    """分派 ``xadmin market`` 动作。"""

    if action != "index":
        return CliResult(
            payload={"ok": False, "error": f"未知 market 子命令：{action}"},
            error_lines=[f"未知 market 子命令：{action}"],
            exit_code=2,
        )
    index_action = str(options.get("index_action") or "")
    if index_action == "build":
        return _run_index_build(options)
    if index_action == "verify":
        return _run_index_verify(options)
    return CliResult(
        payload={"ok": False, "error": f"未知 market index 动作：{index_action}"},
        error_lines=[f"未知 market index 动作：{index_action}"],
        exit_code=2,
    )


def _problems_result(problems: list[Problem], payload: dict[str, Any], header: str) -> CliResult:
    data = {
        **payload,
        "ok": False,
        "error": problems[0].message if problems else "操作失败",
        "problems": [problem_to_dict(item) for item in problems],
    }
    return CliResult(
        payload=data, error_lines=[f"[{header}] 失败", *(format_problem(item) for item in problems)], exit_code=1
    )


def _result_problem(code: str, message: str, path: str = "") -> Problem:
    return Problem(code=code, message=message, path=path)


def _http_url_problem(value: Any, context: str, *, allow_relative: bool = False) -> Problem | None:
    if not isinstance(value, str) or not value.strip():
        return _result_problem(CODE_INVALID, f"{context} 不能为空")
    text = value.strip()
    if len(text) > MAX_URL_LENGTH:
        return _result_problem(CODE_INVALID, f"{context} 超过长度上限 {MAX_URL_LENGTH}")
    if allow_relative and not text.lower().startswith(("http://", "https://")):
        return None
    if any(ch.isspace() for ch in text):
        return _result_problem(CODE_INVALID, f"{context} 含空白字符")
    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return _result_problem(CODE_INVALID, f"{context} 仅支持合法 http/https URL")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return _result_problem(CODE_INVALID, f"{context} 不允许携带 userinfo")
    try:
        _port = parts.port
    except ValueError:
        return _result_problem(CODE_INVALID, f"{context} 端口非法")
    return None


def _string_list_problems(value: Any, context: str) -> list[Problem]:
    if value is None:
        return []
    if not isinstance(value, list):
        return [_result_problem(CODE_INVALID, f"{context} 必须是字符串数组")]
    if len(value) > MAX_LIST_ITEMS:
        return [_result_problem(CODE_INVALID, f"{context} 数量超过上限 {MAX_LIST_ITEMS}")]
    problems: list[Problem] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, str) or not raw.strip():
            problems.append(_result_problem(CODE_INVALID, f"{context}[{index}] 必须是非空字符串"))
        elif len(raw.strip()) > MAX_LIST_ITEM_LENGTH:
            problems.append(_result_problem(CODE_INVALID, f"{context}[{index}] 超过长度上限 {MAX_LIST_ITEM_LENGTH}"))
    return problems


def _optional_str_problem(value: Any, context: str, *, max_length: int) -> Problem | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return _result_problem(CODE_INVALID, f"{context} 必须是字符串")
    if len(value.strip()) > max_length:
        return _result_problem(CODE_INVALID, f"{context} 超过长度上限 {max_length}")
    return None


def _signature_problems(value: Any, context: str) -> list[Problem]:
    if value is None:
        return []
    if not isinstance(value, dict):
        return [_result_problem(CODE_INVALID, f"{context} 必须是对象")]
    problems: list[Problem] = []
    for key in ("algorithm", "keyId", "value"):
        raw = value.get(key)
        if not isinstance(raw, str) or not raw.strip():
            problems.append(_result_problem(CODE_INVALID, f"{context}.{key} 必须是非空字符串"))
        elif len(raw.strip()) > MAX_TEXT_LENGTH:
            problems.append(_result_problem(CODE_INVALID, f"{context}.{key} 超过长度上限 {MAX_TEXT_LENGTH}"))
    return problems


def _version_problems(item: Any, context: str) -> list[Problem]:
    if not isinstance(item, dict):
        return [_result_problem(CODE_INVALID, f"{context} 必须是对象")]
    problems: list[Problem] = []
    version = item.get("version")
    if not isinstance(version, str) or not version.strip() or len(version.strip()) > 64:
        problems.append(_result_problem(CODE_INVALID, f"{context}.version 不能为空且不超过 64 字符"))
    else:
        try:
            Version(version.strip())
        except InvalidVersion:
            problems.append(_result_problem(CODE_INVALID, f"{context}.version {version!r} 不是合法的 PEP 440 版本号"))
    sha256 = item.get("sha256")
    if not isinstance(sha256, str) or not HASH_PATTERN.match(sha256):
        problems.append(_result_problem(CODE_INVALID, f"{context}.sha256 必须是 64 位十六进制摘要"))
    size = item.get("size", 0)
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        problems.append(_result_problem(CODE_INVALID, f"{context}.size 必须是非负整数"))
    for field, limit in (("host", MAX_SPECIFIER_LENGTH), ("publishedAt", 64)):
        problem = _optional_str_problem(item.get(field), f"{context}.{field}", max_length=limit)
        if problem is not None:
            problems.append(problem)
    changelog = item.get("changelog")
    if changelog is not None and not isinstance(changelog, str):
        problems.append(_result_problem(CODE_INVALID, f"{context}.changelog 必须是字符串"))
    elif isinstance(changelog, str) and len(changelog.encode("utf-8")) > MAX_CHANGELOG_BYTES:
        problems.append(_result_problem(CODE_INVALID, f"{context}.changelog 超过大小上限 {MAX_CHANGELOG_BYTES} 字节"))
    sdk = item.get("sdk")
    if sdk is not None:
        if not isinstance(sdk, dict):
            problems.append(_result_problem(CODE_INVALID, f"{context}.sdk 必须是对象"))
        else:
            for key in ("backend", "frontend"):
                problem = _optional_str_problem(sdk.get(key), f"{context}.sdk.{key}", max_length=MAX_SPECIFIER_LENGTH)
                if problem is not None:
                    problems.append(problem)
    problems.extend(_signature_problems(item.get("signature"), f"{context}.signature"))
    permissions = item.get("permissions")
    if permissions is not None:
        problems.extend(_string_list_problems(permissions, f"{context}.permissions"))
        if isinstance(permissions, list):
            for name in permissions:
                if isinstance(name, str) and name.strip() and not is_valid_declared_permission_name(name.strip()):
                    problems.append(_result_problem(CODE_INVALID, f"{context}.permissions 含非法权限名：{name!r}"))
    deprecated = item.get("deprecated", False)
    if not isinstance(deprecated, bool):
        problems.append(_result_problem(CODE_INVALID, f"{context}.deprecated 必须是布尔值"))
    url_problem = _http_url_problem(item.get("downloadUrl"), f"{context}.downloadUrl", allow_relative=True)
    if url_problem is not None:
        problems.append(url_problem)
    return problems


def _plugin_problems(item: Any, index: int) -> list[Problem]:
    context = f"plugins[{index}]"
    if not isinstance(item, dict):
        return [_result_problem(CODE_INVALID, f"{context} 必须是对象")]
    problems: list[Problem] = []
    package_id = item.get("id")
    if not isinstance(package_id, str) or not package_id.strip() or len(package_id.strip()) > MAX_PACKAGE_ID_LENGTH:
        problems.append(_result_problem(CODE_INVALID, f"{context}.id 不能为空且不超过 {MAX_PACKAGE_ID_LENGTH} 字符"))
    elif not ID_PATTERN.match(package_id.strip()):
        problems.append(_result_problem(CODE_INVALID, f"{context}.id {package_id!r} 不合法：须匹配 ^[a-z][a-z0-9_-]*$"))
    name = item.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_NAME_LENGTH:
        problems.append(_result_problem(CODE_INVALID, f"{context}.name 不能为空且不超过 {MAX_NAME_LENGTH} 字符"))
    for field, limit in (
        ("summary", MAX_SUMMARY_LENGTH),
        ("author", 128),
        ("license", 64),
        ("icon", 512),
    ):
        problem = _optional_str_problem(item.get(field), f"{context}.{field}", max_length=limit)
        if problem is not None:
            problems.append(problem)
    description = item.get("description", "")
    if description is not None:
        if not isinstance(description, str):
            problems.append(_result_problem(CODE_INVALID, f"{context}.description 必须是字符串"))
        elif len(description.encode("utf-8")) > MAX_DESCRIPTION_BYTES:
            problems.append(
                _result_problem(CODE_INVALID, f"{context}.description 超过大小上限 {MAX_DESCRIPTION_BYTES} 字节")
            )
    for field in ("homepage", "repository"):
        raw = item.get(field)
        if isinstance(raw, str) and raw.strip():
            problem = _http_url_problem(raw, f"{context}.{field}")
            if problem is not None:
                problems.append(problem)
    problems.extend(_string_list_problems(item.get("categories"), f"{context}.categories"))
    problems.extend(_string_list_problems(item.get("tags"), f"{context}.tags"))
    raw_versions = item.get("versions")
    if not isinstance(raw_versions, list) or not raw_versions:
        problems.append(_result_problem(CODE_INVALID, f"{context}.versions 必须是非空数组"))
        return problems
    if len(raw_versions) > MAX_VERSIONS:
        problems.append(_result_problem(CODE_INVALID, f"{context}.versions 数量超过上限 {MAX_VERSIONS}"))
    version_names: set[str] = set()
    for version_index, version_item in enumerate(raw_versions):
        problems.extend(_version_problems(version_item, f"{context}.versions[{version_index}]"))
        if isinstance(version_item, dict) and isinstance(version_item.get("version"), str):
            version_names.add(version_item["version"].strip())
    latest = item.get("latest")
    if latest is None or latest == "":
        latest = raw_versions[0].get("version") if isinstance(raw_versions[0], dict) else None
    if not isinstance(latest, str) or latest.strip() not in version_names:
        problems.append(_result_problem(CODE_INVALID, f"{context}.latest {latest!r} 不在 versions 中"))
    return problems


def validate_index_payload(payload: Any) -> list[Problem]:
    """按市场索引协议校验载荷，返回问题列表（空列表表示通过）。"""

    if not isinstance(payload, dict):
        return [_result_problem(CODE_INVALID, "索引顶层必须是 JSON 对象")]
    problems: list[Problem] = []
    schema_version = payload.get("schemaVersion")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version != SCHEMA_VERSION:
        problems.append(_result_problem(CODE_INVALID, f"索引 schemaVersion 必须为整数 {SCHEMA_VERSION}"))
    generated_at = payload.get("generatedAt")
    if generated_at is not None and (not isinstance(generated_at, str) or len(generated_at.strip()) > 64):
        problems.append(_result_problem(CODE_INVALID, "index.generatedAt 必须是不超过 64 字符的字符串"))
    source = payload.get("source")
    if source is not None:
        if not isinstance(source, dict):
            problems.append(_result_problem(CODE_INVALID, "索引 source 必须是对象"))
        else:
            for field, limit in (("id", 128), ("name", MAX_NAME_LENGTH)):
                problem = _optional_str_problem(source.get(field), f"source.{field}", max_length=limit)
                if problem is not None:
                    problems.append(problem)
    raw_plugins = payload.get("plugins")
    if not isinstance(raw_plugins, list):
        problems.append(_result_problem(CODE_INVALID, "索引缺少 plugins 数组"))
        return problems
    if len(raw_plugins) > MAX_PLUGINS:
        problems.append(_result_problem(CODE_INVALID, f"索引 plugins 数量超过上限 {MAX_PLUGINS}"))
    seen: set[str] = set()
    for index, item in enumerate(raw_plugins):
        problems.extend(_plugin_problems(item, index))
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            package_id = item["id"].strip()
            if package_id in seen:
                problems.append(_result_problem(CODE_INVALID, f"plugins[{index}].id {package_id!r} 重复"))
            seen.add(package_id)
    return problems


def _archive_sha256_size(archive_path: Path) -> tuple[str, int]:
    data = archive_path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def _download_url(archive_name: str, base_url: str) -> str:
    if not base_url.strip():
        return archive_name
    return f"{base_url.strip().rstrip('/')}/{archive_name}"


def _build_version_entry(
    archive_path: Path, base_url: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[Problem]]:
    problems: list[Problem] = []
    if not archive_path.is_file():
        return None, None, [_result_problem(CODE_NOT_FOUND, f"归档不存在：{archive_path}", str(archive_path))]
    manifest, signature, manifest_problems = read_archive_manifest(archive_path)
    if manifest_problems or manifest is None:
        return None, None, manifest_problems or [_result_problem(CODE_INVALID, "归档清单读取失败", str(archive_path))]
    try:
        Version(manifest.version)
    except InvalidVersion:
        problems.append(
            _result_problem(CODE_INVALID, f"版本 {manifest.version!r} 不是合法 PEP 440 版本", str(archive_path))
        )
    digest, size = _archive_sha256_size(archive_path)
    version_entry: dict[str, Any] = {
        "version": manifest.version,
        "host": manifest.host,
        "sdk": {"backend": manifest.sdk_backend, "frontend": manifest.sdk_frontend},
        "size": size,
        "sha256": digest,
        "downloadUrl": _download_url(archive_path.name, base_url),
        "permissions": list(manifest.permissions),
    }
    if signature is not None:
        version_entry["signature"] = signature
    plugin_entry: dict[str, Any] = {
        "id": manifest.id,
        "name": manifest.name,
        "summary": manifest.description[:MAX_SUMMARY_LENGTH],
        "description": manifest.description,
        "tags": list(manifest.tags),
        "author": ", ".join(manifest.authors),
        "license": manifest.license,
        "homepage": manifest.homepage,
        "repository": manifest.repository,
        "icon": manifest.icon,
    }
    return plugin_entry, version_entry, problems


def _merge_plugins(entries: list[tuple[dict[str, Any], dict[str, Any]]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for plugin, version in entries:
        record = grouped.setdefault(plugin["id"], {**plugin, "versions": []})
        record["versions"].append(version)
    plugins: list[dict[str, Any]] = []
    for package_id in sorted(grouped):
        record = grouped[package_id]
        record["versions"].sort(key=lambda item: Version(str(item["version"])), reverse=True)
        record["latest"] = record["versions"][0]["version"]
        plugins.append(record)
    return plugins


def _run_index_build(options: dict[str, Any]) -> CliResult:
    directory = Path(str(options.get("dir") or ".")).resolve()
    output = Path(str(options.get("output") or "")).resolve()
    base_url = str(options.get("base_url") or "")
    problems: list[Problem] = []
    if not directory.is_dir():
        return _problems_result(
            [_result_problem(CODE_NOT_FOUND, f"目录不存在：{directory}", str(directory))],
            {"file": str(output)},
            "xadmin market index build",
        )
    if output.exists() and not options.get("force"):
        return _problems_result(
            [_result_problem(CODE_CONFLICT, f"输出文件已存在（需 --force 覆盖）：{output}", str(output))],
            {"file": str(output)},
            "xadmin market index build",
        )
    if base_url:
        url_problem = _http_url_problem(base_url, "base-url")
        if url_problem is not None:
            problems.append(url_problem)
    archives = sorted(directory.glob("*.xadminpkg"))
    if not archives:
        problems.append(_result_problem(CODE_INVALID, f"目录中未找到 .xadminpkg 归档：{directory}", str(directory)))
    entries: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for archive in archives:
        plugin, version, archive_problems = _build_version_entry(archive, base_url)
        problems.extend(archive_problems)
        if plugin is not None and version is not None:
            entries.append((plugin, version))
    if problems:
        return _problems_result(problems, {"file": str(output)}, "xadmin market index build")
    plugins = _merge_plugins(entries)
    seen_versions: set[tuple[str, str]] = set()
    for plugin in plugins:
        for version in plugin["versions"]:
            key = (plugin["id"], str(version["version"]))
            if key in seen_versions:
                problems.append(_result_problem(CODE_INVALID, f"插件 {plugin['id']} 版本 {key[1]} 重复"))
            seen_versions.add(key)
    generated_at = str(options.get("generated_at") or "") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "source": {"id": str(options.get("source_id") or ""), "name": str(options.get("source_name") or "")},
        "generatedAt": generated_at,
        "plugins": plugins,
    }
    problems.extend(validate_index_payload(payload))
    if problems:
        return _problems_result(problems, {"file": str(output)}, "xadmin market index build")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    version_count = sum(len(plugin["versions"]) for plugin in plugins)
    summary = {"ok": True, "file": str(output), "plugins": len(plugins), "versions": version_count}
    return CliResult(
        payload={**summary, "index": payload},
        lines=[f"[xadmin market index build] 已生成 {output}（{len(plugins)} 个插件 / {version_count} 个版本）"],
    )


def _run_index_verify(options: dict[str, Any]) -> CliResult:
    index_path = Path(str(options.get("file") or "")).resolve()
    header = "xadmin market index verify"
    if not index_path.is_file():
        return _problems_result(
            [_result_problem(CODE_NOT_FOUND, f"索引文件不存在：{index_path}", str(index_path))],
            {"file": str(index_path)},
            header,
        )
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return _problems_result(
            [_result_problem(CODE_INVALID, f"索引文件不是合法 JSON：{exc}", str(index_path))],
            {"file": str(index_path)},
            header,
        )
    problems = validate_index_payload(payload)
    if problems:
        return _problems_result(problems, {"file": str(index_path)}, header)
    plugins = payload.get("plugins") or []
    version_count = sum(len(plugin.get("versions") or []) for plugin in plugins if isinstance(plugin, dict))
    return CliResult(
        payload={"ok": True, "file": str(index_path), "plugins": len(plugins), "versions": version_count},
        lines=[f"[{header}] {index_path} 通过（{len(plugins)} 个插件 / {version_count} 个版本）"],
    )
