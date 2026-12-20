# -*- coding: utf-8 -*-
"""runtime 插件 JSON 存储（common.core.plugin.storage）单元测试。

覆盖：内存后端的读写 / 分页 / 删除 / 清空、权限校验、JSON 与标识符校验、
幂等种子（含 overwrite 与自定义 key_field）、按包隔离、清理后数据保留与深拷贝隔离。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from common.core.package import PackageManifest, RuntimeDeclaration, RuntimeSeedDeclaration, SandboxDeclaration
from common.core.plugin.context import create_plugin_context
from common.core.plugin.permissions import DATA_READ, DATA_WRITE, PluginPermissionError
from common.core.plugin.storage import (
    InMemoryStorageBackend,
    PluginStorage,
    StorageBackend,
    get_storage_backend,
    load_declared_seeds,
    register_storage_backend,
    reset_storage_backend,
)


@pytest.fixture(autouse=True)
def _isolated_storage():
    reset_storage_backend()
    yield
    reset_storage_backend()


def _manifest(package_id="acme_storage", *, permissions=()):
    return PackageManifest(
        id=package_id,
        name="Acme Storage",
        version="1.0.0",
        kind="third-party",
        permissions=tuple(permissions),
        sandbox=SandboxDeclaration(),
        root=Path(),
    )


def _context(package_id="acme_storage", *, permissions=(DATA_READ, DATA_WRITE)):
    return create_plugin_context(_manifest(package_id, permissions=permissions))


class TestStorageBasics:
    def test_set_get_list_delete_clear(self):
        context = _context()
        storage = context.storage
        storage.set("items", "b", {"name": "B"})
        storage.set("items", "a", {"name": "A"})

        assert storage.get("items", "a") == {"name": "A"}
        assert storage.list("items") == [
            {"key": "a", "data": {"name": "A"}},
            {"key": "b", "data": {"name": "B"}},
        ]
        assert storage.delete("items", "a") is True
        assert storage.delete("items", "a") is False
        assert storage.get("items", "a") is None
        assert storage.clear("items") == 1
        assert storage.list("items") == []
        assert storage.clear("items") == 0
        context.cleanup()

    def test_get_missing_returns_default(self):
        context = _context()
        assert context.storage.get("items", "missing") is None
        assert context.storage.get("items", "missing", {"fallback": True}) == {"fallback": True}
        context.cleanup()

    def test_list_pagination(self):
        context = _context()
        for key in ("c", "a", "d", "b"):
            context.storage.set("items", key, {"value": key})

        page = context.storage.list("items", limit=2, offset=1)
        assert [item["key"] for item in page] == ["b", "c"]
        assert [item["data"]["value"] for item in page] == ["b", "c"]
        assert context.storage.list("items", limit=0) == []
        context.cleanup()

    def test_context_storage_property_cached(self):
        context = _context()
        assert context.storage is context.storage
        assert isinstance(context.storage, PluginStorage)
        assert isinstance(context.storage.backend, InMemoryStorageBackend)
        context.cleanup()


class TestStoragePermissions:
    def test_requires_declared_permissions(self):
        context = _context(permissions=())
        calls = [
            lambda: context.storage.get("items", "a"),
            lambda: context.storage.list("items"),
            lambda: context.storage.set("items", "a", {"value": 1}),
            lambda: context.storage.delete("items", "a"),
            lambda: context.storage.clear("items"),
            lambda: context.storage.seed("items", [{"key": "a", "value": 1}]),
        ]
        for call in calls:
            with pytest.raises(PluginPermissionError) as excinfo:
                call()
            assert excinfo.value.code == "XADM-PKG-410"
        context.cleanup()

    def test_read_only_can_read_but_not_write(self):
        context = _context(permissions=(DATA_READ,))
        writer = _context()
        writer.storage.set("items", "a", {"value": 1})

        assert context.storage.get("items", "a") == {"value": 1}
        assert len(context.storage.list("items")) == 1
        with pytest.raises(PluginPermissionError):
            context.storage.set("items", "b", {"value": 2})
        with pytest.raises(PluginPermissionError):
            context.storage.delete("items", "a")
        with pytest.raises(PluginPermissionError):
            context.storage.clear("items")
        with pytest.raises(PluginPermissionError):
            context.storage.seed("items", [{"key": "c", "value": 3}])

        context.cleanup()
        writer.cleanup()


class TestStorageValidation:
    def test_rejects_non_json_data(self):
        context = _context()
        with pytest.raises(ValueError, match="JSON"):
            context.storage.set("items", "a", {"bad": object()})
        assert context.storage.get("items", "a") is None
        context.cleanup()

    def test_rejects_non_dict_data(self):
        context = _context()
        for bad in ("text", [1, 2], 3, None):
            with pytest.raises(ValueError):
                context.storage.set("items", "a", bad)  # type: ignore[arg-type]
        context.cleanup()

    def test_rejects_invalid_collection_and_key(self):
        context = _context()
        for bad_collection in ("", "   ", "c" * 129, 123):
            with pytest.raises(ValueError):
                context.storage.set(bad_collection, "a", {"v": 1})  # type: ignore[arg-type]
        for bad_key in ("", "   ", "k" * 256, 123):
            with pytest.raises(ValueError):
                context.storage.set("items", bad_key, {"v": 1})  # type: ignore[arg-type]
        context.cleanup()

    def test_accepts_max_length_identifiers(self):
        context = _context()
        collection = "c" * 128
        key = "k" * 255
        context.storage.set(collection, key, {"v": 1})
        assert context.storage.get(collection, key) == {"v": 1}
        context.cleanup()

    def test_rejects_invalid_pagination(self):
        context = _context()
        for kwargs in ({"limit": -1}, {"offset": -1}, {"limit": True}, {"offset": 1.5}):
            with pytest.raises(ValueError):
                context.storage.list("items", **kwargs)  # type: ignore[arg-type]
        context.cleanup()


class TestStorageSeed:
    def test_seed_is_idempotent_and_overwrite_updates(self):
        context = _context()
        items = [
            {"key": "a", "name": "A"},
            {"key": "b", "name": "B"},
        ]
        assert context.storage.seed("statuses", items) == 2
        assert context.storage.get("statuses", "a") == {"key": "a", "name": "A"}

        updated = [
            {"key": "a", "name": "A2"},
            {"key": "c", "name": "C"},
        ]
        assert context.storage.seed("statuses", updated) == 1
        assert context.storage.get("statuses", "a") == {"key": "a", "name": "A"}
        assert context.storage.get("statuses", "c") == {"key": "c", "name": "C"}

        assert context.storage.seed("statuses", updated, overwrite=True) == 2
        assert context.storage.get("statuses", "a") == {"key": "a", "name": "A2"}
        assert len(context.storage.list("statuses")) == 3
        context.cleanup()

    def test_seed_custom_key_field(self):
        context = _context()
        items = [{"code": "open", "label": "Open"}, {"code": "closed", "label": "Closed"}]
        assert context.storage.seed("statuses", items, key_field="code") == 2
        assert context.storage.get("statuses", "open") == {"code": "open", "label": "Open"}
        assert context.storage.seed("statuses", items, key_field="code") == 0
        context.cleanup()

    def test_seed_validation_errors(self):
        context = _context()
        with pytest.raises(ValueError, match="key_field"):
            context.storage.seed("statuses", [{"key": "a"}], key_field="")
        with pytest.raises(ValueError, match="缺少键字段"):
            context.storage.seed("statuses", [{"name": "A"}])
        with pytest.raises(ValueError):
            context.storage.seed("statuses", ["not-a-dict"])  # type: ignore[list-item]
        with pytest.raises(ValueError):
            context.storage.seed("statuses", "abc")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            context.storage.seed("statuses", {"key": "a"})  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="JSON"):
            context.storage.seed("statuses", [{"key": "a", "bad": object()}])
        with pytest.raises(ValueError):
            context.storage.seed("statuses", [{"key": ""}])
        assert context.storage.list("statuses") == []
        context.cleanup()

    def test_seed_empty_items(self):
        context = _context()
        assert context.storage.seed("statuses", []) == 0
        context.cleanup()


class TestStorageIsolation:
    def test_data_isolated_by_package_id(self):
        first = _context(package_id="acme_one")
        second = _context(package_id="acme_two")
        first.storage.set("items", "shared", {"owner": "one"})
        second.storage.set("items", "shared", {"owner": "two"})

        assert first.storage.get("items", "shared") == {"owner": "one"}
        assert second.storage.get("items", "shared") == {"owner": "two"}
        assert first.storage.clear("items") == 1
        assert second.storage.get("items", "shared") == {"owner": "two"}

        first.cleanup()
        second.cleanup()

    def test_cleanup_keeps_data(self):
        context = _context(package_id="acme_persist")
        context.storage.set("items", "a", {"value": 1})
        context.cleanup()

        revived = _context(package_id="acme_persist")
        assert revived.storage.get("items", "a") == {"value": 1}
        revived.cleanup()

    def test_deep_copy_isolation(self):
        context = _context()
        payload = {"nested": {"count": 1}, "tags": ["a"]}
        context.storage.set("items", "a", payload)
        payload["nested"]["count"] = 2
        payload["tags"].append("b")

        fetched = context.storage.get("items", "a")
        assert fetched == {"nested": {"count": 1}, "tags": ["a"]}
        fetched["nested"]["count"] = 99
        assert context.storage.get("items", "a") == {"nested": {"count": 1}, "tags": ["a"]}

        listed = context.storage.list("items")
        listed[0]["data"]["nested"]["count"] = 77
        assert context.storage.get("items", "a") == {"nested": {"count": 1}, "tags": ["a"]}
        context.cleanup()


class TestStorageBackendRegistry:
    def test_default_backend_is_in_memory(self):
        backend = get_storage_backend()
        assert isinstance(backend, InMemoryStorageBackend)
        assert get_storage_backend() is backend

    def test_register_and_reset(self):
        custom = InMemoryStorageBackend()
        assert register_storage_backend(custom) is custom
        assert get_storage_backend() is custom

        reset_storage_backend()
        fresh = get_storage_backend()
        assert isinstance(fresh, InMemoryStorageBackend)
        assert fresh is not custom

    def test_register_rejects_non_backend(self):
        with pytest.raises(TypeError):
            register_storage_backend(object())  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            register_storage_backend(StorageBackend)  # type: ignore[arg-type]

    def test_storage_without_explicit_backend_follows_process_default(self):
        """未显式注入后端的实例每次操作解析进程级默认后端：后注册的后端对已创建实例生效（PM-60）."""

        context = _context()
        storage = context.storage
        assert isinstance(storage.backend, InMemoryStorageBackend)
        storage.set("items", "before", {"phase": "kernel-default"})

        registered_later = InMemoryStorageBackend()  # 模拟宿主在上下文创建之后才注册的持久化后端
        register_storage_backend(registered_later)

        assert storage.backend is registered_later
        storage.set("items", "after", {"phase": "registered"})
        assert registered_later.get("acme_storage", "items", "after") == {"phase": "registered"}
        assert registered_later.get("acme_storage", "items", "before") is None
        assert storage.get("items", "before") is None, "换了后端后读的是新后端，而不是创建时抓到的旧实例"
        context.cleanup()

    def test_explicit_backend_is_never_rebound(self):
        explicit = InMemoryStorageBackend()
        storage = PluginStorage("acme_storage", backend=explicit)

        register_storage_backend(InMemoryStorageBackend())
        storage.set("items", "a", {"v": 1})

        assert storage.backend is explicit
        assert explicit.get("acme_storage", "items", "a") == {"v": 1}

    def test_declared_seeds_use_backend_registered_after_context_creation(self, tmp_path):
        """带声明式种子的插件在回调前经 ``context.storage.backend`` 灌种子：后注册的后端必须生效。"""

        context = _context("acme_storage")
        (tmp_path / "items.json").write_text('[{"key": "a", "name": "A"}]', encoding="utf-8")
        manifest = PackageManifest(
            id="acme_storage",
            name="Acme Storage",
            version="1.0.0",
            kind="third-party",
            runtime=RuntimeDeclaration(seeds=(RuntimeSeedDeclaration(collection="items", file="items.json"),)),
            root=tmp_path,
        )
        registered_later = InMemoryStorageBackend()
        register_storage_backend(registered_later)

        written = load_declared_seeds("acme_storage", manifest, tmp_path, backend=context.storage.backend)

        assert written == 1
        assert registered_later.get("acme_storage", "items", "a") == {"key": "a", "name": "A"}
        context.cleanup()
