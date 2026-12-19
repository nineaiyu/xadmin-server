# -*- coding: utf-8 -*-
"""运行时插件完整性复核缓存测试：命中 / 指纹失效 / 显式重算 / promote 不被短路."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from devtools.services import plugin_runtime_integrity
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_integrity_cache import invalidate_integrity_cache
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    build_plugin_archive,
    clean_runtime_globals,
    plugin_source,
    write_plugin,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_integrity_cache():
    invalidate_integrity_cache()
    yield
    invalidate_integrity_cache()


def _install(tmp_path: Path, *, enable: bool = False) -> tuple[RuntimePluginHost, Path]:
    staging = write_plugin(tmp_path / "staging", "acme_cache", version="0.1.0", source=plugin_source("v1"))
    archive = build_plugin_archive(staging, tmp_path / "archives" / "acme_cache.xadminpkg")
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    payload = host.install_archive(archive, enable=enable)
    assert payload["ok"] is True, payload
    invalidate_integrity_cache()
    return host, root


def _count_trust_loads(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    calls: list[Any] = []
    original = plugin_runtime_integrity.load_trusted_installation

    def wrapped(package_id: str, installation: Any, *, install_dir: Any = None) -> Any:
        calls.append(package_id)
        return original(package_id, installation, install_dir=install_dir)

    monkeypatch.setattr(plugin_runtime_integrity, "load_trusted_installation", wrapped)
    return calls


def test_repeated_list_status_and_health_reuse_cached_report(tmp_path, monkeypatch):
    host, _root = _install(tmp_path)
    calls = _count_trust_loads(monkeypatch)

    first = host.list_plugins()
    second = host.list_plugins()
    status = host.status("acme_cache")
    health = host.health()

    assert first[0]["integrity"] == "ok"
    assert second[0]["integrity"] == "ok"
    assert status["integrity"] == "ok"
    assert next(item for item in health["plugins"] if item["id"] == "acme_cache")["integrity"] == "ok"
    assert calls == ["acme_cache"]


def test_file_change_invalidates_cached_report(tmp_path, monkeypatch):
    host, root = _install(tmp_path)
    calls = _count_trust_loads(monkeypatch)

    assert host.list_plugins()[0]["integrity"] == "ok"
    assert len(calls) == 1

    (root / "acme_cache" / "plugin.py").write_text(plugin_source("evil"), encoding="utf-8")
    entry = host.list_plugins()[0]

    assert entry["integrity"] == "mismatch"
    assert len(calls) == 2


def test_explicit_verify_recomputes_and_refreshes_cache(tmp_path, monkeypatch):
    host, _root = _install(tmp_path)
    calls = _count_trust_loads(monkeypatch)

    assert host.list_plugins()[0]["integrity"] == "ok"
    assert len(calls) == 1

    verified = host.verify_installation("acme_cache")
    assert verified["ok"] is True and verified["integrity"] == "ok"
    assert len(calls) == 2

    assert host.list_plugins()[0]["integrity"] == "ok"
    assert len(calls) == 2


def test_invalidate_integrity_cache_for_package_forces_recompute(tmp_path, monkeypatch):
    host, _root = _install(tmp_path)
    calls = _count_trust_loads(monkeypatch)

    assert host.list_plugins()[0]["integrity"] == "ok"
    assert len(calls) == 1

    invalidate_integrity_cache("acme_cache")
    assert host.list_plugins()[0]["integrity"] == "ok"
    assert len(calls) == 2


def test_promote_is_not_short_circuited_by_primed_cache(tmp_path):
    host, root = _install(tmp_path, enable=False)
    assert host.list_plugins()[0]["integrity"] == "ok"
    install_dir = root / "acme_cache"
    before_inode = install_dir.stat().st_ino

    outcome = host.enable("acme_cache")

    assert outcome["ok"] is True, outcome
    assert outcome["plugin"]["enabled"] is True
    assert install_dir.stat().st_ino != before_inode
    assert not (root / ".integrity-work").exists()
    assert host.verify_installation("acme_cache")["ok"] is True
