# -*- coding: utf-8 -*-
"""``xadmin.sdk`` / ``xadmin.testing`` 公开命名空间守护。

锁四件事：

1. ``xadmin.sdk`` 的公开面与 ``common.plugin_sdk`` 完全一致、逐个对象 ``is`` 恒等；
2. ``xadmin.sdk`` 是纯门面（不复制实现），且 import 期不提前加载 ``common.plugin_sdk``；
3. ``py.typed`` 随包分发（PEP 561 类型标记）；
4. ``xadmin.testing`` 的清单 / 注册表断言真实调用内核校验并给出带问题码的失败信息。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import xadmin
import xadmin.sdk as sdk
from xadmin.testing import (
    assert_package_manifest,
    assert_package_registry,
    build_test_registry,
)

import common.plugin_sdk as plugin_sdk

REPO_ROOT = Path(__file__).resolve().parents[3]
COMMON_PACKAGE_DIR = REPO_ROOT / "packages" / "xadmin-common"

#: xadmin.sdk 保留的弃用重置钩子兼容导出（正式夹具在 xadmin.testing）
DEPRECATED_RESET_EXPORTS = {
    "reset_capabilities",
    "reset_container",
    "reset_event_handlers",
    "reset_extension_points",
    "reset_permission_audit_hooks",
    "reset_plugin_manager",
    "reset_runtime_routes",
    "reset_sandbox_manager",
    "reset_storage_backend",
}


class TestSdkNamespace:
    def test_dunder_all_matches_common_plugin_sdk(self):
        assert set(sdk.__all__) == set(plugin_sdk.__all__) | DEPRECATED_RESET_EXPORTS
        assert len(sdk.__all__) == len(set(sdk.__all__))
        assert xadmin.sdk is sdk

    def test_every_export_is_same_object_as_common_plugin_sdk(self):
        for name in sdk.__all__:
            if name in DEPRECATED_RESET_EXPORTS:
                assert name not in plugin_sdk.__all__
                assert callable(getattr(sdk, name))
                continue
            assert getattr(sdk, name) is getattr(plugin_sdk, name), name

    def test_deprecated_reset_exports_warn_and_forward(self, monkeypatch):
        import warnings
        from importlib import import_module

        sources = {
            "reset_capabilities": "common.core.capability",
            "reset_container": "common.core.plugin.container",
            "reset_event_handlers": "common.core.events",
            "reset_extension_points": "common.core.plugin.extension_points",
            "reset_permission_audit_hooks": "common.core.plugin.permissions",
            "reset_plugin_manager": "common.core.plugin.lifecycle",
            "reset_runtime_routes": "common.core.plugin.routes",
            "reset_sandbox_manager": "common.core.plugin.sandbox",
            "reset_storage_backend": "common.core.plugin.storage",
        }
        sentinel = object()
        for name, module_path in sources.items():
            monkeypatch.setattr(import_module(module_path), name, lambda *args, **kwargs: sentinel)
            with pytest.warns(DeprecationWarning, match="xadmin.testing"):
                assert getattr(sdk, name)() is sentinel
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            assert sdk.PackageTranslator is plugin_sdk.PackageTranslator

    def test_unknown_name_raises_attribute_error(self):
        with pytest.raises(AttributeError):
            sdk.not_a_sdk_name  # noqa: B018 故意触发的属性访问

    def test_type_marker_shipped(self):
        assert (COMMON_PACKAGE_DIR / "xadmin" / "py.typed").is_file()

    def test_import_is_lazy_and_django_free(self):
        """仅 ``import xadmin.sdk`` 不应加载内核门面 / Django（首次访问才解析）。"""
        env = os.environ.copy()
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join([str(COMMON_PACKAGE_DIR), *([existing] if existing else [])])
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys, xadmin, xadmin.sdk, xadmin.testing; "
                    "assert 'common.plugin_sdk' not in sys.modules; "
                    "assert 'django' not in sys.modules; "
                    "print(len(xadmin.sdk.__all__))"
                ),
            ],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        assert int(result.stdout.strip()) == len(plugin_sdk.__all__) + len(DEPRECATED_RESET_EXPORTS)


VALID_MANIFEST = {
    "schemaVersion": 2,
    "id": "acme-demo",
    "name": "Acme Demo",
    "version": "0.1.0",
    "kind": "third-party",
    "host": ">=5,<6",
    "sdk": {"backend": ">=1,<2"},
    "backend": {"apps": ["acme_demo"]},
}


def _write_manifest(directory: Path, payload: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "xadmin.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return directory


class TestTestingHelpers:
    def test_assert_package_manifest_accepts_path_and_instance(self, tmp_path):
        directory = _write_manifest(tmp_path / "acme_demo", VALID_MANIFEST)

        from_path = assert_package_manifest(directory, host_version="5.1.0", sdk_backend_version="1")
        from_instance = assert_package_manifest(from_path, host_version="5.1.0", sdk_backend_version="1")

        assert from_instance is from_path
        assert from_path.id == "acme-demo"
        assert from_path.root == tmp_path / "acme_demo"

    def test_assert_package_manifest_reports_problem_codes(self, tmp_path):
        directory = _write_manifest(tmp_path / "acme_demo", {**VALID_MANIFEST, "host": ">=9,<10"})

        with pytest.raises(AssertionError) as excinfo:
            assert_package_manifest(directory, host_version="5.1.0", sdk_backend_version="1")

        message = str(excinfo.value)
        assert "XADM-PKG-206" in message
        assert "acme-demo" in message

    def test_assert_package_manifest_rejects_bad_identity(self, tmp_path):
        directory = _write_manifest(tmp_path / "bad", {**VALID_MANIFEST, "id": "Bad Id"})

        with pytest.raises(AssertionError) as excinfo:
            assert_package_manifest(directory)

        assert "XADM-PKG-103" in str(excinfo.value)

    def test_build_test_registry_returns_records(self, tmp_path):
        first = _write_manifest(tmp_path / "acme_demo", VALID_MANIFEST)
        second = _write_manifest(
            tmp_path / "other_demo",
            {**VALID_MANIFEST, "id": "other-demo", "name": "Other", "backend": {"apps": ["other_demo"]}},
        )

        records = build_test_registry([first, second], source="unit", registered=False)

        assert [record.manifest.id for record in records] == ["acme-demo", "other-demo"]
        assert all(record.source == "unit" and record.registered is False for record in records)
        assert all(record.entry == record.manifest.id for record in records)

    def test_assert_package_registry_passes_and_returns_records(self, tmp_path):
        first = _write_manifest(tmp_path / "acme_demo", VALID_MANIFEST)
        second = _write_manifest(
            tmp_path / "other_demo",
            {**VALID_MANIFEST, "id": "other-demo", "name": "Other", "backend": {"apps": ["other_demo"]}},
        )

        records = assert_package_registry([first, second], host_version="5.1.0", sdk_backend_version="1")

        assert len(records) == 2

    def test_assert_package_registry_reports_duplicate_ids(self, tmp_path):
        first = _write_manifest(tmp_path / "one", VALID_MANIFEST)
        second = _write_manifest(
            tmp_path / "two",
            {**VALID_MANIFEST, "backend": {"apps": ["acme_demo"]}},
        )

        with pytest.raises(AssertionError) as excinfo:
            assert_package_registry([first, second])

        assert "XADM-PKG-201" in str(excinfo.value)

    def test_assert_package_registry_reports_missing_requires(self, tmp_path):
        directory = _write_manifest(
            tmp_path / "acme_demo",
            {**VALID_MANIFEST, "requires": ["ghost-pkg>=1"]},
        )

        with pytest.raises(AssertionError) as excinfo:
            assert_package_registry([directory])

        assert "XADM-PKG-203" in str(excinfo.value)
        assert "ghost-pkg" in str(excinfo.value)
