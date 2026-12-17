# -*- coding: utf-8 -*-
"""包信任等级（宿主判定）守护：TrustResolver 与默认解析器的 id / 路径 / 环境变量 / 容错。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings

from common.core.package import (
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
        assert official_dir.resolve() in resolver.official_paths
        assert resolver.resolve(_manifest("demo", kind="third-party")) is TrustLevel.BUILTIN
        assert resolver.resolve(_manifest("evil", root=official_dir)) is TrustLevel.BUILTIN

    def test_env_var_appends_official_ids(self, tmp_path, monkeypatch):
        monkeypatch.setenv(OFFICIAL_PACKAGES_ENV, " alpha , beta ,")
        resolver = default_trust_resolver(tmp_path)
        assert {"alpha", "beta"} <= resolver.official_ids
        assert resolver.resolve(_manifest("alpha", kind="third-party")) is TrustLevel.BUILTIN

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
        assert resolver.resolve(_manifest("demo", kind="third-party")) is TrustLevel.BUILTIN

    def test_missing_project_dir_returns_empty_resolver(self, tmp_path):
        resolver = default_trust_resolver(tmp_path / "missing")
        assert resolver.official_ids == frozenset()
        assert resolver.official_paths == ()
        assert resolver.resolve(_manifest("demo")) is TrustLevel.UNVERIFIED

    def test_resolve_trust_level_helper(self, tmp_path):
        _write_manifest(tmp_path / "demo", "demo")
        resolver = default_trust_resolver(tmp_path)
        assert resolve_trust_level(_manifest("demo"), resolver) is TrustLevel.BUILTIN
        assert resolve_trust_level(_manifest("evil")) is TrustLevel.UNVERIFIED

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
