# -*- coding: utf-8 -*-
"""插件配置 Schema 视图缓存守护：TTL 内复用发现结果，过期或根目录变更刷新。"""

import os

import pytest

import system.services.config as config_service


@pytest.fixture(autouse=True)
def _clear_views_cache():
    config_service.clear_package_settings_views_cache()
    yield
    config_service.clear_package_settings_views_cache()


def _stub_records(monkeypatch):
    calls = []

    def fake_discover():
        calls.append(1)
        return []

    monkeypatch.setattr(config_service, "discover_package_records", fake_discover)
    return calls


def test_ttl_reuses_discovery_result(monkeypatch, settings, tmp_path):
    settings.PROJECT_DIR = str(tmp_path)
    calls = _stub_records(monkeypatch)
    now = {"value": 100.0}
    monkeypatch.setattr(config_service.time, "monotonic", lambda: now["value"])

    assert config_service.list_package_settings_views() == []
    assert config_service.list_package_settings_views() == []
    assert len(calls) == 1

    now["value"] += config_service.PACKAGE_SETTINGS_VIEWS_TTL_SECONDS + 1
    config_service.list_package_settings_views()
    assert len(calls) == 2


def test_root_mtime_change_refreshes_within_ttl(monkeypatch, settings, tmp_path):
    settings.PROJECT_DIR = str(tmp_path)
    calls = _stub_records(monkeypatch)
    now = {"value": 100.0}
    monkeypatch.setattr(config_service.time, "monotonic", lambda: now["value"])

    config_service.list_package_settings_views()
    config_service.list_package_settings_views()
    assert len(calls) == 1

    os.utime(tmp_path, (tmp_path.stat().st_atime, tmp_path.stat().st_mtime + 10))
    config_service.list_package_settings_views()
    assert len(calls) == 2
