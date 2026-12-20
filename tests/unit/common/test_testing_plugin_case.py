# -*- coding: utf-8 -*-
"""``xadmin.testing.PluginTestCase`` 守护：清单 / 注册表夹具与 DB 边界。"""

import json
import tempfile
from pathlib import Path

import pytest
from xadmin.testing import PluginTestCase

MINIMAL_MANIFEST = {"schemaVersion": 2, "id": "acme", "name": "Acme", "version": "0.1.0"}


class TestPluginTestCaseSupport(PluginTestCase):
    plugin_manifest = MINIMAL_MANIFEST

    def test_dict_manifest_materialized_and_registry_fixture(self):
        assert self.databases == set()
        manifest = self.load_plugin_manifest()
        assert (manifest.id, manifest.frontend.package) == ("acme", "")
        records = self.build_plugin_registry()
        assert [record.manifest.id for record in records] == ["acme"]

    def test_path_manifest_and_invalid_manifest_raises(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "xadmin.json"
            path.write_text(json.dumps(MINIMAL_MANIFEST), encoding="utf-8")
            self.plugin_manifest = path
            assert self.load_plugin_manifest().id == "acme"
        self.plugin_manifest = {"schemaVersion": 1, "id": "acme", "name": "Acme", "version": "0.1.0"}
        with pytest.raises(AssertionError):
            self.load_plugin_manifest()

    def test_missing_manifest_and_reset_helper(self):
        self.plugin_manifest = None
        with pytest.raises(AssertionError):
            self.load_plugin_manifest()
        assert callable(self.reset_kernel_state)
