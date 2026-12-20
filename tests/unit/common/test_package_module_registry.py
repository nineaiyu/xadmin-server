# -*- coding: utf-8 -*-
"""被 ``PACKAGE_DISABLE`` 摘除的官方包在模块注册表里的守护。

真实仓库当前没有 ``optional`` 官方包：这里用合成清单（``notepad``，assembly=optional）顶替盘上
官方清单，配合 ``settings`` 与既有的 ``all_module_specs`` 打桩手法验证——被摘包的模块声明仍进入
索引但恒停用、依赖方级联停用、内核依赖 fail-fast、遗留菜单与权限点被隐藏、管理页保存路径报错清晰。
"""

import json
import logging

import pytest
from django.core.exceptions import ImproperlyConfigured

from common.core.modules import (
    CORE,
    MENU_TYPE_DIRECTORY,
    MENU_TYPE_MENU,
    MENU_TYPE_PERMISSION,
    OPTIONAL,
    PRESETS,
    STANDARD,
    ModuleSpec,
    all_module_specs,
    compute_hidden_menu_pks,
    desired_modules,
    disabled_package_ids,
    disabled_permission_prefixes,
    filter_menu_queryset,
    is_module_enabled,
    match_disabled_module,
    module_index,
    module_owner_packages,
    module_signature,
    modules_report,
    official_module_specs,
    official_package_manifests,
    preview_modules,
    registry,
    reset_module_state,
    resolve_modules,
)
from common.core.package import load_package_manifest
from system.models import Menu, ModuleOverride

pytestmark = pytest.mark.django_db

PACKAGE_ID = "notepad"
PACKAGE_MODULES = frozenset({"note", "note_admin"})
ENABLE_REJECTED = "所属包已被 PACKAGE_DISABLE 摘除，不能显式启用"
REGISTRY_LOGGER = "xadmin.common.core.modules.registry"

#: 合成清单的模块声明：``note``（可选）依赖内核模块，``note_admin``（标配）依赖 ``note``
NOTEPAD_MODULES = [
    {
        "id": "note",
        "name": "便签",
        "level": "optional",
        "depends": ["core_file"],
        "menus": ["Note"],
        "routes": ["^/api/note/"],
        "permissions": ["api/note/export"],
        "owner": PACKAGE_ID,
    },
    {
        "id": "note_admin",
        "name": "便签管理",
        "level": "standard",
        "depends": ["note", "core_rbac"],
        "menus": ["NoteAdmin"],
        "owner": PACKAGE_ID,
    },
]


@pytest.fixture(autouse=True)
def _reset_module_state():
    """用例结束后清空模块解析与派生缓存，避免被摘包组合泄漏到其他用例。"""

    yield
    reset_module_state()


def _notepad(tmp_path, modules=None):
    """写一份合成的可摘除官方包清单并加载（``notepad`` 未安装，只能经盘上清单进入索引）。"""

    directory = tmp_path / PACKAGE_ID
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "schemaVersion": 2,
        "id": PACKAGE_ID,
        "name": "便签（合成可摘除包）",
        "version": "1.0.0",
        "kind": "official",
        "backend": {
            "apps": [PACKAGE_ID],
            "appConfigs": [f"{PACKAGE_ID}.apps.NotepadConfig"],
            "assembly": "optional",
            "order": 95,
        },
        "modules": modules if modules is not None else NOTEPAD_MODULES,
    }
    (directory / "xadmin.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return load_package_manifest(directory)


def _detach(monkeypatch, settings, *manifests, extra_specs=()):
    """把合成清单当作盘上官方清单并列入 ``PACKAGE_DISABLE``，可追加跨包依赖方模块声明。"""

    settings.PACKAGE_DISABLE = [manifest.id for manifest in manifests]
    monkeypatch.setattr(registry, "official_package_manifests", lambda: tuple(manifests))
    if extra_specs:
        monkeypatch.setattr(registry, "all_module_specs", lambda: (*registry.official_module_specs(), *extra_specs))
    reset_module_state()


def _dependent(module_id, depends, level=OPTIONAL):
    """声明在别的包里、依赖 ``depends`` 的模块（归属不影响级联判定）。"""

    return ModuleSpec(id=module_id, label=module_id, level=level, depends=tuple(depends), owner="dataset")


class TestPackageDisableRoster:
    def test_roster_defaults_to_empty_when_setting_is_absent(self, settings):
        del settings.PACKAGE_DISABLE

        assert disabled_package_ids() == frozenset()
        resolution = resolve_modules()
        assert resolution.package_disabled == frozenset()
        assert resolution.cascaded == frozenset()
        assert resolution.is_full is True

    def test_roster_accepts_lists_and_comma_separated_strings(self, settings):
        settings.PACKAGE_DISABLE = [" notepad ", "notepad", "message"]
        assert disabled_package_ids() == frozenset({"notepad", "message"})

        settings.PACKAGE_DISABLE = "notepad, message"
        assert disabled_package_ids() == frozenset({"notepad", "message"})


class TestDetachedModules:
    def test_detached_modules_enter_index_and_stay_disabled(self, monkeypatch, settings, tmp_path):
        _detach(monkeypatch, settings, _notepad(tmp_path))

        resolution = resolve_modules()
        assert resolution.package_disabled == PACKAGE_MODULES
        assert resolution.cascaded == frozenset()
        assert PACKAGE_MODULES <= resolution.disabled
        assert not PACKAGE_MODULES & resolution.enabled
        assert resolution.is_full is False
        assert is_module_enabled("note") is False
        assert is_module_enabled("chat") is True
        # 声明仍进入索引（各出现一次）：依赖可解析、遗留菜单可隐藏
        ids = [spec.id for spec in official_module_specs()]
        assert ids.count("note") == ids.count("note_admin") == 1
        assert PACKAGE_MODULES <= set(module_index())

    @pytest.mark.parametrize("preset", PRESETS)
    def test_detached_modules_stay_disabled_under_every_preset(self, monkeypatch, settings, tmp_path, preset):
        _detach(monkeypatch, settings, _notepad(tmp_path))

        resolution = preview_modules(preset=preset, enable=(), disable=())

        assert resolution.package_disabled == PACKAGE_MODULES
        assert not PACKAGE_MODULES & resolution.enabled

    def test_dependents_outside_the_package_cascade(self, monkeypatch, settings, tmp_path):
        _detach(
            monkeypatch,
            settings,
            _notepad(tmp_path),
            extra_specs=(
                _dependent("report_x", ("note",)),
                _dependent("report_y", ("report_x",)),  # 间接依赖：经 report_x 级联
                _dependent("report_z", ("core_rbac",)),  # 无关模块不受影响
                _dependent("note_std_user", ("note",), level=STANDARD),
            ),
        )

        resolution = resolve_modules()
        assert resolution.package_disabled == PACKAGE_MODULES
        assert resolution.cascaded == frozenset({"report_x", "report_y", "note_std_user"})
        assert resolution.disabled == PACKAGE_MODULES | resolution.cascaded
        assert {"report_z", "chat"} <= resolution.enabled
        assert module_signature() != "full"

    def test_reports_flag_detached_modules_and_cascaded_dependents(self, monkeypatch, settings, tmp_path):
        _detach(monkeypatch, settings, _notepad(tmp_path), extra_specs=(_dependent("report_x", ("note",)),))

        by_id = {row["id"]: row for row in modules_report()}

        assert by_id["note"]["package_disabled"] is True
        assert by_id["note_admin"]["package_disabled"] is True
        assert by_id["report_x"]["package_disabled"] is False
        assert by_id["report_x"]["enabled"] is False
        assert by_id["chat"]["package_disabled"] is False
        assert by_id["chat"]["enabled"] is True

    def test_resolution_logs_detached_and_cascaded_modules(self, monkeypatch, settings, tmp_path, caplog):
        _detach(monkeypatch, settings, _notepad(tmp_path), extra_specs=(_dependent("report_x", ("note",)),))

        with caplog.at_level(logging.INFO, logger=REGISTRY_LOGGER):
            resolve_modules()

        # 与既有 module resolution 日志同款：模块 id 用半角逗号分隔
        assert "PACKAGE_DISABLE 摘除包的模块=note,note_admin；级联停用=report_x" in caplog.text

    def test_module_disable_may_list_detached_modules_without_unknown_error(self, monkeypatch, settings, tmp_path):
        _detach(monkeypatch, settings, _notepad(tmp_path))

        resolution = preview_modules(preset="full", enable=(), disable=("note",))

        assert resolution.package_disabled == PACKAGE_MODULES
        assert resolution.overrides == ("note=-",)
        with pytest.raises(ImproperlyConfigured, match="未知模块：not-exist"):
            preview_modules(preset="full", enable=(), disable=("not-exist",))

    def test_explicit_enable_of_detached_module_is_rejected(self, monkeypatch, settings, tmp_path):
        _detach(monkeypatch, settings, _notepad(tmp_path))

        with pytest.raises(ImproperlyConfigured) as exc_info:
            preview_modules(preset="full", enable=("note",), disable=())
        assert str(exc_info.value) == f"模块 note {ENABLE_REJECTED}"

        settings.MODULE_ENABLE = ["note_admin"]
        reset_module_state()
        with pytest.raises(ImproperlyConfigured, match=ENABLE_REJECTED):
            resolve_modules()

    def test_saving_override_that_enables_detached_module_is_rejected(
        self, monkeypatch, settings, tmp_path, module_override
    ):
        _detach(monkeypatch, settings, _notepad(tmp_path))

        module_override(enable=["note"])

        # 管理页保存路径的待生效态解析与「重启后」的生效态解析都拒绝启用被摘包模块
        with pytest.raises(ImproperlyConfigured, match=ENABLE_REJECTED):
            desired_modules()
        with pytest.raises(ImproperlyConfigured, match=ENABLE_REJECTED):
            resolve_modules()

    def test_plain_module_disable_still_fails_without_cascade(self, monkeypatch, settings, tmp_path):
        _detach(monkeypatch, settings, _notepad(tmp_path))

        with pytest.raises(ImproperlyConfigured, match="模块依赖未满足") as exc_info:
            preview_modules(preset="full", enable=(), disable=("task_center",))
        assert "ops→task_center" in str(exc_info.value)

    def test_core_module_depending_on_detached_module_is_rejected(self, monkeypatch, settings, tmp_path):
        _detach(monkeypatch, settings, _notepad(tmp_path), extra_specs=(_dependent("core_note", ("note",), CORE),))

        with pytest.raises(ImproperlyConfigured) as exc_info:
            resolve_modules()
        assert str(exc_info.value) == "内核模块 core_note 依赖已摘除包的模块 note；PACKAGE_DISABLE 不能摘除该包"

    def test_core_module_depending_on_cascaded_module_is_rejected(self, monkeypatch, settings, tmp_path):
        _detach(
            monkeypatch,
            settings,
            _notepad(tmp_path),
            extra_specs=(_dependent("report_x", ("note",)), _dependent("core_wrap", ("report_x",), CORE)),
        )

        with pytest.raises(ImproperlyConfigured) as exc_info:
            resolve_modules()
        assert (
            str(exc_info.value) == "内核模块 core_wrap 依赖因摘包级联停用的模块 report_x；PACKAGE_DISABLE 不能摘除该包"
        )

    def test_detached_package_declaring_a_core_module_is_rejected(self, monkeypatch, settings, tmp_path):
        _detach(monkeypatch, settings, _notepad(tmp_path, [{"id": "note_core", "level": "core"}]))

        with pytest.raises(ImproperlyConfigured) as exc_info:
            resolve_modules()
        assert str(exc_info.value) == "被摘除包声明了内核模块 note_core；PACKAGE_DISABLE 不能摘除含内核模块的包"


class TestDetachedPackageBoundaries:
    def test_non_optional_package_in_roster_is_ignored_by_registry(self, settings):
        before = len(official_module_specs())

        settings.PACKAGE_DISABLE = ["system"]  # 内核常驻包：非 optional 装配，注册表不得把它当已摘包
        reset_module_state()

        resolution = resolve_modules()
        assert resolution.package_disabled == frozenset()
        assert is_module_enabled("core_config") is True
        assert len(official_module_specs()) == before

    def test_detached_manifest_declaring_an_existing_module_id_fails_fast(self, monkeypatch, settings, tmp_path):
        _detach(monkeypatch, settings, _notepad(tmp_path, [{"id": "chat", "level": "optional"}]))

        with pytest.raises(ImproperlyConfigured, match="模块 id 重复：chat"):
            module_index()

    def test_detached_module_with_undeclared_dependency_stays_resolvable(self, monkeypatch, settings, tmp_path):
        """被摘包模块的 ``depends`` 指向未声明模块：它自身恒停用，不触发「依赖未满足」。"""

        _detach(
            monkeypatch, settings, _notepad(tmp_path, [{"id": "note", "level": "optional", "depends": ["ghost_dep"]}])
        )

        resolution = resolve_modules()
        assert resolution.package_disabled == frozenset({"note"})
        assert "note" in resolution.disabled

    def test_module_owner_packages_maps_by_manifest_not_owner(self, monkeypatch, settings, tmp_path):
        owners = module_owner_packages(official_package_manifests())

        assert owners["chat"] == "message"
        assert owners["core_rbac"] == "identity"
        assert owners["demo"] == "demo"
        demo = next(spec for spec in official_module_specs() if spec.id == "demo")
        assert demo.owner == ""  # owner 可缺省，归属仍以清单为准
        assert module_owner_packages([_notepad(tmp_path)]) == {"note": PACKAGE_ID, "note_admin": PACKAGE_ID}


class TestDetachedModuleGate:
    def test_gate_hides_legacy_menus_and_permission_points(self, monkeypatch, settings, tmp_path):
        _detach(monkeypatch, settings, _notepad(tmp_path))

        # 模拟遗留数据：被摘包的菜单被改挂到核心目录下、权限点散落在别处
        rows = [
            (1, None, MENU_TYPE_DIRECTORY, "system", "/system"),
            (2, 1, MENU_TYPE_MENU, "Note", "/note/index"),
            (3, 2, MENU_TYPE_PERMISSION, "list:Note", "api/note/list$"),
            (4, 1, MENU_TYPE_PERMISSION, "export:Note", "api/note/export$"),
            (5, 1, MENU_TYPE_MENU, "SystemUser", "/system/user/index"),
            (6, 1, MENU_TYPE_PERMISSION, "list:SystemUser", "api/identity/user$"),
        ]

        hidden = compute_hidden_menu_pks(rows)

        assert {2, 3, 4} <= hidden
        assert not {1, 5, 6} & hidden
        # 两条来源：显式 permissions 与路由前缀派生（去 ``^`` 与前导斜杠，保留段边界）
        assert set(disabled_permission_prefixes()) == {"api/note/export", "api/note/"}
        assert match_disabled_module("/api/note/list") == "note"
        assert match_disabled_module("/api/system/dict") == ""

    def test_gate_hides_legacy_menus_in_database(self, monkeypatch, settings, tmp_path, menu_factory):
        _detach(monkeypatch, settings, _notepad(tmp_path))
        legacy = menu_factory("Note", menu_type=Menu.MenuChoices.MENU, path="/note/index")
        sibling = menu_factory("SystemUser", menu_type=Menu.MenuChoices.MENU, path="/system/user/index")

        queryset = filter_menu_queryset(Menu.objects.filter(is_active=True))

        assert legacy not in queryset
        assert sibling in queryset


class TestModulesApiWithDetachedPackage:
    def test_list_marks_detached_modules_and_counts_them_out(self, monkeypatch, settings, tmp_path, auth_client):
        _detach(monkeypatch, settings, _notepad(tmp_path))

        data = auth_client.get("/api/system/modules").json()["data"]

        by_id = {item["id"]: item for item in data["modules"]}
        assert by_id["note"]["package_disabled"] is True
        assert by_id["note"]["enabled"] is False
        assert by_id["chat"]["package_disabled"] is False
        assert set(data["disabled"]) >= PACKAGE_MODULES
        counts = {item["value"]: item["enabled_count"] for item in data["presets"]}
        assert counts["full"] == len(all_module_specs()) - len(PACKAGE_MODULES)

    def test_apply_enabling_detached_module_returns_400_with_clear_message(
        self, monkeypatch, settings, tmp_path, auth_client
    ):
        _detach(monkeypatch, settings, _notepad(tmp_path))
        overrides_before = ModuleOverride.objects.filter(key="module").count()

        resp = auth_client.post("/api/system/modules/apply", {"preset": "full", "enable": ["note"]}, format="json")

        assert resp.status_code == 400
        assert ENABLE_REJECTED in resp.json()["detail"]
        assert ModuleOverride.objects.filter(key="module").count() == overrides_before
