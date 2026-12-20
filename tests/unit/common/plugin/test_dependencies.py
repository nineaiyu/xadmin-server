# -*- coding: utf-8 -*-
"""插件依赖求解（common.core.plugin.dependencies）单元测试。"""

import json

import pytest

from common.core.package import PackageManifest
from common.core.plugin.dependencies import (
    CODE_COMPATIBILITY,
    CODE_CYCLE,
    CODE_DEPENDENCY,
    CODE_DUPLICATE_APP,
    CODE_DUPLICATE_PACKAGE,
    CODE_INVALID_CONSTRAINT,
    DependencyProblem,
    DependencyResolution,
    PluginDependencyResolver,
    load_order,
    manifest_from_mapping,
    resolve_plugin_order,
)


def _pkg(package_id, version="1.0.0", requires=(), host="", sdk="", apps=()):
    data = {"id": package_id, "version": version, "requires": list(requires)}
    if host:
        data["host"] = host
    if sdk:
        data["sdk"] = {"backend": sdk}
    if apps:
        data["backend"] = {"apps": list(apps)}
    return data


def _codes(resolution):
    return [problem.code for problem in resolution.problems]


class TestOrdering:
    def test_empty_input(self):
        resolution = resolve_plugin_order([])
        assert resolution == DependencyResolution(order=(), problems=(), missing=(), cycles=())
        assert resolution.ok is True

    def test_single_manifest_not_iterable_is_accepted(self):
        resolution = resolve_plugin_order(_pkg("solo"))
        assert resolution.ok is True
        assert resolution.order == ("solo",)

    def test_no_dependencies_sorted_by_id(self):
        resolution = resolve_plugin_order([_pkg("gamma"), _pkg("alpha"), _pkg("beta")])
        assert resolution.order == ("alpha", "beta", "gamma")
        assert resolution.ok

    def test_chain_dependency_ordered_first(self):
        manifests = [
            _pkg("app", requires=["core"]),
            _pkg("core", requires=["base"]),
            _pkg("base"),
        ]
        resolution = resolve_plugin_order(manifests)
        assert resolution.order == ("base", "core", "app")
        assert resolution.problems == ()

    def test_diamond_dependency(self):
        manifests = [
            _pkg("app", requires=["left", "right"]),
            _pkg("right", requires=["shared"]),
            _pkg("left", requires=["shared"]),
            _pkg("shared"),
        ]
        resolution = resolve_plugin_order(manifests)
        assert resolution.order == ("shared", "left", "right", "app")
        assert resolution.ok

    def test_optional_version_specifier_satisfied(self):
        manifests = [_pkg("app", requires=["lib>=1.0,<2"]), _pkg("lib", version="1.5.0")]
        resolution = resolve_plugin_order(manifests)
        assert resolution.ok
        assert resolution.order == ("lib", "app")

    def test_paths_and_objects_are_accepted(self, tmp_path):
        first = tmp_path / "base"
        first.mkdir()
        (first / "xadmin.json").write_text(
            json.dumps({"schemaVersion": 2, "id": "base", "name": "Base", "version": "1.0.0"}),
            encoding="utf-8",
        )
        manifest = PackageManifest(id="app", name="App", version="1.0.0", requires=("base>=1.0",))
        resolution = resolve_plugin_order([manifest, first])
        assert resolution.ok
        assert resolution.order == ("base", "app")

    def test_mapping_conversion_keeps_requires_host_sdk_apps(self):
        manifest = manifest_from_mapping(
            {
                "id": "demo",
                "version": "1.2.0",
                "requires": ["core>=1"],
                "host": ">=5",
                "sdk": {"backend": ">=1"},
                "backend": {"apps": ["demo"]},
            }
        )
        assert manifest.id == "demo"
        assert manifest.name == "demo"
        assert manifest.requires == ("core>=1",)
        assert manifest.host == ">=5"
        assert manifest.sdk_backend == ">=1"
        assert manifest.backend.apps == ("demo",)

    def test_mapping_missing_id_or_version_raises(self):
        with pytest.raises(ValueError, match="id"):
            manifest_from_mapping({"version": "1.0.0"})
        with pytest.raises(ValueError, match="version"):
            manifest_from_mapping({"id": "demo"})

    def test_mapping_invalid_field_types_raise(self):
        with pytest.raises(ValueError, match="requires"):
            manifest_from_mapping({"id": "demo", "version": "1.0.0", "requires": "dep"})
        with pytest.raises(ValueError, match="backend"):
            manifest_from_mapping({"id": "demo", "version": "1.0.0", "backend": "app"})
        with pytest.raises(ValueError, match="sdk"):
            manifest_from_mapping({"id": "demo", "version": "1.0.0", "sdk": 1})

    def test_unsupported_source_type_raises(self):
        with pytest.raises(TypeError):
            resolve_plugin_order([123])


class TestProblems:
    def test_missing_dependency(self):
        resolution = resolve_plugin_order([_pkg("app", requires=["absent"])])
        assert resolution.ok is False
        assert resolution.order == ("app",)
        assert resolution.missing == ("absent",)
        assert [problem.code for problem in resolution.problems] == [CODE_DEPENDENCY]
        problem = resolution.problems[0]
        assert isinstance(problem, DependencyProblem)
        assert problem.package == "app"
        assert "absent" in problem.message
        assert "缺失" in problem.message

    def test_version_constraint_not_satisfied(self):
        manifests = [_pkg("app", requires=["lib>=2.0"]), _pkg("lib", version="1.0.0")]
        resolution = resolve_plugin_order(manifests)
        assert resolution.ok is False
        assert resolution.missing == ()
        assert len(resolution.problems) == 1
        problem = resolution.problems[0]
        assert problem.code == CODE_DEPENDENCY
        assert problem.package == "app"
        assert "lib" in problem.message
        assert resolution.order == ("app", "lib")

    def test_invalid_requires_format_and_specifier(self):
        manifests = [
            _pkg("bad-format", requires=["Not A Requirement"]),
            _pkg("bad-spec", requires=["lib==bad"]),
            _pkg("lib"),
        ]
        resolution = resolve_plugin_order(manifests)
        assert resolution.ok is False
        by_package = {problem.package: problem for problem in resolution.problems}
        assert set(by_package) == {"bad-format", "bad-spec"}
        assert by_package["bad-format"].code == CODE_DEPENDENCY
        assert by_package["bad-spec"].code == CODE_DEPENDENCY

    def test_duplicate_package_id(self):
        manifests = [_pkg("dup", requires=["lib"]), _pkg("lib"), _pkg("dup", requires=[])]
        resolution = resolve_plugin_order(manifests)
        assert resolution.order == ("lib", "dup")
        duplicate_problems = [problem for problem in resolution.problems if problem.code == CODE_DUPLICATE_PACKAGE]
        assert len(duplicate_problems) == 1
        assert duplicate_problems[0].package == "dup"
        assert "重复" in duplicate_problems[0].message

    def test_duplicate_backend_apps(self):
        manifests = [_pkg("one", apps=["shared"]), _pkg("two", apps=["shared"])]
        resolution = resolve_plugin_order(manifests)
        assert _codes(resolution) == [CODE_DUPLICATE_APP]
        problem = resolution.problems[0]
        assert problem.package == "two"
        assert "shared" in problem.message

    def test_host_and_sdk_constraints(self):
        manifests = [_pkg("app", host=">=5,<6", sdk=">=1,<2")]
        incompatible = resolve_plugin_order(manifests, host_version="4.2.0", sdk_version="1.0")
        assert _codes(incompatible) == [CODE_COMPATIBILITY]
        assert "host" in incompatible.problems[0].message

        incompatible_sdk = resolve_plugin_order(manifests, host_version="5.1.0", sdk_version="2.0")
        assert _codes(incompatible_sdk) == [CODE_COMPATIBILITY]
        assert "sdk.backend" in incompatible_sdk.problems[0].message

        compatible = resolve_plugin_order(manifests, host_version="5.1.0", sdk_version="1.2")
        assert compatible.ok
        assert compatible.order == ("app",)

    def test_invalid_host_constraint(self):
        resolution = resolve_plugin_order([_pkg("app", host=">>>")], host_version="5.1.0")
        assert _codes(resolution) == [CODE_INVALID_CONSTRAINT]

    def test_invalid_current_version_for_constraint(self):
        resolution = resolve_plugin_order([_pkg("app", host=">=5")], host_version="not-a-version")
        assert _codes(resolution) == [CODE_COMPATIBILITY]

    def test_manifest_load_failure_reported(self, tmp_path):
        missing = tmp_path / "missing-dir"
        resolution = resolve_plugin_order([missing])
        assert resolution.ok is False
        assert resolution.problems[0].code == "XADM-PKG-101"
        assert "清单加载失败" in resolution.problems[0].message

    def test_mapping_error_reported_as_manifest_problem(self):
        resolution = resolve_plugin_order([{"id": "demo"}])
        assert resolution.ok is False
        assert resolution.problems[0].code == "XADM-PKG-101"


class TestCycles:
    def test_package_cycle_code_is_213(self):
        assert CODE_CYCLE == "XADM-PKG-213"

    def test_two_node_cycle_reported_and_stripped(self):
        manifests = [_pkg("a", requires=["b"]), _pkg("b", requires=["a"])]
        resolution = resolve_plugin_order(manifests)
        assert resolution.ok is False
        assert resolution.order == ()
        assert resolution.cycles == (("a", "b"),)
        assert _codes(resolution) == [CODE_CYCLE]
        message = resolution.problems[0].message
        assert "a -> b -> a" in message

    def test_cycle_keeps_independent_nodes(self):
        manifests = [
            _pkg("a", requires=["b"]),
            _pkg("b", requires=["a"]),
            _pkg("c"),
            _pkg("d", requires=["c"]),
            _pkg("e", requires=["a"]),
        ]
        resolution = resolve_plugin_order(manifests)
        assert resolution.order == ("c", "d")
        assert resolution.cycles == (("a", "b"),)
        assert resolution.problems[0].code == CODE_CYCLE

    def test_self_cycle(self):
        resolution = resolve_plugin_order([_pkg("self", requires=["self"])])
        assert resolution.ok is False
        assert resolution.cycles == (("self",),)
        assert "self -> self" in resolution.problems[0].message

    def test_three_node_cycle_deterministic(self):
        manifests = [
            _pkg("a", requires=["b"]),
            _pkg("b", requires=["c"]),
            _pkg("c", requires=["a"]),
        ]
        first = resolve_plugin_order(manifests)
        second = resolve_plugin_order(manifests)
        assert first.cycles == (("a", "b", "c"),)
        assert first == second


class TestResolverHelpers:
    def test_resolver_is_reusable_and_exposes_order(self):
        resolver = PluginDependencyResolver([_pkg("a", requires=["b"]), _pkg("b")], host_version="5.1.0")
        first = resolver.resolve()
        second = resolver.resolve()
        assert first.ok and second.ok
        assert first.order == ("b", "a")
        assert resolver.order() == ("b", "a")
        assert resolver.host_version == "5.1.0"
        assert len(resolver.sources) == 2

    def test_load_order_delegates_to_resolution(self):
        assert load_order([_pkg("a", requires=["b"]), _pkg("b")]) == ("b", "a")

    def test_problem_order_is_deterministic(self):
        manifests = [
            _pkg("z", requires=["missing-z"]),
            _pkg("a", requires=["missing-a"]),
            _pkg("m", requires=["lib>=9"]),
            _pkg("lib", version="1.0.0"),
        ]
        first = resolve_plugin_order(manifests)
        second = resolve_plugin_order(list(reversed(manifests)))
        assert first.problems == second.problems
        assert first.missing == ("missing-a", "missing-z")
        assert first.order == ("a", "lib", "m", "z")
