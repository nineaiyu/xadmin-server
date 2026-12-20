# -*- coding: utf-8 -*-
"""runtime 插件 JSON 存储的 Django ORM 后端单元测试。

覆盖：后端注册幂等与失败降级、记录 CRUD / 分页 / 覆盖写、种子幂等与批内重复键、
权限与 JSON 校验、按包 / 集合隔离、上下文清理后数据仍持久化。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from common.core.package import (
    PackageManifest,
    RuntimeDeclaration,
    RuntimeSeedDeclaration,
    SandboxDeclaration,
)
from common.core.plugin.context import create_plugin_context
from common.core.plugin.permissions import DATA_READ, DATA_WRITE, PluginPermissionError
from common.core.plugin.storage import (
    InMemoryStorageBackend,
    get_storage_backend,
    load_declared_seeds,
    reset_storage_backend,
)
from devtools.models import RuntimePluginRecord
from devtools.services import plugin_runtime_storage as storage_service
from devtools.services.plugin_runtime_storage import (
    DjangoPluginStorageBackend,
    register_django_storage_backend,
)
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)


@pytest.fixture(autouse=True)
def _restore_backend():
    reset_storage_backend()
    yield
    reset_storage_backend()


def _context(package_id="acme_orm", *, permissions=(DATA_READ, DATA_WRITE)):
    manifest = PackageManifest(
        id=package_id,
        name="Acme ORM",
        version="1.0.0",
        kind="third-party",
        permissions=tuple(permissions),
        sandbox=SandboxDeclaration(),
        root=Path(),
    )
    return create_plugin_context(manifest)


@pytest.mark.django_db
class TestDjangoStorageRegistration:
    def test_register_is_idempotent(self):
        assert register_django_storage_backend() is True
        first = get_storage_backend()
        assert isinstance(first, DjangoPluginStorageBackend)
        assert register_django_storage_backend() is True
        assert get_storage_backend() is first

    def test_register_failure_returns_false(self, monkeypatch):
        monkeypatch.setattr(storage_service, "get_storage_backend", lambda: InMemoryStorageBackend())

        def boom(backend):
            raise RuntimeError("db not ready")

        monkeypatch.setattr(storage_service, "register_storage_backend", boom)
        assert register_django_storage_backend() is False

    def test_ready_fails_fast_when_strict_and_registration_fails(self, monkeypatch):
        from django.apps import apps as django_apps
        from django.core.exceptions import ImproperlyConfigured

        from devtools.services import plugin_runtime_startup, plugin_trust_policy

        monkeypatch.setattr(plugin_runtime_startup, "maybe_start_runtime_watch", lambda *args, **kwargs: None)
        monkeypatch.setattr(storage_service, "register_django_storage_backend", lambda: False)
        monkeypatch.setattr(plugin_trust_policy, "runtime_strict_security_enabled", lambda: True)
        config = django_apps.get_app_config("devtools")
        with pytest.raises(ImproperlyConfigured, match="持久化存储后端"):
            config.ready()

    def test_ready_allows_memory_backend_in_non_strict_mode(self, monkeypatch):
        from django.apps import apps as django_apps

        from devtools.services import plugin_runtime_startup, plugin_trust_policy

        monkeypatch.setattr(plugin_runtime_startup, "maybe_start_runtime_watch", lambda *args, **kwargs: None)
        monkeypatch.setattr(plugin_runtime_startup, "process_role", lambda *args, **kwargs: "test")
        monkeypatch.setattr(storage_service, "register_django_storage_backend", lambda: False)
        monkeypatch.setattr(plugin_trust_policy, "runtime_strict_security_enabled", lambda: False)
        config = django_apps.get_app_config("devtools")
        config.ready()  # 非严格模式不阻断启动


_STARTUP_STORAGE_SOURCE = (
    "def register(ctx):\n"
    "    ctx.storage.set('boot', 'register', {'phase': 'register'})\n"
    "\n"
    "def on_enable(ctx):\n"
    "    ctx.storage.set('boot', 'on_enable', {'phase': 'on_enable'})\n"
)


@pytest.mark.django_db(transaction=True)
class TestStartupWiringOrder:
    def test_ready_wires_storage_backend_before_startup_sync_loads_enabled_plugins(self, tmp_path, monkeypatch):
        """PM-60：按 ``ready()`` 的真实顺序启动，初始 sync 期间经 ``ctx.storage`` 写入的记录必须落库.

        进程启动时就已启用的插件在 ``maybe_start_runtime_watch()`` 的首次 ``sync()`` 里被加载并执行
        回调；持久化存储后端必须在此之前注册，否则这些写入落在内核默认的内存后端里。
        """

        from django.apps import apps as django_apps

        from devtools.services import plugin_runtime_startup
        from devtools.services.plugin_runtime_store import write_state

        reset_storage_backend()  # 进程刚启动：内核默认仍是进程内存后端
        write_plugin(tmp_path, "acme_boot", permissions=("data.write",), source=_STARTUP_STORAGE_SOURCE)
        write_state(tmp_path, ["acme_boot"])  # 进程启动时就已启用
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "1")
        monkeypatch.setenv(plugin_runtime_startup.PROCESS_ROLE_ENV, "web")
        monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)
        try:
            django_apps.get_app_config("devtools").ready()

            host = plugin_runtime_startup._HOST
            assert host is not None and host.manager.get("acme_boot").state.name == "ENABLED"
            rows = {
                (row.collection, row.record_key) for row in RuntimePluginRecord.objects.filter(package_id="acme_boot")
            }
            assert rows == {("boot", "register"), ("boot", "on_enable")}
        finally:
            plugin_runtime_startup.reset_runtime_host()

    def test_startup_lifecycle_events_reach_outbox_registered_before_sync(self, tmp_path, monkeypatch):
        """出箱 sink 先于初始 ``sync()`` 登记：启动期加载插件触发的生命周期事件必须入箱."""

        from django.apps import apps as django_apps

        from common.core.events import list_event_outboxes
        from devtools.models import DomainEventOutbox
        from devtools.services import event_outbox, plugin_runtime_startup
        from devtools.services.plugin_runtime_store import write_state

        reset_storage_backend()
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, "1")
        for sink in list_event_outboxes():
            from common.core.events import unregister_event_outbox

            unregister_event_outbox(sink)
        write_plugin(tmp_path, "acme_boot_evt", source=plugin_source("boot"))
        write_state(tmp_path, ["acme_boot_evt"])
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setenv("XADMIN_PLUGIN_RUNTIME_WATCH", "1")
        monkeypatch.setenv(plugin_runtime_startup.PROCESS_ROLE_ENV, "web")
        monkeypatch.setattr(plugin_runtime_startup, "_running_under_pytest", lambda: False)
        try:
            django_apps.get_app_config("devtools").ready()

            names = set(DomainEventOutbox.objects.filter(name="core.plugin.lifecycle").values_list("source", flat=True))
            assert names == {"xadmin"}
        finally:
            plugin_runtime_startup.reset_runtime_host()


@pytest.mark.django_db
class TestDjangoStorageCrud:
    def test_set_get_list_delete_clear(self):
        assert register_django_storage_backend() is True
        context = _context()
        storage = context.storage
        storage.set("items", "b", {"value": 2})
        storage.set("items", "a", {"value": 1})

        row = RuntimePluginRecord.objects.get(package_id="acme_orm", collection="items", record_key="a")
        assert row.data == {"value": 1}
        assert storage.get("items", "a") == {"value": 1}
        assert storage.get("items", "missing") is None
        assert storage.get("items", "missing", {"fallback": True}) == {"fallback": True}
        assert storage.list("items") == [
            {"key": "a", "data": {"value": 1}},
            {"key": "b", "data": {"value": 2}},
        ]
        assert [item["key"] for item in storage.list("items", limit=1, offset=1)] == ["b"]
        assert storage.list("items", limit=0) == []

        storage.set("items", "a", {"value": 10})
        row.refresh_from_db()
        assert row.data == {"value": 10}

        assert storage.delete("items", "a") is True
        assert not RuntimePluginRecord.objects.filter(
            package_id="acme_orm", collection="items", record_key="a"
        ).exists()
        assert storage.delete("items", "a") is False
        assert storage.clear("items") == 1
        assert not RuntimePluginRecord.objects.filter(package_id="acme_orm", collection="items").exists()
        assert storage.clear("items") == 0
        context.cleanup()

    def test_data_isolated_by_package_and_collection(self):
        assert register_django_storage_backend() is True
        first = _context(package_id="acme_orm")
        second = _context(package_id="acme_other")
        first.storage.set("items", "shared", {"owner": "first"})
        first.storage.set("other", "shared", {"owner": "first-other"})
        second.storage.set("items", "shared", {"owner": "second"})

        assert first.storage.get("items", "shared") == {"owner": "first"}
        assert first.storage.get("other", "shared") == {"owner": "first-other"}
        assert second.storage.get("items", "shared") == {"owner": "second"}
        assert first.storage.clear("items") == 1
        assert second.storage.get("items", "shared") == {"owner": "second"}
        assert first.storage.get("other", "shared") == {"owner": "first-other"}
        first.cleanup()
        second.cleanup()

    def test_cleanup_keeps_persisted_data(self):
        assert register_django_storage_backend() is True
        context = _context(package_id="acme_persist")
        context.storage.set("items", "a", {"value": 1})
        context.cleanup()

        assert RuntimePluginRecord.objects.filter(package_id="acme_persist", record_key="a").exists()
        revived = _context(package_id="acme_persist")
        assert revived.storage.get("items", "a") == {"value": 1}
        revived.cleanup()


@pytest.mark.django_db
class TestDjangoStorageSeed:
    def test_seed_is_idempotent_and_overwrite_updates(self):
        assert register_django_storage_backend() is True
        context = _context()
        storage = context.storage
        items = [
            {"key": "a", "name": "A"},
            {"key": "b", "name": "B"},
        ]
        assert storage.seed("statuses", items) == 2
        assert RuntimePluginRecord.objects.filter(package_id="acme_orm", collection="statuses").count() == 2
        assert storage.get("statuses", "a") == {"key": "a", "name": "A"}

        assert storage.seed("statuses", items) == 0
        assert RuntimePluginRecord.objects.filter(package_id="acme_orm", collection="statuses").count() == 2

        assert storage.seed("statuses", [{"key": "a", "name": "A2"}, {"key": "c", "name": "C"}]) == 1
        assert storage.get("statuses", "a") == {"key": "a", "name": "A"}
        assert storage.get("statuses", "c") == {"key": "c", "name": "C"}

        assert storage.seed("statuses", [{"key": "a", "name": "A2"}], overwrite=True) == 1
        assert storage.get("statuses", "a") == {"key": "a", "name": "A2"}
        assert RuntimePluginRecord.objects.filter(package_id="acme_orm", collection="statuses").count() == 3
        context.cleanup()

    def test_seed_custom_key_field_and_empty(self):
        assert register_django_storage_backend() is True
        storage = _context().storage
        assert storage.seed("statuses", []) == 0
        items = [{"code": "open", "label": "Open"}, {"code": "closed", "label": "Closed"}]
        assert storage.seed("statuses", items, key_field="code") == 2
        assert storage.get("statuses", "open") == {"code": "open", "label": "Open"}
        assert storage.seed("statuses", items, key_field="code") == 0

    def test_seed_duplicate_keys_in_single_batch(self):
        assert register_django_storage_backend() is True
        storage = _context().storage
        items = [{"key": "a", "v": 1}, {"key": "a", "v": 2}]
        assert storage.seed("dup", items) == 1
        assert storage.get("dup", "a") == {"key": "a", "v": 1}
        assert storage.seed("dup", items, overwrite=True) == 2
        assert storage.get("dup", "a") == {"key": "a", "v": 2}

    def test_seed_validation_errors(self):
        assert register_django_storage_backend() is True
        storage = _context().storage
        with pytest.raises(ValueError, match="缺少键字段"):
            storage.seed("statuses", [{"name": "A"}])
        with pytest.raises(ValueError, match="JSON"):
            storage.seed("statuses", [{"key": "a", "bad": object()}])
        assert RuntimePluginRecord.objects.filter(package_id="acme_orm", collection="statuses").count() == 0


@pytest.mark.django_db
class TestDjangoStoragePermissionsAndValidation:
    def test_permission_enforced_before_db_write(self):
        assert register_django_storage_backend() is True
        denied = _context(package_id="acme_orm", permissions=())
        with pytest.raises(PluginPermissionError) as excinfo:
            denied.storage.set("items", "a", {"v": 1})
        assert excinfo.value.code == "XADM-PKG-410"
        with pytest.raises(PluginPermissionError):
            denied.storage.seed("items", [{"key": "a", "v": 1}])
        assert not RuntimePluginRecord.objects.filter(package_id="acme_orm").exists()

        reader = _context(package_id="acme_orm", permissions=(DATA_READ,))
        with pytest.raises(PluginPermissionError):
            reader.storage.clear("items")
        assert not RuntimePluginRecord.objects.filter(package_id="acme_orm").exists()

    def test_invalid_data_and_identifiers_rejected(self):
        assert register_django_storage_backend() is True
        storage = _context().storage
        with pytest.raises(ValueError):
            storage.set("items", "a", {"bad": object()})
        with pytest.raises(ValueError):
            storage.set("items", "a", "not-a-dict")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            storage.set("", "a", {"v": 1})
        with pytest.raises(ValueError):
            storage.set("items", "k" * 256, {"v": 1})
        assert not RuntimePluginRecord.objects.filter(package_id="acme_orm").exists()


@pytest.mark.django_db
class TestDjangoStoragePackageCleanup:
    def test_count_and_clear_package_scopes(self):
        assert register_django_storage_backend() is True
        backend = get_storage_backend()
        first = _context(package_id="acme_orm")
        first.storage.set("items", "a", {"v": 1})
        first.storage.set("other", "b", {"v": 2})
        _context(package_id="acme_other").storage.set("items", "a", {"v": 3})

        assert backend.count_package("acme_orm") == 2
        assert backend.count_package("acme_orm", "items") == 1
        assert backend.count_package("missing") == 0
        assert backend.clear_package("acme_orm", "items") == 1
        assert backend.count_package("acme_orm") == 1
        assert backend.count_package("acme_orm", "other") == 1
        assert backend.clear_package("acme_orm") == 1
        assert backend.count_package("acme_orm") == 0
        assert backend.clear_package("acme_orm") == 0
        assert backend.count_package("acme_other") == 1
        first.cleanup()

    def test_rejects_invalid_collection(self):
        assert register_django_storage_backend() is True
        backend = get_storage_backend()
        for bad in ("", "   ", "c" * 129):
            with pytest.raises(ValueError):
                backend.count_package("acme_orm", bad)
            with pytest.raises(ValueError):
                backend.clear_package("acme_orm", bad)


@pytest.mark.django_db
class TestDjangoStorageDeclaredSeeds:
    def test_load_declared_seeds_persists_to_orm_and_is_idempotent(self, tmp_path):
        assert register_django_storage_backend() is True
        (tmp_path / "seeds").mkdir()
        (tmp_path / "seeds" / "items.json").write_text(
            json.dumps([{"key": "a", "name": "A"}], ensure_ascii=False),
            encoding="utf-8",
        )
        manifest = PackageManifest(
            id="acme_orm_seed",
            name="Acme ORM Seed",
            version="1.0.0",
            kind="third-party",
            runtime=RuntimeDeclaration(seeds=(RuntimeSeedDeclaration(collection="items", file="seeds/items.json"),)),
            root=tmp_path,
        )

        assert load_declared_seeds("acme_orm_seed", manifest, tmp_path) == 1
        assert load_declared_seeds("acme_orm_seed", manifest, tmp_path) == 0
        row = RuntimePluginRecord.objects.get(
            package_id="acme_orm_seed",
            collection="items",
            record_key="a",
        )
        assert row.data == {"key": "a", "name": "A"}
