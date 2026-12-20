# -*- coding: utf-8 -*-
"""``examples/plugin-templates/`` 与生成器同源守护（PM-72）。

四套发布样例必须能用 ``package_artifacts()`` 当前输出逐文件复现（文件集合 + 内容）；
改了生成器而没重新生成样例时本用例直接失败。
"""

import json
from pathlib import Path

import pytest
from django.conf import settings

from common.core.package import load_package_manifest, validate_package_manifest
from common.plugin_sdk import PLUGIN_SDK_VERSION
from devtools.services.plugins.package_scaffold import package_artifacts
from devtools.services.plugins.request import ScaffoldRequest, parse_names

TEMPLATES_ROOT = Path(__file__).resolve().parents[3] / "examples" / "plugin-templates"
IGNORED_PARTS = {"__pycache__", ".pytest_cache"}

#: 样例目录 → (模板名, 是否 with_demo_model, 是否生成前端)
EXAMPLE_SPECS = {
    "backend": ("backend", False, False),
    "fullstack": ("fullstack", True, True),
    "adapter": ("adapter", False, False),
    "widget": ("widget", False, True),
}


def _example_request(directory: str) -> ScaffoldRequest:
    template, with_demo_model, with_frontend = EXAMPLE_SPECS[directory]
    root = TEMPLATES_ROOT / directory
    frontend_root = root / "frontend" / "xadmin-client" if with_frontend else None
    return ScaffoldRequest(
        names=parse_names(f"plugin-template-{directory}"),
        package_root=root,
        frontend_root=frontend_root,
        host=">=6.0,<7",
        with_frontend=with_frontend,
        with_demo_model=with_demo_model,
        template=template,
    )


def _existing_files(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in root.rglob("*")
        if path.is_file() and path.suffix != ".pyc" and not (IGNORED_PARTS & set(path.parts))
    }


@pytest.mark.parametrize("directory", sorted(EXAMPLE_SPECS))
def test_example_directory_matches_generator_output(directory):
    root = TEMPLATES_ROOT / directory
    request = _example_request(directory)
    generated = {
        artifact.path.relative_to(root).as_posix(): artifact.content for artifact in package_artifacts(request)
    }
    existing = _existing_files(root)

    assert set(generated) == set(existing), (
        f"{directory} 文件集合与生成器不同源：仅生成器有 {sorted(set(generated) - set(existing))}；"
        f"仅样例有 {sorted(set(existing) - set(generated))}"
    )
    mismatched = sorted(rel for rel in generated if generated[rel] != existing[rel])
    assert mismatched == [], f"{directory} 内容与生成器不同源（请重新生成样例）：{mismatched}"


@pytest.mark.parametrize("directory", sorted(EXAMPLE_SPECS))
def test_example_manifest_validates(directory):
    root = TEMPLATES_ROOT / directory
    manifest_path = next(path for path in root.glob("*/xadmin.json"))
    manifest = load_package_manifest(manifest_path)
    problems = validate_package_manifest(
        manifest,
        host_version=str(settings.VERSION),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    assert problems == []
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert payload["version"] == "0.1.0"
