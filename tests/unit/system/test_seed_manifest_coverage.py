# -*- coding: utf-8 -*-
"""内置应用种子清单覆盖守护。

所有已装配的内置 xadmin app 都必须提供可解析的 ``seeds/manifest.json``；
缺失清单时其种子/归属声明会被静默跳过（新增应用尤其容易漏）。
"""

import json
from pathlib import Path

import pytest
from django.apps import apps as django_apps

from common.core.package import load_official_packages
from system.services.seeding import build_plan, discover, parse_manifest, validate_plan

REPO_ROOT = Path(__file__).resolve().parents[3]
OFFICIAL_APP_LABELS = tuple(sorted(package.id for package in load_official_packages(REPO_ROOT)))

NEW_MANIFESTS = {
    "mfa": ("api/mfa/",),
    "devtools": (),
    "integrations": (),
    "demo_seed": (),
}


def _app_dir(label: str) -> Path:
    """内置 app 目录：按官方包清单定位（根目录或 packages/ 工作区成员包内）。"""
    packages = {package.id: package for package in load_official_packages(REPO_ROOT)}
    return packages[label].root


def _manifest_path(label: str) -> Path:
    return _app_dir(label) / "seeds" / "manifest.json"


@pytest.mark.parametrize("label", OFFICIAL_APP_LABELS)
def test_builtin_app_ships_valid_seed_manifest(label):
    path = _manifest_path(label)
    assert path.is_file(), f"内置应用缺少种子清单：{label}"

    manifest, problems = parse_manifest(path, expected_app=label)

    assert problems == [], f"{label} 的种子清单校验报错：{problems}"
    assert manifest is not None
    assert manifest.app == label


def test_installed_xadmin_apps_all_expose_seed_manifest():
    assert len(OFFICIAL_APP_LABELS) == 17
    installed = [config.label for config in django_apps.get_app_configs() if config.label in OFFICIAL_APP_LABELS]
    discovered = discover()
    missing = [label for label in installed if label not in discovered.manifests]
    assert missing == [], f"已装配但未被种子发现层收录：{missing}"


@pytest.mark.parametrize("label", tuple(NEW_MANIFESTS))
def test_new_manifest_is_minimal_valid_and_discovered(label):
    path = _manifest_path(label)
    raw = json.loads(path.read_text(encoding="utf-8"))
    manifest, problems = parse_manifest(path, expected_app=label)

    assert problems == []
    assert manifest is not None
    assert raw["version"] == 1
    assert manifest.depends == ("system", "identity")
    assert manifest.url_prefixes == NEW_MANIFESTS[label]
    assert manifest.files == ()
    assert manifest.grants is None


def test_shipped_seed_plan_has_no_errors():
    discovery = discover()
    result = validate_plan(build_plan(discovery, include_sample=True), manifests=discovery.manifests)
    errors = [problem for problem in result.problems if problem.level == "error"]
    assert errors == []
