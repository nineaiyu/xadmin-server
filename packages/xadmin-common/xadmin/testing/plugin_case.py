# -*- coding: utf-8 -*-
"""二开插件测试基类（``xadmin.testing.PluginTestCase``）。

继承 Django ``TestCase``，默认 ``databases = set()``（不触发数据库，清单 / 注册表夹具可在无库
环境运行）；需要数据库用例的子类显式覆盖 ``databases = {"default"}`` 并自行准备宿主业务夹具
（内核不依赖宿主业务 app，不提供用户 / 权限工厂）。类属性 ``plugin_manifest`` 支持
``xadmin.json`` 路径、``PackageManifest`` 或 dict（dict 会物化到临时目录用于清单校验）。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, ClassVar

from django.test import TestCase

from . import assert_package_manifest, assert_package_registry, build_test_registry


class PluginTestCase(TestCase):
    """插件清单 / 临时注册表测试基类（零业务 app 依赖）。"""

    databases: ClassVar[set[str]] = set()
    #: 插件清单：路径 / PackageManifest / dict（dict 物化到临时目录）
    plugin_manifest: ClassVar[Any] = None
    #: 清单校验版本参数（空串=跳过版本区间比对，与内核同口径）
    host_version: ClassVar[str] = ""
    sdk_backend_version: ClassVar[str] = ""

    def _manifest_target(self) -> Any:
        manifest = self.plugin_manifest
        if manifest is None:
            raise AssertionError("PluginTestCase 需要声明类属性 plugin_manifest（路径 / 清单 / dict）")
        if isinstance(manifest, dict):
            directory = tempfile.TemporaryDirectory(prefix="xadmin-plugin-test-")
            self.addCleanup(directory.cleanup)
            target = Path(directory.name) / "xadmin.json"
            target.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            return target
        return manifest

    def load_plugin_manifest(self, **versions: str) -> Any:
        """按类属性清单执行内核清单校验并返回 ``PackageManifest``（失败抛断言）。"""

        host = versions.get("host_version", self.host_version)
        sdk = versions.get("sdk_backend_version", self.sdk_backend_version)
        return assert_package_manifest(self._manifest_target(), host_version=host, sdk_backend_version=sdk)

    def build_plugin_registry(self, manifests: Any = None, **versions: str) -> list[Any]:
        """组装并校验临时注册表（缺省只含自身清单）。"""

        entries = list(manifests) if manifests is not None else [self.load_plugin_manifest()]
        host = versions.get("host_version", self.host_version)
        sdk = versions.get("sdk_backend_version", self.sdk_backend_version)
        records = build_test_registry(entries)
        assert_package_registry(records, host_version=host, sdk_backend_version=sdk)
        return list(records)

    def reset_kernel_state(self) -> None:
        """清理内核进程级注册状态（能力 / 容器 / 事件 / 扩展点 / 管理器等）。"""

        from importlib import import_module

        for module_path, names in (
            ("common.core.capability", ("reset_capabilities",)),
            ("common.core.plugin.container", ("reset_container",)),
            ("common.core.events", ("reset_event_handlers",)),
            ("common.core.plugin.extension_points", ("reset_extension_points",)),
            ("common.core.plugin.permissions", ("reset_permission_audit_hooks",)),
            ("common.core.plugin.lifecycle", ("reset_plugin_manager",)),
            ("common.core.plugin.routes", ("reset_runtime_routes",)),
            ("common.core.plugin.sandbox", ("reset_sandbox_manager",)),
            ("common.core.plugin.storage", ("reset_storage_backend",)),
        ):
            module = import_module(module_path)
            for name in names:
                getattr(module, name)()
