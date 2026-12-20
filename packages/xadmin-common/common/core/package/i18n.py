#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包级后端 i18n 目录与翻译器（按包隔离的轻量词条机制）。

插件把词条放在包根 ``locales/<lang>.json``，本模块负责加载、展平与按语言回退翻译；
与宿主 Django gettext（``locale/<lang>/LC_MESSAGES/django.po``）相互独立。

目录格式::

    locales/
      zh.json    # {"menu": {"title": "菜单"}, "common.ok": "确定"}
      en.json    # {"menu": {"title": "Menu"}, "common.ok": "OK"}

- 语言键取文件名去后缀（``zh`` / ``en`` / ``zh-CN``），不做强制归一化；
- 内容为嵌套 dict 或扁平点分 key，嵌套 dict 展平为点分 key（``menu.title``）；
- 叶子仅接受 ``str`` / ``int`` / ``float`` / ``bool`` 并转成字符串，其余跳过并告警；
- 非法 JSON / 顶层非对象 / 读取失败：告警并跳过该语言，不抛异常；目录不存在返回空。

本模块导入期不读取 Django settings；仅翻译时惰性读取
``django.utils.translation.get_language()``。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from common.utils import get_logger

logger = get_logger(__name__)

#: 包根下的词条目录名
LOCALES_DIR_NAME = "locales"
#: 默认语言（调用方未指定且 Django 当前语言不可用时回退）
DEFAULT_LANGUAGE = "en"

#: 进程级词条文件缓存：键 = (包根目录真实路径, locale 文件名)，值 = 扁平词条表或 None（坏文件）
_LOCALE_CACHE: dict[tuple[str, str], dict[str, str] | None] = {}
_CACHE_LOCK = threading.RLock()


def _root_key(root: str | Path) -> str:
    return str(Path(root).resolve())


def clear_package_locale_cache(root: str | Path | None = None) -> None:
    """清空包级词条进程缓存；传入包目录时只清该包（测试隔离 / reload 用）。"""

    with _CACHE_LOCK:
        if root is None:
            _LOCALE_CACHE.clear()
            return
        root_key = _root_key(root)
        for key in [key for key in _LOCALE_CACHE if key[0] == root_key]:
            _LOCALE_CACHE.pop(key, None)


def _locales_dir(root: str | Path) -> Path:
    return Path(root) / LOCALES_DIR_NAME


def _flatten_catalog(
    data: dict[str, Any],
    prefix: str,
    language: str,
    path: Path,
    target: dict[str, str],
) -> None:
    """把嵌套词条 dict 展平为点分 key（叶子转字符串，不支持的类型跳过并告警）。"""

    for raw_key, value in data.items():
        key = f"{prefix}.{raw_key}" if prefix else str(raw_key)
        if isinstance(value, dict):
            _flatten_catalog(value, key, language, path, target)
        elif isinstance(value, (str, int, float, bool)):
            target[key] = str(value)
        else:
            logger.warning("包词条 %s（语言 %s）的键 %s 值类型不支持，已跳过", path, language, key)


def _read_locale_file(path: Path, language: str) -> dict[str, str] | None:
    """读取单个语言词条文件；失败返回 ``None``（告警不抛异常）。"""

    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("包词条文件 %s（语言 %s）读取失败，已跳过：%s", path, language, exc)
        return None
    if not isinstance(raw, dict):
        logger.warning("包词条文件 %s（语言 %s）顶层必须是 JSON 对象，已跳过", path, language)
        return None
    catalog: dict[str, str] = {}
    _flatten_catalog(raw, "", language, path, catalog)
    return catalog


def _read_locale_file_cached(path: Path, language: str, root_key: str) -> dict[str, str] | None:
    key = (root_key, language)
    with _CACHE_LOCK:
        if key in _LOCALE_CACHE:
            cached = _LOCALE_CACHE[key]
            return dict(cached) if cached is not None else None
    catalog = _read_locale_file(path, language)
    with _CACHE_LOCK:
        _LOCALE_CACHE[key] = catalog
    return dict(catalog) if catalog is not None else None


def load_package_locales(root: str | Path) -> dict[str, dict[str, str]]:
    """加载包根 ``locales/`` 下的全部 JSON 词条（语言 → 扁平词条表）。

    目录不存在返回空 dict；坏文件告警后跳过，不影响其他语言。词条按
    （包目录、locale）进程级缓存，修改文件后需调用 ``clear_package_locale_cache``
    或 ``PackageTranslator.reload()`` 刷新。
    """

    directory = _locales_dir(root)
    if not directory.is_dir():
        return {}
    try:
        entries = sorted(directory.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        logger.warning("包词条目录 %s 读取失败，已跳过：%s", directory, exc)
        return {}
    root_key = _root_key(root)
    catalogs: dict[str, dict[str, str]] = {}
    for path in entries:
        if not path.is_file() or path.suffix.lower() != ".json":
            continue
        language = path.stem
        if not language:
            continue
        catalog = _read_locale_file_cached(path, language, root_key)
        if catalog is not None:
            catalogs[language] = catalog
    return catalogs


def available_languages(root: str | Path) -> tuple[str, ...]:
    """包根下可加载的词条语言（排序后的语言键元组）。"""

    return tuple(sorted(load_package_locales(root)))


def _normalize_language(language: str) -> str:
    return language.strip().replace("_", "-").lower()


def _current_django_language() -> str | None:
    """读取 Django 当前语言；Django 未配置或异常时返回 ``None``。"""

    try:
        from django.utils.translation import get_language
    except Exception:  # noqa: BLE001 Django 未安装 / 未配置时跳过
        return None
    try:
        value = get_language()
    except Exception:  # noqa: BLE001 Django 未配置或翻译子系统异常时跳过
        return None
    return value if isinstance(value, str) and value.strip() else None


def _match_language(candidate: str, index: dict[str, str]) -> str | None:
    """按「精确归一化 → 主语言前缀」匹配可用语言键。"""

    normalized = _normalize_language(candidate)
    if not normalized:
        return None
    if normalized in index:
        return index[normalized]
    primary = normalized.split("-", 1)[0]
    if primary in index:
        return index[primary]
    return None


def _resolve_language(
    catalogs: dict[str, dict[str, str]],
    default_language: str,
    language: str | None,
) -> str | None:
    """解析目标语言：显式 → Django 当前语言 → 默认语言 → en/zh → 任意首个可用语言。"""

    if not catalogs:
        return None
    index = {_normalize_language(lang): lang for lang in catalogs}
    explicit = _match_language(language, index) if language else None
    if explicit is not None:
        return explicit
    current = _current_django_language()
    matched = _match_language(current, index) if current else None
    if matched is not None:
        return matched
    for candidate in (default_language, "en", "zh"):
        matched = _match_language(candidate, index) if candidate else None
        if matched is not None:
            return matched
    return sorted(catalogs)[0]


class PackageTranslator:
    """包级词条翻译器（延迟加载、线程安全、可 reload）。"""

    def __init__(self, root: str | Path, *, default_language: str = DEFAULT_LANGUAGE) -> None:
        self._root = Path(root)
        self.default_language = default_language
        self._lock = threading.RLock()
        self._catalogs: dict[str, dict[str, str]] | None = None

    @property
    def root(self) -> Path:
        return self._root

    def reload(self) -> None:
        """清空已加载词条缓存（含该包的进程级缓存），下次访问重新读取目录。"""

        with self._lock:
            self._catalogs = None
        clear_package_locale_cache(self._root)

    def _load_catalogs(self) -> dict[str, dict[str, str]]:
        with self._lock:
            if self._catalogs is None:
                self._catalogs = load_package_locales(self._root)
            return self._catalogs

    def translate(self, key: str, default: str | None = None, language: str | None = None) -> str:
        """翻译词条：按语言回退查找，缺失时返回 ``default`` 或 ``key`` 本身。"""

        catalogs = self._load_catalogs()
        resolved = _resolve_language(catalogs, self.default_language, language)
        if resolved is not None:
            value = catalogs[resolved].get(key)
            if value is not None:
                return value
        return default if default is not None else key

    def has_key(self, key: str, language: str | None = None) -> bool:
        """目标语言词条表是否包含指定 key。"""

        catalogs = self._load_catalogs()
        resolved = _resolve_language(catalogs, self.default_language, language)
        return resolved is not None and key in catalogs[resolved]

    def catalog(self, language: str | None = None) -> dict[str, str]:
        """返回目标语言词条表快照（副本，调用方修改不影响缓存）。"""

        catalogs = self._load_catalogs()
        resolved = _resolve_language(catalogs, self.default_language, language)
        if resolved is None:
            return {}
        return dict(catalogs[resolved])


def translate_package_message(
    root: str | Path,
    key: str,
    default: str | None = None,
    language: str | None = None,
) -> str:
    """便捷函数：用一次性翻译器翻译包内词条。"""

    return PackageTranslator(root).translate(key, default=default, language=language)
