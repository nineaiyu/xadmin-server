#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""xadmin PyPI 独立包的专属 tag 约定与真实发布门禁。

固定映射（不可通过 workflow input 自由填 tag）：
- ``xadmin-common`` -> ``common-vX.Y.Z``
- ``xadmin-devtools`` -> ``xadmin-devtools-vX.Y.Z``
- ``xadmin-cli`` -> ``xadmin-cli-vX.Y.Z``
- ``xadmin-io`` -> ``xadmin-io-vX.Y.Z``
- 官方 app 包（``xadmin-demo`` / ``xadmin-chat`` / ``xadmin-dataset`` / ``xadmin-ai`` /
  ``xadmin-approval`` / ``xadmin-auth-extras`` / ``xadmin-open-platform`` /
  ``xadmin-integrations`` / ``xadmin-demo-seed`` / ``xadmin-market`` /
  ``xadmin-ldap`` / ``xadmin-ops`` / ``xadmin-datamask``）-> ``<dist>-vX.Y.Z``
"""

from __future__ import annotations

import re
from pathlib import Path

TAG_PREFIXES = {
    "xadmin-common": "common-v",
    "xadmin-devtools": "xadmin-devtools-v",
    "xadmin-cli": "xadmin-cli-v",
    "xadmin-io": "xadmin-io-v",
    "xadmin-demo": "xadmin-demo-v",
    "xadmin-chat": "xadmin-chat-v",
    "xadmin-dataset": "xadmin-dataset-v",
    "xadmin-ai": "xadmin-ai-v",
    "xadmin-approval": "xadmin-approval-v",
    "xadmin-auth-extras": "xadmin-auth-extras-v",
    "xadmin-open-platform": "xadmin-open-platform-v",
    "xadmin-integrations": "xadmin-integrations-v",
    "xadmin-demo-seed": "xadmin-demo-seed-v",
    "xadmin-market": "xadmin-market-v",
    "xadmin-ldap": "xadmin-ldap-v",
    "xadmin-ops": "xadmin-ops-v",
    "xadmin-datamask": "xadmin-datamask-v",
}

ENV_REF_TYPE = "GITHUB_REF_TYPE"
ENV_REF_NAME = "GITHUB_REF_NAME"


def expected_tag(package: str, version: str, tag_prefix: str | None = None) -> str:
    canonical = TAG_PREFIXES.get(package)
    if canonical is None:
        raise ValueError(f"未知 PyPI 分发包：{package}")
    if tag_prefix is not None and tag_prefix != canonical:
        raise ValueError(f"tag 前缀与包不匹配：{package} 应为 {canonical!r}，收到 {tag_prefix!r}")
    if not version:
        raise ValueError("版本不能为空")
    return f"{canonical}{version}"


def validate_release_tag(
    package: str,
    version: str,
    ref_type: str,
    ref_name: str,
    tag_prefix: str | None = None,
) -> list[str]:
    """真实发布 tag 门禁：仅 ref_type=tag 且 ref_name 严格等于 <prefix><version> 才通过。"""
    try:
        expected = expected_tag(package, version, tag_prefix)
    except ValueError as exc:
        return [str(exc)]
    problems: list[str] = []
    if ref_type != "tag":
        problems.append(f"真实发布只允许从 tag 触发：github.ref_type 应为 tag（当前 {ref_type or '<空>'}）")
    if ref_name != expected:
        problems.append(f"真实发布 tag 不匹配：需要 {expected}（当前 {ref_name or '<空>'}）")
    return problems


def read_common_version(root: Path) -> str:
    path = root / "packages/xadmin-common/common/__init__.py"
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', path.read_text(encoding="utf-8"), re.MULTILINE)
    if not match:
        raise ValueError(f"无法从 {path} 读取版本")
    return match.group(1)
