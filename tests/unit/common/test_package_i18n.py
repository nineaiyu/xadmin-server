# -*- coding: utf-8 -*-
"""包级后端 i18n 目录与翻译器守护（``common.core.package.i18n``）。

覆盖：JSON 词条加载与展平、坏文件跳过、语言回退链（显式 / Django / 默认 / 主语言前缀 /
任意可用语言）、key 缺失回退、延迟加载与 reload、线程安全，以及 SDK 导出对象恒等。
"""

import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import xadmin.sdk as sdk

import common.plugin_sdk as plugin_sdk
from common.core.package import i18n
from common.core.package.i18n import (
    PackageTranslator,
    available_languages,
    load_package_locales,
    translate_package_message,
)

ZH_CATALOG = {
    "menu": {"title": "菜单", "save": "保存"},
    "common.ok": "确定",
    "count": 3,
    "enabled": True,
}
EN_CATALOG = {
    "menu": {"title": "Menu", "save": "Save"},
    "common.ok": "OK",
    "only_en": "English only",
}


def _write_locale(root: Path, language: str, payload) -> Path:
    directory = root / "locales"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{language}.json"
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def package_root(tmp_path):
    root = tmp_path / "acme_demo"
    root.mkdir()
    _write_locale(root, "zh", ZH_CATALOG)
    _write_locale(root, "en", EN_CATALOG)
    return root


@pytest.fixture
def no_django_language(monkeypatch):
    """屏蔽 Django 当前语言，避免宿主语言配置干扰回退断言。"""

    monkeypatch.setattr("django.utils.translation.get_language", lambda: None)


class TestLocaleLoading:
    def test_load_flattens_nested_and_flat_keys(self, package_root):
        catalogs = load_package_locales(package_root)

        assert set(catalogs) == {"zh", "en"}
        assert catalogs["zh"]["menu.title"] == "菜单"
        assert catalogs["zh"]["menu.save"] == "保存"
        assert catalogs["zh"]["common.ok"] == "确定"
        # 标量叶子转字符串（int / bool）
        assert catalogs["zh"]["count"] == "3"
        assert catalogs["zh"]["enabled"] == "True"
        assert catalogs["en"]["only_en"] == "English only"

    def test_available_languages_sorted(self, package_root):
        _write_locale(package_root, "zh-CN", {"menu": {"title": "菜单(CN)"}})
        _write_locale(package_root, "fr", {"menu": {"title": "Menu FR"}})

        assert available_languages(package_root) == ("en", "fr", "zh", "zh-CN")

    def test_missing_directory_returns_empty(self, tmp_path):
        root = tmp_path / "empty_pkg"
        root.mkdir()

        assert load_package_locales(root) == {}
        assert available_languages(root) == ()
        assert PackageTranslator(root).translate("menu.title", default="fallback") == "fallback"
        assert PackageTranslator(root).translate("menu.title") == "menu.title"

    def test_non_scalar_leaf_values_skipped_with_warning(self, tmp_path, caplog):
        root = tmp_path / "pkg"
        _write_locale(
            root,
            "zh",
            {
                "ok": "好",
                "none_value": None,
                "list_value": ["a", "b"],
            },
        )

        with caplog.at_level(logging.WARNING, logger="xadmin.common.core.package.i18n"):
            catalogs = load_package_locales(root)

        assert catalogs["zh"] == {"ok": "好"}
        assert any("值类型不支持" in record.getMessage() for record in caplog.records)

    def test_invalid_json_and_non_object_skipped_without_raise(self, package_root, caplog):
        _write_locale(package_root, "broken", "{not-json")
        _write_locale(package_root, "array", [1, 2, 3])

        with caplog.at_level(logging.WARNING, logger="xadmin.common.core.package.i18n"):
            catalogs = load_package_locales(package_root)

        assert set(catalogs) == {"zh", "en"}
        assert available_languages(package_root) == ("en", "zh")
        assert PackageTranslator(package_root).translate("menu.title", language="zh") == "菜单"
        assert any("读取失败" in record.getMessage() for record in caplog.records)
        assert any("顶层必须是 JSON 对象" in record.getMessage() for record in caplog.records)

    def test_non_json_files_ignored(self, package_root):
        (package_root / "locales" / "README.md").write_text("说明", encoding="utf-8")
        (package_root / "locales" / "notes.txt").write_text("x", encoding="utf-8")

        assert available_languages(package_root) == ("en", "zh")


class TestPackageTranslator:
    def test_explicit_language_translation(self, package_root):
        translator = PackageTranslator(package_root)

        assert translator.translate("menu.title", language="zh") == "菜单"
        assert translator.translate("menu.title", language="en") == "Menu"
        assert translator.translate("common.ok", language="zh") == "确定"

    def test_missing_key_falls_back_to_default_or_key(self, package_root):
        translator = PackageTranslator(package_root)

        assert translator.translate("menu.missing", default="缺省", language="zh") == "缺省"
        assert translator.translate("menu.missing", language="zh") == "menu.missing"

    def test_unknown_language_falls_back_to_default_language(self, package_root, no_django_language):
        translator = PackageTranslator(package_root, default_language="zh")

        assert translator.translate("menu.title", language="fr") == "菜单"

    def test_unknown_language_falls_back_to_en(self, package_root, no_django_language):
        # 默认语言也不存在时回退 en
        translator = PackageTranslator(package_root, default_language="fr")

        assert translator.translate("menu.title", language="de") == "Menu"

    def test_fallback_to_first_available_language(self, tmp_path, no_django_language):
        root = tmp_path / "pkg"
        _write_locale(root, "ja", {"menu": {"title": "メニュー"}})
        translator = PackageTranslator(root, default_language="fr")

        assert translator.translate("menu.title", language="de") == "メニュー"

    def test_primary_language_fallback_for_region(self, package_root, no_django_language):
        translator = PackageTranslator(package_root)

        assert translator.translate("menu.title", language="zh-CN") == "菜单"
        assert translator.translate("menu.title", language="zh_hans") == "菜单"
        assert translator.translate("menu.title", language="ZH-cn") == "菜单"

    def test_exact_region_catalog_preferred_over_primary(self, package_root):
        _write_locale(package_root, "zh-CN", {"menu": {"title": "菜单(CN)"}})
        translator = PackageTranslator(package_root)

        assert translator.translate("menu.title", language="zh-CN") == "菜单(CN)"
        assert translator.translate("menu.title", language="zh-cn") == "菜单(CN)"
        assert translator.translate("menu.title", language="zh") == "菜单"

    def test_django_current_language_used(self, package_root, monkeypatch):
        monkeypatch.setattr("django.utils.translation.get_language", lambda: "zh-hans")
        translator = PackageTranslator(package_root, default_language="en")

        assert translator.translate("menu.title") == "菜单"

    def test_django_language_error_falls_back_to_default(self, package_root, monkeypatch):
        def boom():
            raise RuntimeError("django not configured")

        monkeypatch.setattr("django.utils.translation.get_language", boom)
        translator = PackageTranslator(package_root, default_language="en")

        assert translator.translate("menu.title") == "Menu"

    def test_django_import_failure_falls_back_to_default(self, package_root, monkeypatch):
        # sys.modules 置 None 模拟 Django 未安装 / 不可导入
        monkeypatch.setitem(sys.modules, "django.utils.translation", None)
        translator = PackageTranslator(package_root, default_language="zh")

        assert translator.translate("menu.title") == "菜单"

    def test_has_key_and_catalog_snapshot(self, package_root, no_django_language):
        translator = PackageTranslator(package_root)

        assert translator.has_key("menu.title", language="zh") is True
        assert translator.has_key("only_en", language="zh") is False
        assert translator.has_key("only_en", language="en") is True
        assert translator.has_key("missing", language="zh") is False

        snapshot = translator.catalog(language="zh")
        assert snapshot["menu.title"] == "菜单"
        snapshot["menu.title"] = "被改"
        assert translator.translate("menu.title", language="zh") == "菜单"

    def test_lazy_load_on_first_translate(self, package_root):
        translator = PackageTranslator(package_root)
        # 构造后尚未加载：此时删掉目录，首次翻译读到空目录
        for path in (package_root / "locales").iterdir():
            path.unlink()

        assert translator.translate("menu.title", language="zh") == "menu.title"

    def test_reload_reads_new_files(self, package_root):
        translator = PackageTranslator(package_root)
        assert translator.translate("menu.title", language="zh") == "菜单"

        _write_locale(package_root, "zh", {"menu": {"title": "新菜单"}})
        _write_locale(package_root, "fr", {"menu": {"title": "Menu FR"}, "fr_only": "seulement"})

        # reload 前仍用缓存（fr 回退到 en，fr_only 尚未可见）
        assert translator.translate("menu.title", language="zh") == "菜单"
        assert translator.has_key("fr_only", language="fr") is False

        translator.reload()

        assert translator.translate("menu.title", language="zh") == "新菜单"
        assert translator.translate("menu.title", language="fr") == "Menu FR"
        assert translator.has_key("fr_only", language="fr") is True

    def test_concurrent_translate_thread_safe(self, package_root):
        translator = PackageTranslator(package_root)

        def call(index: int) -> str:
            language = "zh" if index % 2 == 0 else "en"
            return translator.translate("menu.title", language=language)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(call, range(64)))

        assert results == ["菜单" if index % 2 == 0 else "Menu" for index in range(64)]

    def test_translate_package_message_convenience(self, package_root):
        assert translate_package_message(package_root, "menu.title", language="zh") == "菜单"
        assert translate_package_message(package_root, "missing", default="D", language="en") == "D"
        assert translate_package_message(package_root, "missing", language="en") == "missing"

    def test_translate_package_message_uses_process_cache_and_clear_hook(self, package_root, monkeypatch):
        original = i18n._read_locale_file
        calls = []

        def counting(path, language):
            calls.append(language)
            return original(path, language)

        monkeypatch.setattr(i18n, "_read_locale_file", counting)

        assert translate_package_message(package_root, "menu.title", language="zh") == "菜单"
        initial_reads = len(calls)
        assert initial_reads >= 2
        assert translate_package_message(package_root, "menu.title", language="en") == "Menu"
        assert len(calls) == initial_reads

        _write_locale(package_root, "zh", {"menu": {"title": "新菜单"}})
        assert translate_package_message(package_root, "menu.title", language="zh") == "菜单"
        i18n.clear_package_locale_cache()
        assert translate_package_message(package_root, "menu.title", language="zh") == "新菜单"


class TestSdkExports:
    def test_plugin_sdk_and_xadmin_sdk_identity(self):
        assert plugin_sdk.PackageTranslator is i18n.PackageTranslator
        assert plugin_sdk.load_package_locales is i18n.load_package_locales
        assert plugin_sdk.translate_package_message is i18n.translate_package_message
        assert sdk.PackageTranslator is i18n.PackageTranslator
        assert sdk.load_package_locales is i18n.load_package_locales
        assert sdk.translate_package_message is i18n.translate_package_message
