# -*- coding: utf-8 -*-
"""runtime 插件声明式种子（``runtime.seeds``）与按包存储清理单元测试。

覆盖：清单种子灌入（内存后端）、幂等 / overwrite / 自定义 keyField / 重复集合顺序、
缺文件 / 坏 JSON / 结构非法 / 越界路径失败、生命周期加载 / 启用前灌入与失败置 failed、
``StorageBackend.clear_package`` / ``count_package``（内存后端）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from common.core.capability import reset_capabilities
from common.core.events import reset_event_handlers
from common.core.package import PackageManifest, RuntimeDeclaration, RuntimeSeedDeclaration
from common.core.plugin.container import reset_container
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import (
    PluginLoadError,
    PluginRuntimeManager,
    PluginState,
    reset_plugin_manager,
)
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from common.core.plugin.storage import (
    InMemoryStorageBackend,
    get_storage_backend,
    load_declared_seeds,
    reset_storage_backend,
)
from tests.unit.common.plugin._runtime_plugin_fixtures import (
    events_for,
    records_for,
    reset_recorded,
    write_plugin,
)

PACKAGE_ID = "acme_seed"


def _drop_runtime_modules() -> None:
    for name in [item for item in list(sys.modules) if item.startswith("_xadmin_runtime_plugin_")]:
        sys.modules.pop(name, None)


@pytest.fixture(autouse=True)
def _clean_globals():
    def _clean() -> None:
        _drop_runtime_modules()
        reset_recorded()
        reset_container()
        reset_extension_points()
        reset_event_handlers()
        reset_capabilities()
        reset_permission_audit_hooks()
        reset_sandbox_manager()
        reset_plugin_manager()
        reset_storage_backend()

    _clean()
    yield
    _clean()


def _write_seed(root: Path, relative: str, payload) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _manifest(root: Path, *seeds: RuntimeSeedDeclaration, package_id: str = PACKAGE_ID) -> PackageManifest:
    return PackageManifest(
        id=package_id,
        name="Acme Seed",
        version="1.0.0",
        kind="third-party",
        runtime=RuntimeDeclaration(seeds=tuple(seeds)),
        root=root,
    )


SEED_PLUGIN_SOURCE = """
from tests.unit.common.plugin._runtime_plugin_fixtures import record_event

def on_load(ctx):
    record_event(ctx.package_id, 'on_load_seed', items=ctx.storage.list('items'))

def register(ctx):
    record_event(ctx.package_id, 'register_seed', first=ctx.storage.get('items', 'a'))
"""


def _write_seeded_plugin(
    root: Path,
    *,
    seeds: list[dict],
    files: dict[str, object],
    package_id: str = PACKAGE_ID,
) -> Path:
    plugin_root = write_plugin(
        root,
        package_id,
        source=SEED_PLUGIN_SOURCE,
        permissions=("data.read",),
        extra={"runtime": {"seeds": seeds}},
    )
    for relative, payload in files.items():
        _write_seed(plugin_root, relative, payload)
    return plugin_root


class TestLoadDeclaredSeeds:
    def test_loads_items_and_is_idempotent(self, tmp_path):
        _write_seed(tmp_path, "seeds/items.json", [{"key": "a", "name": "A"}, {"key": "b", "name": "B"}])
        manifest = _manifest(tmp_path, RuntimeSeedDeclaration(collection="items", file="seeds/items.json"))

        assert load_declared_seeds(PACKAGE_ID, manifest, tmp_path) == 2
        assert get_storage_backend().get(PACKAGE_ID, "items", "a") == {"key": "a", "name": "A"}
        assert load_declared_seeds(PACKAGE_ID, manifest, tmp_path) == 0
        assert len(get_storage_backend().list(PACKAGE_ID, "items")) == 2

    def test_custom_key_field_and_overwrite(self, tmp_path):
        _write_seed(tmp_path, "seeds/statuses.json", [{"code": "open", "label": "Open"}])
        seed = RuntimeSeedDeclaration(collection="statuses", file="seeds/statuses.json", key_field="code")
        manifest = _manifest(tmp_path, seed)
        backend = InMemoryStorageBackend()
        assert load_declared_seeds(PACKAGE_ID, manifest, tmp_path, backend=backend) == 1
        assert backend.get(PACKAGE_ID, "statuses", "open") == {"code": "open", "label": "Open"}

        _write_seed(tmp_path, "seeds/statuses.json", [{"code": "open", "label": "Opened"}])
        assert load_declared_seeds(PACKAGE_ID, manifest, tmp_path, backend=backend) == 0
        assert backend.get(PACKAGE_ID, "statuses", "open")["label"] == "Open"

        override = RuntimeSeedDeclaration(
            collection="statuses",
            file="seeds/statuses.json",
            key_field="code",
            overwrite=True,
        )
        assert load_declared_seeds(PACKAGE_ID, _manifest(tmp_path, override), tmp_path, backend=backend) == 1
        assert backend.get(PACKAGE_ID, "statuses", "open")["label"] == "Opened"

    def test_duplicate_collection_runs_in_declaration_order(self, tmp_path):
        _write_seed(tmp_path, "seeds/first.json", [{"key": "a", "v": 1}])
        _write_seed(tmp_path, "seeds/second.json", [{"key": "a", "v": 2}, {"key": "b", "v": 3}])
        manifest = _manifest(
            tmp_path,
            RuntimeSeedDeclaration(collection="items", file="seeds/first.json"),
            RuntimeSeedDeclaration(collection="items", file="seeds/second.json"),
        )

        assert load_declared_seeds(PACKAGE_ID, manifest, tmp_path) == 2
        assert get_storage_backend().get(PACKAGE_ID, "items", "a") == {"key": "a", "v": 1}
        assert get_storage_backend().get(PACKAGE_ID, "items", "b") == {"key": "b", "v": 3}

    def test_empty_array_and_no_seeds_return_zero(self, tmp_path):
        _write_seed(tmp_path, "seeds/empty.json", [])
        manifest = _manifest(tmp_path, RuntimeSeedDeclaration(collection="items", file="seeds/empty.json"))
        assert load_declared_seeds(PACKAGE_ID, manifest, tmp_path) == 0

        plain = PackageManifest(id=PACKAGE_ID, name="Plain", version="1.0.0", root=tmp_path)
        assert load_declared_seeds(PACKAGE_ID, plain, tmp_path) == 0

    @pytest.mark.parametrize(
        ("payload", "message"),
        [
            ("{not-json", "不是合法 JSON"),
            ({"key": "a"}, "必须是 JSON 对象数组"),
            (["not-a-dict"], "必须是 JSON 对象"),
            ([{"name": "missing-key"}], "缺少键字段"),
            ([{"key": ""}], "key"),
        ],
    )
    def test_invalid_seed_file_raises_value_error(self, tmp_path, payload, message):
        _write_seed(tmp_path, "seeds/items.json", payload)
        manifest = _manifest(tmp_path, RuntimeSeedDeclaration(collection="items", file="seeds/items.json"))

        with pytest.raises(ValueError, match=message) as exc_info:
            load_declared_seeds(PACKAGE_ID, manifest, tmp_path)

        assert PACKAGE_ID in str(exc_info.value)
        assert "seeds/items.json" in str(exc_info.value)

    def test_missing_file_and_traversal_rejected(self, tmp_path):
        missing = _manifest(tmp_path, RuntimeSeedDeclaration(collection="items", file="seeds/absent.json"))
        with pytest.raises(ValueError, match="不存在") as exc_info:
            load_declared_seeds(PACKAGE_ID, missing, tmp_path)
        assert PACKAGE_ID in str(exc_info.value) and "seeds/absent.json" in str(exc_info.value)

        _write_seed(tmp_path, "outside.json", [{"key": "a"}])
        plugin_root = tmp_path / "plugin"
        plugin_root.mkdir()
        escape = _manifest(plugin_root, RuntimeSeedDeclaration(collection="items", file="../outside.json"))
        with pytest.raises(ValueError, match="不得包含"):
            load_declared_seeds(PACKAGE_ID, escape, plugin_root)

    def test_invalid_collection_and_missing_root_rejected(self, tmp_path):
        _write_seed(tmp_path, "seeds/items.json", [{"key": "a"}])
        bad_collection = _manifest(tmp_path, RuntimeSeedDeclaration(collection="c" * 129, file="seeds/items.json"))
        with pytest.raises(ValueError, match="collection") as exc_info:
            load_declared_seeds(PACKAGE_ID, bad_collection, tmp_path)
        assert PACKAGE_ID in str(exc_info.value)

        no_root = _manifest(Path(), RuntimeSeedDeclaration(collection="items", file="seeds/items.json"))
        with pytest.raises(ValueError, match="根目录"):
            load_declared_seeds(PACKAGE_ID, no_root, Path())


class TestLifecycleSeedIntegration:
    def test_seeds_ready_before_plugin_callbacks(self, tmp_path):
        plugin_root = _write_seeded_plugin(
            tmp_path / "runtime",
            seeds=[{"collection": "items", "file": "seeds/items.json"}],
            files={"seeds/items.json": [{"key": "a", "name": "A"}]},
        )
        manager = PluginRuntimeManager()
        manager.register(plugin_root)
        manager.load(PACKAGE_ID)

        on_load = records_for(PACKAGE_ID, "on_load_seed")
        assert on_load and [item["key"] for item in on_load[0]["items"]] == ["a"]
        assert get_storage_backend().get(PACKAGE_ID, "items", "a") == {"key": "a", "name": "A"}

        manager.enable(PACKAGE_ID)
        register = records_for(PACKAGE_ID, "register_seed")
        assert register and register[0]["first"] == {"key": "a", "name": "A"}
        assert events_for(PACKAGE_ID)[:2] == ["on_load_seed", "register_seed"]

    def test_repeated_enable_is_idempotent(self, tmp_path):
        plugin_root = _write_seeded_plugin(
            tmp_path / "runtime",
            seeds=[{"collection": "items", "file": "seeds/items.json"}],
            files={"seeds/items.json": [{"key": "a", "name": "A"}]},
        )
        manager = PluginRuntimeManager()
        manager.register(plugin_root)
        manager.enable(PACKAGE_ID)
        manager.disable(PACKAGE_ID)
        manager.enable(PACKAGE_ID)
        assert len(get_storage_backend().list(PACKAGE_ID, "items")) == 1
        assert manager.get(PACKAGE_ID).state is PluginState.ENABLED

    def test_seed_failure_marks_plugin_failed(self, tmp_path):
        plugin_root = _write_seeded_plugin(
            tmp_path / "runtime",
            seeds=[{"collection": "items", "file": "seeds/absent.json"}],
            files={},
        )
        manager = PluginRuntimeManager()
        manager.register(plugin_root)

        with pytest.raises(PluginLoadError) as exc_info:
            manager.load(PACKAGE_ID)

        assert "seeds/absent.json" in str(exc_info.value)
        status = manager.get(PACKAGE_ID)
        assert status.state is PluginState.FAILED
        assert "seeds/absent.json" in status.last_error


class TestMemoryBackendPackageCleanup:
    def test_count_and_clear_package_scopes(self):
        backend = InMemoryStorageBackend()
        backend.set("acme_one", "items", "a", {"v": 1})
        backend.set("acme_one", "other", "b", {"v": 2})
        backend.set("acme_two", "items", "a", {"v": 3})

        assert backend.count_package("acme_one") == 2
        assert backend.count_package("acme_one", "items") == 1
        assert backend.count_package("missing") == 0
        assert backend.clear_package("acme_one", "items") == 1
        assert backend.count_package("acme_one") == 1
        assert backend.count_package("acme_one", "other") == 1
        assert backend.clear_package("acme_one") == 1
        assert backend.count_package("acme_one") == 0
        assert backend.clear_package("acme_one") == 0
        assert backend.count_package("acme_two") == 1

    def test_rejects_invalid_collection(self):
        backend = InMemoryStorageBackend()
        for bad in ("", "   ", "c" * 129):
            with pytest.raises(ValueError):
                backend.count_package("acme_one", bad)
            with pytest.raises(ValueError):
                backend.clear_package("acme_one", bad)
