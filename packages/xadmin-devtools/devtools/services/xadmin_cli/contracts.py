#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包 CLI：契约解析命令（只读，不访问数据库）。"""

from __future__ import annotations

from typing import Any

from common.core.package import (
    ContractEntry,
    ContractProvider,
    ContractRequirement,
    discover_package_records,
    resolve_contracts,
)

from .output import CliResult, format_table, problem_to_dict, problems_to_error_lines

_TABLE_COLUMNS = ("契约", "来源", "提供方", "需求", "选中", "状态")


def _provider_label(provider: ContractProvider) -> str:
    if provider.source == "core":
        return f"core@{provider.version}"
    return f"{provider.package}@{provider.version}"


def _provider_dto(provider: ContractProvider) -> dict[str, str]:
    return {"package": provider.package, "version": provider.version, "source": provider.source}


def _requirement_dto(item: ContractRequirement) -> dict[str, Any]:
    return {
        "package": item.package,
        "version": item.version,
        "resolved": item.resolved,
        "selected": item.selected_package,
    }


def _entry_dto(entry: ContractEntry) -> dict[str, Any]:
    selected = entry.selected
    return {
        "name": entry.name,
        "source": entry.source,
        "providers": [_provider_dto(item) for item in entry.providers],
        "requirements": [_requirement_dto(item) for item in entry.requirements],
        "selected": {"package": selected.package, "version": selected.version} if selected else None,
        "resolved": entry.resolved,
    }


def _requirement_label(item: ContractRequirement) -> str:
    prefix = f"{item.package}@{item.version}"
    if not item.resolved:
        return f"{prefix}→未解析"
    return f"{prefix}→{item.selected_package or 'core'}"


def _contracts_table(entries: list[ContractEntry]) -> str:
    rows = [
        (
            entry.name,
            entry.source,
            ", ".join(_provider_label(provider) for provider in entry.providers) or "-",
            ", ".join(_requirement_label(item) for item in entry.requirements) or "-",
            _provider_label(entry.selected) if entry.selected is not None else "-",
            "已解析" if entry.resolved else "未解析",
        )
        for entry in entries
    ]
    return format_table(_TABLE_COLUMNS, rows)


def run_contracts_command(options: dict[str, Any]) -> CliResult:
    """解析全部契约的提供方/需求与版本协商结果，输出 JSON 或人类表格。"""

    records = discover_package_records()
    resolution = resolve_contracts(records)
    entries = [_entry_dto(entry) for entry in resolution.entries]
    problems = list(resolution.problems)
    payload = {
        "ok": not problems,
        "count": len(entries),
        "contracts": entries,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if options.get("json_output"):
        return result
    if resolution.entries:
        result.lines.append(f"[xadmin package contracts] 契约 {len(entries)} 个，问题 {len(problems)} 个")
        result.lines.append(_contracts_table(list(resolution.entries)))
    else:
        result.lines.append("未发现契约声明（包清单 contracts.provides / contracts.requires 均为空）")
    return result
