# -*- coding: utf-8 -*-
"""官方包 ``backend.assembly=optional`` 与 ``PACKAGE_DISABLE`` 摘除机制的装配层守护。

全部用临时目录里的合成清单验证，不翻转任何真实官方包；真实仓库「尚无 optional 包」的现状由
文末锚点用例锁定。合成工程的包 id 刻意取自官方白名单（``ai`` / ``message`` 等），这样既能让
纯函数用例显式传 ``official_ids``，也能让 ``build_installed_apps`` 走真实的白名单扫描。
"""

import json
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
from django.core.exceptions import ImproperlyConfigured

from common.core.package import (
    ASSEMBLY_CORE,
    ASSEMBLY_DEMO_SEED,
    ASSEMBLY_MANUAL,
    ASSEMBLY_OPTIONAL,
    ASSEMBLY_XADMIN_APPS,
    PackageManifestError,
    assemble_installed_apps,
    load_official_packages,
    load_package_manifest,
    validate_package_manifest,
)
from common.core.package.manifest_fields import ASSEMBLIES
from server.settings import apps as apps_module

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGE_SCHEMA = REPO_ROOT / "docs" / "schema" / "xadmin-package.schema.json"

#: 合成工程：两个 core（同 order，按 id 排序）、两个 optional、demo（经 XADMIN_APPS 接入）、
#: demo_seed（条件装配）；requires 刻意覆盖「xadmin-apps 依赖 optional」「demo-seed 依赖 optional」
PROJECT = (
    ("audit", ASSEMBLY_CORE, 10, ()),
    ("file", ASSEMBLY_CORE, 10, ()),
    ("ai", ASSEMBLY_OPTIONAL, 5, ()),
    ("message", ASSEMBLY_OPTIONAL, 20, ()),
    ("demo", ASSEMBLY_XADMIN_APPS, 900, ("ai",)),
    ("demo_seed", ASSEMBLY_DEMO_SEED, 910, ("message",)),
)
PROJECT_IDS = frozenset(spec[0] for spec in PROJECT)
#: 默认核心段：optional 与 core 同段，按 ``(order, id)`` 排序
CORE_IDS = ("ai", "audit", "file", "message")
DETACHABLE = "ai、message"


def _class_name(package_id):
    return "".join(part.capitalize() for part in package_id.split("_"))


def _app_config(package_id):
    return f"{package_id}.apps.{_class_name(package_id)}Config"


def _configs(package_ids):
    return tuple(_app_config(package_id) for package_id in package_ids)


def _write_manifest(directory, package_id, assembly, *, order=10, requires=(), kind="official"):
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "schemaVersion": 2,
        "id": package_id,
        "name": package_id,
        "version": "1.0.0",
        "kind": kind,
        "requires": list(requires),
        "modules": [{"id": f"{package_id}_mod", "level": "optional"}],
        "backend": {
            "apps": [package_id],
            "appConfigs": [_app_config(package_id)],
            "assembly": assembly,
            "order": order,
        },
    }
    path = directory / "xadmin.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _project(project_dir, *specs):
    """铺一份合成官方包工程并加载：``specs`` 为 ``(id, assembly, order, requires)``。"""

    ids = set()
    for package_id, assembly, order, requires in specs:
        _write_manifest(project_dir / package_id, package_id, assembly, order=order, requires=requires)
        ids.add(package_id)
    return load_official_packages(project_dir, official_ids=ids)


@pytest.fixture(scope="module")
def project_dir(tmp_path_factory):
    directory = tmp_path_factory.mktemp("optional_project")
    _project(directory, *PROJECT)
    return directory


@pytest.fixture(scope="module")
def packages(project_dir):
    return load_official_packages(project_dir, official_ids=PROJECT_IDS)


@pytest.fixture(scope="module")
def shipped():
    """真实仓库的 22 个官方包清单（只读）。"""

    return load_official_packages(REPO_ROOT)


class TestOptionalAssembly:
    def test_optional_packages_join_core_segment_and_follow_order(self, packages):
        result = assemble_installed_apps(packages, [])

        assert result.core_app_configs == _configs(CORE_IDS)
        assert result.disabled_package_ids == ()
        assert result.xadmin_app_configs == ()
        assert result.demo_seed_app_configs == ()

    def test_disabled_package_leaves_core_segment_only(self, packages):
        result = assemble_installed_apps(packages, ["my_ext"], disabled_packages=["message"])

        assert result.core_app_configs == _configs(("ai", "audit", "file"))
        assert result.disabled_package_ids == ("message",)
        assert result.xadmin_app_configs == ("my_ext",)
        assert result.demo_seed_app_configs == ()

    @pytest.mark.parametrize("empty", [None, (), [], "", " , "])
    def test_empty_roster_is_identical_to_omitting_the_argument(self, packages, empty):
        for xadmin_apps, kwargs in (([], {}), (["demo"], {}), ([], {"debug": True})):
            assert assemble_installed_apps(packages, xadmin_apps, disabled_packages=empty, **kwargs) == (
                assemble_installed_apps(packages, xadmin_apps, **kwargs)
            )

    def test_roster_is_stripped_deduplicated_and_order_preserving(self, packages):
        result = assemble_installed_apps(packages, [], disabled_packages=[" message ", "ai", "ai", "message"])

        assert result.disabled_package_ids == ("message", "ai")
        assert result.core_app_configs == _configs(("audit", "file"))

    def test_roster_accepts_comma_separated_string(self, packages):
        result = assemble_installed_apps(packages, [], disabled_packages="ai,message")

        assert result.disabled_package_ids == ("ai", "message")
        assert result.core_app_configs == _configs(("audit", "file"))

    def test_detaching_one_optional_package_keeps_the_others(self, packages):
        result = assemble_installed_apps(packages, [], disabled_packages=["ai"])

        assert result.core_app_configs == _configs(("audit", "file", "message"))


class TestRosterValidation:
    def test_unknown_package_lists_detachable_candidates(self, packages):
        with pytest.raises(ImproperlyConfigured) as exc_info:
            assemble_installed_apps(packages, [], disabled_packages=["ghost", "ai", "phantom"])

        assert str(exc_info.value) == f"PACKAGE_DISABLE 含未知官方包：ghost、phantom；可摘除的包：{DETACHABLE}"

    def test_unknown_package_reports_none_when_nothing_is_detachable(self, tmp_path):
        packages = _project(tmp_path, ("audit", ASSEMBLY_CORE, 10, ()))

        with pytest.raises(ImproperlyConfigured, match="PACKAGE_DISABLE 含未知官方包：ghost；可摘除的包：无$"):
            assemble_installed_apps(packages, [], disabled_packages=["ghost"])

    @pytest.mark.parametrize(("package_id", "assembly"), [("audit", ASSEMBLY_CORE), ("demo", ASSEMBLY_XADMIN_APPS)])
    def test_non_optional_package_is_rejected_with_its_assembly(self, packages, package_id, assembly):
        with pytest.raises(ImproperlyConfigured) as exc_info:
            assemble_installed_apps(packages, [], disabled_packages=[package_id])

        assert str(exc_info.value) == (
            f"PACKAGE_DISABLE 不可摘除包 {package_id}（assembly={assembly}）；"
            f"仅 backend.assembly=optional 的官方包可摘除，可摘除的包：{DETACHABLE}"
        )

    def test_disabled_package_still_listed_in_xadmin_apps_is_rejected(self, packages):
        with pytest.raises(ImproperlyConfigured) as exc_info:
            assemble_installed_apps(packages, ["message"], disabled_packages=["message"])

        assert str(exc_info.value) == "PACKAGE_DISABLE 摘除的包 message 仍登记在 XADMIN_APPS；二者互斥，请移除其一"

    def test_required_by_assembled_xadmin_apps_package(self, packages):
        with pytest.raises(ImproperlyConfigured) as exc_info:
            assemble_installed_apps(packages, ["demo"], disabled_packages=["ai"])

        assert str(exc_info.value) == (
            "PACKAGE_DISABLE 摘除的包 ai 被已装配包 demo 依赖（清单 requires）；"
            "请一并从 XADMIN_APPS 摘除 demo，或保留 ai"
        )

    def test_dependency_of_unassembled_package_is_not_a_conflict(self, packages):
        result = assemble_installed_apps(packages, [], disabled_packages=["ai"])

        assert result.core_app_configs == _configs(("audit", "file", "message"))

    def test_required_by_implicitly_assembled_demo_seed(self, packages):
        with pytest.raises(ImproperlyConfigured) as exc_info:
            assemble_installed_apps(packages, [], debug=True, disabled_packages=["message"])

        assert str(exc_info.value) == (
            "PACKAGE_DISABLE 摘除的包 message 被已装配包 demo_seed 依赖（清单 requires）；"
            "关闭 demo-seed 条件装配（XADMIN_AUTO_DEMO_SEED=0 且 XADMIN_APPS 不含 demo），或保留 message"
        )

    def test_demo_seed_dependency_is_ignored_when_implicit_assembly_is_off(self, packages):
        result = assemble_installed_apps(packages, [], debug=True, auto_demo_seed=False, disabled_packages=["message"])

        assert result.demo_seed_app_configs == ()
        assert result.core_app_configs == _configs(("ai", "audit", "file"))

    def test_required_by_core_segment_package_cannot_be_detached(self, tmp_path):
        packages = _project(tmp_path, ("audit", ASSEMBLY_CORE, 10, ("ai",)), ("ai", ASSEMBLY_OPTIONAL, 5, ()))

        with pytest.raises(ImproperlyConfigured) as exc_info:
            assemble_installed_apps(packages, [], disabled_packages=["ai"])

        assert str(exc_info.value) == (
            "PACKAGE_DISABLE 摘除的包 ai 被已装配包 audit 依赖（清单 requires）；核心段依赖方 audit 不可摘除，或保留 ai"
        )

    def test_required_with_version_specifier_is_still_a_conflict(self, tmp_path):
        packages = _project(
            tmp_path,
            ("audit", ASSEMBLY_CORE, 10, ("ai>=1.0",)),
            ("ai", ASSEMBLY_OPTIONAL, 5, ()),
        )

        with pytest.raises(ImproperlyConfigured) as exc_info:
            assemble_installed_apps(packages, [], disabled_packages=["ai"])

        assert "PACKAGE_DISABLE 摘除的包 ai 被已装配包 audit 依赖（清单 requires）" in str(exc_info.value)

    def test_multiple_conflicts_are_grouped_by_dependent(self, tmp_path, packages):
        team = _write_manifest(tmp_path / "team", "team", ASSEMBLY_XADMIN_APPS, order=800, requires=("ai", "message"))
        extended = (*packages, load_package_manifest(team))

        with pytest.raises(ImproperlyConfigured) as exc_info:
            assemble_installed_apps(extended, ["demo", "team"], debug=True, disabled_packages=["ai", "message"])

        message = str(exc_info.value)
        assert "摘除的包 ai 被已装配包 demo 依赖（清单 requires）" in message
        assert "摘除的包 ai、message 被已装配包 team 依赖（清单 requires）" in message
        assert "摘除的包 message 被已装配包 demo_seed 依赖（清单 requires）" in message
        assert "请一并从 XADMIN_APPS 摘除 demo、team" in message
        assert "关闭 demo-seed 条件装配" in message
        assert message.endswith("或保留 ai、message")


class TestOptionalRequiresOfficialKind:
    def test_third_party_optional_manifest_reports_102(self, tmp_path):
        path = _write_manifest(tmp_path / "acme", "acme", ASSEMBLY_OPTIONAL, kind="third-party")
        problems = validate_package_manifest(load_package_manifest(path))

        assert [(problem.code, problem.package) for problem in problems] == [("XADM-PKG-102", "acme")]
        assert "backend.assembly='optional' 仅允许 kind=official" in problems[0].message
        assert "manual + XADMIN_APPS" in problems[0].message

    def test_official_optional_manifest_validates_cleanly(self, packages):
        optional = [package for package in packages if package.backend.assembly == ASSEMBLY_OPTIONAL]

        assert [package.id for package in optional] == ["ai", "message"]
        for package in optional:
            assert package.kind == "official"
            assert validate_package_manifest(package) == []

    @pytest.mark.parametrize(("kind", "assembly"), [("third-party", ASSEMBLY_MANUAL), ("official", ASSEMBLY_CORE)])
    def test_other_kind_and_assembly_combinations_stay_valid(self, tmp_path, kind, assembly):
        path = _write_manifest(tmp_path / "acme", "acme", assembly, kind=kind)

        assert validate_package_manifest(load_package_manifest(path)) == []

    def test_third_party_optional_manifest_fails_official_loading_with_102(self, tmp_path):
        path = _write_manifest(tmp_path / "acme", "acme", ASSEMBLY_OPTIONAL, kind="third-party")

        with pytest.raises(PackageManifestError) as exc_info:
            load_official_packages(tmp_path, official_ids={"acme"})

        assert exc_info.value.code == "XADM-PKG-102"
        assert str(path) in str(exc_info.value)
        assert "仅允许 kind=official" in str(exc_info.value)

    def test_package_schema_enum_matches_manifest_fields(self):
        schema = json.loads(PACKAGE_SCHEMA.read_text(encoding="utf-8"))

        assert set(schema["properties"]["backend"]["properties"]["assembly"]["enum"]) == set(ASSEMBLIES)
        assert ASSEMBLY_OPTIONAL in ASSEMBLIES

    def test_package_schema_accepts_optional_assembly(self, tmp_path):
        validator = jsonschema.Draft202012Validator(json.loads(PACKAGE_SCHEMA.read_text(encoding="utf-8")))
        payload = json.loads(_write_manifest(tmp_path / "ai", "ai", ASSEMBLY_OPTIONAL).read_text(encoding="utf-8"))

        assert list(validator.iter_errors(payload)) == []
        payload["backend"]["assembly"] = "bogus"
        assert list(validator.iter_errors(payload))


class TestSettingsAssembly:
    @pytest.fixture
    def config_stub(self, monkeypatch, project_dir):
        stub = SimpleNamespace(DEBUG=False, DEBUG_DEV=False)
        monkeypatch.setattr(apps_module, "CONFIG", stub)
        monkeypatch.setattr(apps_module, "PROJECT_DIR", str(project_dir))
        monkeypatch.delenv(apps_module.AUTO_DEMO_SEED_ENV, raising=False)
        monkeypatch.delenv(apps_module.AUTO_DAPHNE_ENV, raising=False)
        return stub

    def test_build_installed_apps_passes_roster_through(self, config_stub):
        with_ai = apps_module.build_installed_apps([])
        without_ai = apps_module.build_installed_apps([], ["ai"])

        assert _app_config("ai") in with_ai
        assert _app_config("ai") not in without_ai
        assert _app_config("message") in without_ai
        assert _app_config("message") not in apps_module.build_installed_apps([], ["message"])
        # 空名单与省略名单三者逐项一致（默认装配不因新参数而变）
        assert apps_module.build_installed_apps([], []) == with_ai
        assert apps_module.build_installed_apps([], None) == with_ai

    def test_build_installed_apps_logs_detached_packages(self, config_stub, monkeypatch):
        recorded = []
        monkeypatch.setattr(apps_module, "logger", SimpleNamespace(info=lambda *args: recorded.append(args)))

        apps_module.build_installed_apps([], ["ai", "message"])

        assert any("PACKAGE_DISABLE 摘除官方包" in args[0] and args[1] == "ai、message" for args in recorded)

    def test_build_installed_apps_propagates_improperly_configured(self, config_stub):
        with pytest.raises(ImproperlyConfigured, match="含未知官方包：ghost"):
            apps_module.build_installed_apps([], ["ghost"])

    def test_package_disable_is_forwarded_from_config(self):
        from server.conf import Config
        from server.const import CONFIG
        from server.settings import base as settings_base

        assert Config.defaults["PACKAGE_DISABLE"] == []
        assert settings_base.PACKAGE_DISABLE == CONFIG.PACKAGE_DISABLE


class TestShippedPackagesAnchor:
    def test_shipped_optional_packages_match_the_released_roster(self, shipped):
        # 有意的现状锚点：放行 / 回收一个可摘除官方包（把某份清单的 backend.assembly 改为 optional）时，
        # 必须有意识地更新这份名单与「未被放行的包逐一被拒绝」的断言，并核对其余包的 requires 冲突。
        assert [package.id for package in shipped if package.backend.assembly == ASSEMBLY_OPTIONAL] == [
            "ai",
            "approval",
            "message",
            "datamask",
            "dataset",
            "integrations",
            "ldap",
            "plugin_market",
            "open_platform",
            "ops_monitor",
        ]
        assert len(shipped) == 22

    @pytest.mark.parametrize("xadmin_apps", [[], ["demo"], ["my_ext"]])
    @pytest.mark.parametrize("debug", [False, True])
    @pytest.mark.parametrize("empty", [None, (), []])
    def test_empty_roster_keeps_shipped_assembly_identical(self, shipped, xadmin_apps, debug, empty):
        assert assemble_installed_apps(shipped, xadmin_apps, debug=debug, disabled_packages=empty) == (
            assemble_installed_apps(shipped, xadmin_apps, debug=debug)
        )

    def test_shipped_installed_apps_snapshot_is_unchanged(self, monkeypatch):
        monkeypatch.setattr(apps_module, "CONFIG", SimpleNamespace(DEBUG=False, DEBUG_DEV=False))
        monkeypatch.delenv(apps_module.AUTO_DEMO_SEED_ENV, raising=False)
        monkeypatch.delenv(apps_module.AUTO_DAPHNE_ENV, raising=False)

        snapshot = apps_module.build_installed_apps([])
        assert len(snapshot) == len(set(snapshot))
        assert apps_module.build_installed_apps([], []) == snapshot
        assert apps_module.build_installed_apps([], None) == snapshot

    def test_shipped_package_roster_accepts_only_released_optional_packages(self, shipped):
        optional_ids = {package.id for package in shipped if package.backend.assembly == ASSEMBLY_OPTIONAL}
        assembled_by_default = {
            package.id for package in shipped if package.backend.assembly in (ASSEMBLY_CORE, ASSEMBLY_OPTIONAL)
        }
        requires = {package.id: tuple(package.requires) for package in shipped}
        coupled = {
            package_id
            for package_id in optional_ids
            if any(package_id in requires[other] for other in assembled_by_default if other != package_id)
        }
        for package in shipped:
            if package.id in optional_ids:
                if package.id in coupled:
                    # 被默认装配包 requires 依赖（如 approval ← dataset）：单摘必须装配期 fail-fast 并点名依赖方
                    with pytest.raises(ImproperlyConfigured, match="被已装配包 .* 依赖（清单 requires）"):
                        assemble_installed_apps(shipped, [], disabled_packages=[package.id])
                    continue
                result = assemble_installed_apps(shipped, [], disabled_packages=[package.id])
                assert result.disabled_package_ids == (package.id,)
                for config in package.backend.app_configs:
                    assert config not in result.core_app_configs
                continue
            with pytest.raises(
                ImproperlyConfigured, match=f"不可摘除包 {package.id}（assembly={package.backend.assembly}）"
            ):
                assemble_installed_apps(shipped, [], disabled_packages=[package.id])
        if coupled:
            # 耦合组连同其 requires 依赖方闭包一起摘除可正常装配
            closure, pending = set(coupled), list(coupled)
            while pending:
                current = pending.pop()
                for dependent in assembled_by_default:
                    if dependent != current and current in requires[dependent] and dependent not in closure:
                        closure.add(dependent)
                        pending.append(dependent)
            combo = assemble_installed_apps(shipped, [], disabled_packages=sorted(closure))
            assert set(combo.disabled_package_ids) == closure
        candidates = "、".join(sorted(optional_ids)) or "无"
        with pytest.raises(ImproperlyConfigured, match=f"含未知官方包：ghost；可摘除的包：{candidates}"):
            assemble_installed_apps(shipped, [], disabled_packages=["ghost"])
