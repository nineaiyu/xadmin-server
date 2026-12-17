# -*- coding: utf-8 -*-
"""插件入口隔离导入测试：不改 sys.path / sys.meta_path、同名模块隔离、无 __pycache__ 与泄漏。"""

from __future__ import annotations

import importlib
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common.core.plugin.lifecycle_loader import load_plugin_module, unload_plugin_module


def _write(root: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_load_plugin_does_not_touch_sys_path_meta_path_and_writes_no_pyc(tmp_path):
    root = _write(
        tmp_path / "pkg",
        {
            "plugin.py": "from .helper import MESSAGE\nimport helper_abs\nVALUE = MESSAGE + ':' + helper_abs.VALUE\n",
            "helper.py": "MESSAGE = 'rel'\n",
            "helper_abs.py": "VALUE = 'abs'\n",
        },
    )
    path_before = list(sys.path)
    meta_before = list(sys.meta_path)
    module = load_plugin_module(root / "plugin.py", "iso_basic", 1, plugin_root=root)
    try:
        assert module.VALUE == "rel:abs"
        assert sys.path == path_before
        assert sys.meta_path == meta_before
        assert not list(root.rglob("__pycache__"))
        assert not list(root.rglob("*.pyc"))
        names = [name for name in sys.modules if name.startswith(module.__name__)]
        assert any(name.endswith(".helper") for name in names)
        assert "helper_abs" not in sys.modules
    finally:
        unload_plugin_module(module.__name__)
    assert [name for name in sys.modules if name.startswith(module.__name__)] == []
    assert sys.path == path_before
    assert sys.meta_path == meta_before


def test_same_named_helpers_isolated_between_plugins_and_host(tmp_path, monkeypatch):
    root_a = _write(
        tmp_path / "a",
        {"plugin.py": "import helper\nVALUE = helper.VALUE\n", "helper.py": "VALUE = 'A'\n"},
    )
    root_b = _write(
        tmp_path / "b",
        {"plugin.py": "import helper\nVALUE = helper.VALUE\n", "helper.py": "VALUE = 'B'\n"},
    )
    host_helper = types.ModuleType("helper")
    host_helper.VALUE = "host"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "helper", host_helper)
    module_a = load_plugin_module(root_a / "plugin.py", "iso_a", 1, plugin_root=root_a)
    module_b = load_plugin_module(root_b / "plugin.py", "iso_b", 1, plugin_root=root_b)
    try:
        assert module_a.VALUE == "A"
        assert module_b.VALUE == "B"
        assert sys.modules["helper"] is host_helper
        assert importlib.import_module("helper").VALUE == "host"  # type: ignore[attr-defined]
        plain = tmp_path / "plain"
        _write(plain, {"plugin.py": "import helper\nVALUE = helper.VALUE\n"})
        module_plain = load_plugin_module(plain / "plugin.py", "iso_plain", 1, plugin_root=plain)
        try:
            assert module_plain.VALUE == "host"
        finally:
            unload_plugin_module(module_plain.__name__)
    finally:
        unload_plugin_module(module_a.__name__)
        unload_plugin_module(module_b.__name__)
    assert sys.modules["helper"] is host_helper
    assert [name for name in sys.modules if name.startswith("_xadmin_runtime_plugin_iso_")] == []


def test_concurrent_loads_and_host_imports_do_not_crosstalk(tmp_path, monkeypatch):
    roots = []
    for label in ("one", "two", "three", "four"):
        roots.append(
            _write(
                tmp_path / label,
                {"plugin.py": "import helper\nVALUE = helper.VALUE\n", "helper.py": f"VALUE = {label!r}\n"},
            )
        )
    host_helper = types.ModuleType("helper")
    host_helper.VALUE = "host"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "helper", host_helper)
    path_before = list(sys.path)
    meta_before = list(sys.meta_path)
    exposed = threading.Event()
    stop = threading.Event()

    def watch_paths() -> None:
        while not stop.is_set():
            if any(str(root) in entry for root in roots for entry in sys.path):
                exposed.set()
                return
            if list(sys.meta_path) != meta_before:
                exposed.set()
                return
            threading.Event().wait(0.005)

    watcher = threading.Thread(target=watch_paths, daemon=True)
    watcher.start()

    def load(index: int) -> tuple[str, str]:
        root = roots[index % len(roots)]
        module = load_plugin_module(root / "plugin.py", f"iso_conc_{index}", 1, plugin_root=root)
        try:
            value = str(module.VALUE)
            assert importlib.import_module("helper").VALUE == "host"
            return module.__name__, value
        finally:
            unload_plugin_module(module.__name__)

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(load, range(8)))
    finally:
        stop.set()
        watcher.join(timeout=2)
    for index, (_name, value) in enumerate(results):
        assert value == ("one", "two", "three", "four")[index % 4]
    assert not exposed.is_set()
    assert sys.modules["helper"] is host_helper
    assert sys.path == path_before
    assert sys.meta_path == meta_before
    assert [name for name in sys.modules if name.startswith("_xadmin_runtime_plugin_iso_conc_")] == []


def test_relative_subpackage_and_helper_internal_imports_resolve_in_private_namespace(tmp_path):
    root = _write(
        tmp_path / "pkg",
        {
            "plugin.py": (
                "from .pkg.util import combine\n"
                "from .helper import OUTER\n"
                "import helper\n"
                "VALUE = combine(OUTER, helper.OUTER)\n"
            ),
            "pkg/__init__.py": "",
            "pkg/util.py": "from .inner import NUMBER\n\n\ndef combine(left, right):\n    return f'{left}-{right}-{NUMBER}'\n",
            "pkg/inner.py": "NUMBER = 7\n",
            "helper.py": "from .sibling import TAIL\n\nOUTER = 'out-' + TAIL\n",
            "sibling.py": "TAIL = 'tail'\n",
        },
    )
    module = load_plugin_module(root / "plugin.py", "iso_subpkg", 1, plugin_root=root)
    try:
        assert module.VALUE == "out-tail-out-tail-7"
        assert not list(root.rglob("__pycache__"))
    finally:
        unload_plugin_module(module.__name__)
    assert [name for name in sys.modules if name.startswith(module.__name__)] == []


def test_failed_load_cleans_private_modules_and_keeps_host_modules(tmp_path, monkeypatch):
    host_helper = types.ModuleType("helper")
    host_helper.VALUE = "host"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "helper", host_helper)
    root = _write(
        tmp_path / "bad",
        {
            "plugin.py": "from .helper import VALUE\nraise RuntimeError('boom')\n",
            "helper.py": "VALUE = 'plugin'\n",
        },
    )
    path_before = list(sys.path)
    module = None
    try:
        module = load_plugin_module(root / "plugin.py", "iso_fail", 1, plugin_root=root)
    except Exception as exc:
        assert "boom" in str(exc)
    else:  # pragma: no cover - 加载失败必须抛 PluginLoadError
        unload_plugin_module(module.__name__)
        raise AssertionError("expected load failure")
    assert sys.modules["helper"] is host_helper
    assert [name for name in sys.modules if name.startswith("_xadmin_runtime_plugin_iso_fail_")] == []
    assert sys.path == path_before
