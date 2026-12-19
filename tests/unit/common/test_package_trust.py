# -*- coding: utf-8 -*-
"""包信任等级（宿主判定）守护：TrustResolver 与默认解析器的 id / 路径 / 环境变量 / 容错。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings

from common.core.package import (
    OFFICIAL_PACKAGE_IDS,
    OFFICIAL_PACKAGES_ENV,
    PackageManifest,
    TrustLevel,
    TrustResolver,
    default_trust_resolver,
    resolve_trust_level,
)


def _manifest(package_id="evil", *, kind="official", root=None, permissions=("data.read",)):
    return SimpleNamespace(
        id=package_id,
        kind=kind,
        permissions=tuple(permissions),
        root=root if root is not None else Path(),
    )


def _write_manifest(directory: Path, package_id: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "schemaVersion": 2,
        "id": package_id,
        "name": package_id,
        "version": "1.0.0",
        "kind": "official",
        "backend": {
            "apps": [package_id],
            "appConfigs": [f"{package_id}.apps.AppConfig"],
            "assembly": "manual",
            "order": 10,
        },
    }
    path = directory / "xadmin.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class TestTrustResolver:
    def test_self_declared_official_kind_stays_unverified(self):
        resolver = TrustResolver()
        assert resolver.resolve(_manifest(kind="official")) is TrustLevel.UNVERIFIED
        assert resolver.resolve(_manifest(kind="third-party")) is TrustLevel.UNVERIFIED

    def test_official_ids_resolve_builtin(self):
        resolver = TrustResolver(official_ids={"demo"})
        assert resolver.resolve(_manifest("demo")) is TrustLevel.BUILTIN
        assert resolver.resolve(_manifest("other")) is TrustLevel.UNVERIFIED
        assert resolver.official_ids == frozenset({"demo"})

    def test_official_paths_resolve_builtin(self, tmp_path):
        official_dir = tmp_path / "official"
        official_dir.mkdir()
        resolver = TrustResolver(official_paths=[tmp_path])
        assert resolver.resolve(_manifest("pkg", root=official_dir)) is TrustLevel.BUILTIN
        assert resolver.resolve(_manifest("pkg", root=official_dir / "nested")) is TrustLevel.BUILTIN
        assert resolver.resolve(_manifest("pkg", root=tmp_path.parent / "outside")) is TrustLevel.UNVERIFIED
        assert resolver.resolve(_manifest("pkg", root=tmp_path)) is TrustLevel.BUILTIN
        assert resolver.official_paths == (tmp_path.resolve(),)

    def test_official_path_requires_official_id_when_ids_configured(self, tmp_path):
        resolver = TrustResolver(official_ids={"demo"}, official_paths=[tmp_path])
        assert resolver.resolve(_manifest("demo", root=tmp_path)) is TrustLevel.BUILTIN
        assert resolver.resolve(_manifest("evil", root=tmp_path)) is TrustLevel.UNVERIFIED
        assert resolver.resolve(_manifest("", root=tmp_path)) is TrustLevel.UNVERIFIED

    def test_official_paths_ignore_empty_and_dot_root(self):
        resolver = TrustResolver(official_paths=[Path(".")])
        assert resolver.resolve(_manifest("pkg", root=Path())) is TrustLevel.UNVERIFIED
        assert resolver.resolve(_manifest("pkg", root=Path("."))) is TrustLevel.UNVERIFIED
        assert resolver.resolve(_manifest("pkg", root=None)) is TrustLevel.UNVERIFIED

    def test_official_paths_without_config_never_match(self, tmp_path):
        resolver = TrustResolver()
        assert resolver.resolve(_manifest("pkg", root=tmp_path)) is TrustLevel.UNVERIFIED

    def test_verified_ids_resolve_verified(self):
        resolver = TrustResolver(verified_ids={"partner"})
        assert resolver.resolve(_manifest("partner")) is TrustLevel.VERIFIED
        assert resolver.resolve(_manifest("unknown")) is TrustLevel.UNVERIFIED

    def test_official_id_wins_over_verified_id(self):
        resolver = TrustResolver(official_ids={"demo"}, verified_ids={"demo"})
        assert resolver.resolve(_manifest("demo")) is TrustLevel.BUILTIN

    def test_missing_id_or_non_string_fields_do_not_match(self):
        resolver = TrustResolver(official_ids={"demo"}, verified_ids={"partner"})
        assert resolver.resolve(SimpleNamespace()) is TrustLevel.UNVERIFIED
        assert resolver.resolve(SimpleNamespace(id=None, root=None)) is TrustLevel.UNVERIFIED


class TestDefaultTrustResolver:
    def test_collects_official_ids_and_paths_from_project_dir(self, tmp_path):
        official_dir = tmp_path / "demo"
        _write_manifest(official_dir, "demo")
        broken = tmp_path / "broken"
        broken.mkdir()
        (broken / "xadmin.json").write_text("{not json", encoding="utf-8")

        resolver = default_trust_resolver(tmp_path)
        assert "demo" in resolver.official_ids
        assert "broken" not in resolver.official_ids
        assert official_dir.resolve() in resolver.official_paths
        assert broken.resolve() not in resolver.official_paths
        assert resolver.resolve(_manifest("demo", kind="third-party", root=official_dir)) is TrustLevel.BUILTIN
        assert resolver.resolve(_manifest("evil", root=official_dir)) is TrustLevel.UNVERIFIED
        # 同名 id 的第三方清单（不在官方目录）不得凭自声明 id 提权
        assert resolver.resolve(_manifest("demo", kind="official")) is TrustLevel.UNVERIFIED
        assert resolver.resolve(_manifest("demo", kind="official", root=tmp_path / "elsewhere")) is (
            TrustLevel.UNVERIFIED
        )

    def test_third_party_manifest_in_project_root_is_not_official(self, tmp_path):
        third_party_dir = tmp_path / "thirdparty_notes"
        _write_manifest(third_party_dir, "thirdparty_notes")

        resolver = default_trust_resolver(tmp_path)
        assert "thirdparty_notes" not in resolver.official_ids
        assert third_party_dir.resolve() not in resolver.official_paths
        assert resolver.official_ids == frozenset()
        assert resolver.official_paths == ()
        assert (
            resolver.resolve(_manifest("thirdparty_notes", kind="official", root=third_party_dir))
            is TrustLevel.UNVERIFIED
        )

    def test_allowlisted_official_in_workspace_layout_is_recognized(self, tmp_path):
        official_dir = tmp_path / "packages" / "xadmin-ai" / "ai"
        _write_manifest(official_dir, "ai")

        resolver = default_trust_resolver(tmp_path)
        assert "ai" in resolver.official_ids
        assert official_dir.resolve() in resolver.official_paths
        assert resolver.resolve(_manifest("ai", kind="third-party")) is TrustLevel.UNVERIFIED
        assert resolver.resolve(_manifest("ai", kind="third-party", root=official_dir)) is TrustLevel.BUILTIN

    def test_non_official_id_inside_official_directory_is_not_builtin(self, tmp_path):
        official_dir = tmp_path / "demo"
        _write_manifest(official_dir, "evil")

        resolver = default_trust_resolver(tmp_path)
        assert "evil" not in resolver.official_ids
        assert "demo" not in resolver.official_ids
        assert official_dir.resolve() not in resolver.official_paths
        assert resolver.resolve(_manifest("evil", kind="official", root=official_dir)) is TrustLevel.UNVERIFIED

    def test_broken_allowlisted_manifest_is_not_trusted(self, tmp_path):
        official_dir = tmp_path / "demo"
        official_dir.mkdir()
        (official_dir / "xadmin.json").write_text("{not json", encoding="utf-8")

        resolver = default_trust_resolver(tmp_path)
        assert resolver.official_ids == frozenset()
        assert official_dir.resolve() not in resolver.official_paths
        assert resolver.resolve(_manifest("demo", kind="official", root=official_dir)) is TrustLevel.UNVERIFIED

    def test_official_allowlist_does_not_contain_third_party_candidates(self):
        assert len(OFFICIAL_PACKAGE_IDS) == 18
        assert "thirdparty_notes" not in OFFICIAL_PACKAGE_IDS

    def test_env_var_appends_official_ids(self, tmp_path, monkeypatch):
        monkeypatch.setenv(OFFICIAL_PACKAGES_ENV, " alpha , beta ,")
        resolver = default_trust_resolver(tmp_path)
        assert {"alpha", "beta"} <= resolver.official_ids
        assert "alpha" not in resolver.path_bound_ids
        assert resolver.resolve(_manifest("alpha", kind="third-party")) is TrustLevel.BUILTIN
        assert (
            resolver.resolve(_manifest("alpha", kind="third-party", root=tmp_path / "elsewhere")) is TrustLevel.BUILTIN
        )

    def test_env_var_empty_does_not_break(self, tmp_path, monkeypatch):
        monkeypatch.delenv(OFFICIAL_PACKAGES_ENV, raising=False)
        resolver = default_trust_resolver(tmp_path)
        assert resolver.official_ids == frozenset()
        assert resolver.official_paths == ()

    def test_default_resolver_recognizes_builtin_official_packages(self):
        project_dir = getattr(settings, "PROJECT_DIR", None)
        if not project_dir:
            pytest.skip("当前测试档未提供 PROJECT_DIR")
        resolver = default_trust_resolver()
        assert "demo" in resolver.official_ids
        assert resolver.resolve(_manifest("demo", kind="third-party")) is TrustLevel.UNVERIFIED
        assert (
            resolver.resolve(
                _manifest("demo", kind="third-party", root=Path(project_dir) / "packages" / "xadmin-demo" / "demo")
            )
            is TrustLevel.BUILTIN
        )
        assert resolver.resolve(_manifest("demo", kind="third-party", root=Path(project_dir) / "demo")) is (
            TrustLevel.UNVERIFIED
        )

    def test_missing_project_dir_returns_empty_resolver(self, tmp_path):
        resolver = default_trust_resolver(tmp_path / "missing")
        assert resolver.official_ids == frozenset()
        assert resolver.official_paths == ()
        assert resolver.resolve(_manifest("demo")) is TrustLevel.UNVERIFIED

    def test_resolve_trust_level_helper(self, tmp_path):
        official_dir = tmp_path / "demo"
        _write_manifest(official_dir, "demo")
        resolver = default_trust_resolver(tmp_path)
        assert resolve_trust_level(_manifest("demo", root=official_dir), resolver) is TrustLevel.BUILTIN
        assert resolve_trust_level(_manifest("demo"), resolver) is TrustLevel.UNVERIFIED
        assert resolve_trust_level(_manifest("evil")) is TrustLevel.UNVERIFIED

    def test_with_extra_preserves_path_bound_official_ids(self, tmp_path):
        official_dir = tmp_path / "demo"
        _write_manifest(official_dir, "demo")
        resolver = default_trust_resolver(tmp_path).with_extra(official_ids={"acme_extra"})
        assert resolver.resolve(_manifest("acme_extra", root=tmp_path / "elsewhere")) is TrustLevel.BUILTIN
        assert resolver.resolve(_manifest("demo", root=official_dir)) is TrustLevel.BUILTIN
        assert resolver.resolve(_manifest("demo", root=tmp_path / "elsewhere")) is TrustLevel.UNVERIFIED

    def test_real_manifest_object_is_supported(self, tmp_path):
        manifest = PackageManifest(
            id="evil",
            name="Evil",
            version="1.0.0",
            kind="official",
            permissions=("data.read",),
            root=tmp_path,
        )
        resolver = default_trust_resolver(tmp_path / "missing")
        assert resolver.resolve(manifest) is TrustLevel.UNVERIFIED
