# -*- coding: utf-8 -*-
"""``doctor --plugin`` 插件自检分支守护（只消费 v2 ``xadmin.json`` 清单）。

三条主分支：合法插件（逐项通过 / 无失败）、清单合法但未注册进 ``XADMIN_APPS``
（失败 + 修复命令）、清单本身坏了（失败 + 修复命令）。全部用临时目录里的
探针插件，不依赖仓库里是否装了真插件。
"""

import json
from io import StringIO

import pytest
from django.conf import settings
from django.core.management import call_command

# doctor 的迁移检查要读 django_migrations，必须允许 DB 访问
pytestmark = pytest.mark.django_db

VALID_PACKAGE_MANIFEST = {
    "schemaVersion": 2,
    "id": "probe_package",
    "name": "Probe Package",
    "version": "0.1.0",
    "kind": "third-party",
    "host": ">=6.0,<7",
    "backend": {"apps": ["probe_package"]},
    "frontend": {"mode": "bundled", "extensions": "probe-ext"},
    "contracts": {"provides": [{"name": "guarded_models", "version": "1"}]},
    "modules": [{"id": "probe_package", "level": "optional"}],
    "seeds": ["seeds"],
}


@pytest.fixture
def make_package_plugin(tmp_path, monkeypatch):
    """写一个带 v2 ``xadmin.json`` 的可导入探针插件，返回包目录。"""

    def _make(package="probe_package", with_seeds=False, **overrides):
        directory = tmp_path / package
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "__init__.py").write_text("", encoding="utf-8")
        payload = {**VALID_PACKAGE_MANIFEST, "id": package, "backend": {"apps": [package]}, **overrides}
        payload = {key: value for key, value in payload.items() if value is not None}
        (directory / "xadmin.json").write_text(json.dumps(payload), encoding="utf-8")
        if with_seeds:
            seeds = directory / "seeds"
            seeds.mkdir()
            (seeds / "manifest.json").write_text(
                json.dumps({"version": 1, "app": package, "files": []}), encoding="utf-8"
            )
        monkeypatch.syspath_prepend(str(tmp_path))
        return directory

    return _make


def _run_plugin_expecting_exit(plugin_id):
    out = StringIO()
    with pytest.raises(SystemExit):
        call_command("doctor", "--plugin", plugin_id, stdout=out)
    return out.getvalue()


class TestValidPackageManifest:
    def test_all_checks_pass(self, make_package_plugin, monkeypatch, tmp_path):
        client = tmp_path / "client"
        (client / "src" / "extensions" / "probe-ext").mkdir(parents=True)
        monkeypatch.setenv("XADMIN_CLIENT_DIR", str(client))
        make_package_plugin(package="doctor_probe_v2_ok", with_seeds=True)
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_v2_ok"])

        class _EntryPoint:
            name = "guarded_models"
            value = "doctor_probe_v2_ok.providers:guarded_models"

        monkeypatch.setattr("importlib.metadata.entry_points", lambda **kwargs: [_EntryPoint()])

        out = StringIO()
        call_command("doctor", "--plugin", "doctor_probe_v2_ok", stdout=out)
        output = out.getvalue()

        assert "插件自检：doctor_probe_v2_ok" in output
        assert "Probe Package 0.1.0" in output
        assert "已注册进 XADMIN_APPS" in output
        assert "插件未提供迁移目录（无需迁移）" in output
        assert "seeds/manifest.json 就位" in output
        assert "src/extensions/probe-ext 已就位" in output
        assert "1 个契约已提供" in output
        assert "失败 0" in output

    def test_manifest_checks_only_that_plugin(self, make_package_plugin, monkeypatch):
        """--plugin 只跑插件检查并退出：不得输出常规自检项。"""
        make_package_plugin(package="doctor_probe_only")
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_only"])

        out = StringIO()
        call_command("doctor", "--plugin", "doctor_probe_only", stdout=out)
        output = out.getvalue()

        assert "环境自检" not in output
        assert "数据库" not in output
        assert "插件自检" in output

    def test_xadmin_json_preferred_over_plugin_json(self, make_package_plugin, monkeypatch):
        directory = make_package_plugin(package="doctor_probe_v2_priority")
        legacy = {
            "id": "doctor_probe_v2_priority",
            "name": "Old Plugin",
            "version": "0.1.0",
            "apps": ["doctor_probe_v2_priority"],
        }
        (directory / "plugin.json").write_text(json.dumps(legacy), encoding="utf-8")
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_v2_priority"])

        out = StringIO()
        call_command("doctor", "--plugin", "doctor_probe_v2_priority", stdout=out)
        output = out.getvalue()

        assert "Probe Package 0.1.0" in output
        assert "Old Plugin" not in output


class TestUnregisteredPackageManifest:
    def test_fails_with_registration_fix(self, make_package_plugin, monkeypatch):
        make_package_plugin(package="doctor_probe_v2_unregistered")
        monkeypatch.setattr(settings, "XADMIN_APPS", [])

        output = _run_plugin_expecting_exit("doctor_probe_v2_unregistered")

        assert "未写入 settings.XADMIN_APPS" in output
        assert "config.yml" in output
        assert "[❌]" in output


class TestBrokenPackageManifest:
    def test_unparsable_manifest_reports_code(self, tmp_path, monkeypatch):
        directory = tmp_path / "doctor_probe_v2_broken"
        directory.mkdir()
        (directory / "__init__.py").write_text("", encoding="utf-8")
        (directory / "xadmin.json").write_text("{not json", encoding="utf-8")
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_v2_broken"])

        output = _run_plugin_expecting_exit("doctor_probe_v2_broken")

        assert "无法解析" in output
        assert "XADM-PKG-101" in output

    def test_invalid_manifest_fields_report_code(self, make_package_plugin, monkeypatch):
        make_package_plugin(package="doctor_probe_v2_host", host=">=9,<10")
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_v2_host"])

        output = _run_plugin_expecting_exit("doctor_probe_v2_host")

        assert "XADM-PKG-206" in output
        assert "失败 0" not in output

    def test_unknown_plugin_reports_missing_manifest(self):
        output = _run_plugin_expecting_exit("no_such_plugin_package_xyz")

        assert "未找到" in output
        assert "xadmin.json" in output
        assert "[❌]" in output


class TestFrontendExtension:
    def test_missing_extension_only_warns(self, make_package_plugin, monkeypatch, tmp_path):
        client = tmp_path / "client"
        (client / "src" / "extensions").mkdir(parents=True)
        monkeypatch.setenv("XADMIN_CLIENT_DIR", str(client))
        make_package_plugin(package="doctor_probe_frontend", frontend={"mode": "bundled", "extensions": "missing-ext"})
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_frontend"])

        out = StringIO()
        call_command("doctor", "--plugin", "doctor_probe_frontend", stdout=out)
        output = out.getvalue()

        assert "前端扩展目录不存在" in output
        assert "失败 0" in output  # 前端配套缺失只提示，不判失败

    def test_present_extension_passes(self, make_package_plugin, monkeypatch, tmp_path):
        client = tmp_path / "client"
        (client / "src" / "extensions" / "probe-ext").mkdir(parents=True)
        monkeypatch.setenv("XADMIN_CLIENT_DIR", str(client))
        make_package_plugin(package="doctor_probe_ext_ok", frontend={"mode": "bundled", "extensions": "probe-ext"})
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_ext_ok"])

        out = StringIO()
        call_command("doctor", "--plugin", "doctor_probe_ext_ok", stdout=out)
        output = out.getvalue()

        assert "src/extensions/probe-ext 已就位" in output


class TestContracts:
    def test_entry_point_and_ready_injected_contracts_both_count(self, make_package_plugin, monkeypatch):
        """清单的 contracts.provides 同时覆盖两条注入路径：entry point 声明 + ready() 已生效覆盖。"""

        import common.contracts as contracts

        make_package_plugin(
            package="doctor_probe_contract",
            contracts={
                "provides": [
                    {"name": "get_active_superuser_queryset", "version": "1"},
                    {"name": "guarded_models", "version": "1"},
                ]
            },
        )
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_contract"])

        class _EntryPoint:
            name = "get_active_superuser_queryset"
            value = "doctor_probe_contract.providers:get_active_superuser_queryset"

        def _ready_provider() -> set[str]:
            return set()

        _ready_provider.__module__ = "doctor_probe_contract.providers"
        monkeypatch.setattr("importlib.metadata.entry_points", lambda **kwargs: [_EntryPoint()])
        contracts.register_contract("guarded_models", _ready_provider)
        try:
            out = StringIO()
            call_command("doctor", "--plugin", "doctor_probe_contract", stdout=out)
            output = out.getvalue()
        finally:
            contracts.unregister_contract("guarded_models")

        assert "2 个契约已提供" in output
        assert "失败 0" in output

    def test_manifest_contract_without_provider_warns(self, make_package_plugin, monkeypatch):
        make_package_plugin(
            package="doctor_probe_contract_missing",
            contracts={"provides": [{"name": "guarded_models", "version": "1"}]},
        )
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_contract_missing"])
        monkeypatch.setattr("importlib.metadata.entry_points", lambda **kwargs: [])

        out = StringIO()
        call_command("doctor", "--plugin", "doctor_probe_contract_missing", stdout=out)
        output = out.getvalue()

        assert "清单声明但未检测到提供方" in output
        assert "guarded_models" in output
        assert "失败 0" in output  # 契约差异只提示，不判失败


class TestIsolationPrecondition:
    @staticmethod
    def _setup(monkeypatch, tmp_path, make_package_plugin, *, strict: str, wrapper: str = ""):
        from common.core.plugin import lifecycle_worker_env

        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", strict)
        if wrapper:
            monkeypatch.setenv("XADMIN_PLUGIN_WORKER_WRAPPER", wrapper)
        else:
            monkeypatch.delenv("XADMIN_PLUGIN_WORKER_WRAPPER", raising=False)
        monkeypatch.setenv("XADMIN_PLUGIN_WORKER_ISOLATION", "auto")
        monkeypatch.setattr(lifecycle_worker_env.shutil, "which", lambda name: None)
        monkeypatch.setattr(lifecycle_worker_env, "bwrap_available", lambda: False)
        monkeypatch.setattr("importlib.metadata.entry_points", lambda **kwargs: [])
        return make_package_plugin(package="doctor_probe_iso", sandbox={"mode": "subprocess"})

    def test_strict_without_isolation_blocks_third_party_subprocess(self, monkeypatch, tmp_path, make_package_plugin):
        from django.conf import settings

        self._setup(monkeypatch, tmp_path, make_package_plugin, strict="1")
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_iso"])
        output = _run_plugin_expecting_exit("doctor_probe_iso")
        assert "插件隔离前提" in output
        assert "effective=none" in output
        assert "kernel.apparmor_restrict_unprivileged_userns" in output
        assert "kernel.unprivileged_userns_clone" in output
        assert "XADMIN_PLUGIN_WORKER_WRAPPER" in output
        assert "xadmin package inprocess-opt-in doctor_probe_iso" in output
        assert "不要以 --privileged" in output
        assert "doctor --plugin doctor_probe_iso" in output

    def test_isolation_effective_does_not_false_positive(self, monkeypatch, tmp_path, make_package_plugin):
        from django.conf import settings

        from common.core.plugin import lifecycle_worker_env

        self._setup(monkeypatch, tmp_path, make_package_plugin, strict="1")
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_iso"])
        monkeypatch.setattr(lifecycle_worker_env, "bwrap_available", lambda: True)
        from common.core.plugin.lifecycle_worker_env import worker_isolation_status as real_status

        monkeypatch.setattr(
            lifecycle_worker_env,
            "worker_isolation_status",
            lambda: {
                **real_status(),
                "configured": "auto",
                "effective": "bwrap",
                "available": True,
                "probed": True,
                "probe_error": "",
            },
        )
        out = StringIO()
        call_command("doctor", "--plugin", "doctor_probe_iso", stdout=out)
        output = out.getvalue()
        assert "插件隔离前提" in output
        assert "effective=bwrap" in output
        assert "失败 0" in output

    def test_non_strict_and_inprocess_do_not_false_positive(self, monkeypatch, tmp_path, make_package_plugin):
        from django.conf import settings

        self._setup(monkeypatch, tmp_path, make_package_plugin, strict="0")
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_iso"])
        out = StringIO()
        call_command("doctor", "--plugin", "doctor_probe_iso", stdout=out)
        output = out.getvalue()
        assert "插件隔离前提" not in output
        assert "失败 0" in output

        inprocess_dir = make_package_plugin(package="doctor_probe_inprocess", sandbox={"mode": "inprocess"})
        assert inprocess_dir.is_dir()
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT_SECURITY", "1")
        monkeypatch.setattr(settings, "XADMIN_APPS", ["doctor_probe_inprocess"])
        out = StringIO()
        call_command("doctor", "--plugin", "doctor_probe_inprocess", stdout=out)
        assert "插件隔离前提" not in out.getvalue()


class TestUnimportableXadminApps:
    def test_unimportable_app_reports_recovery_paths(self, monkeypatch):
        from django.conf import settings

        monkeypatch.setattr(settings, "XADMIN_APPS", ["missing_doctor_plugin_xyz"])

        output = _run_plugin_expecting_exit("missing_doctor_plugin_xyz")

        assert "XADMIN_APPS 中的 app 无法导入：missing_doctor_plugin_xyz" in output
        assert "xadmin package install <插件目录>" in output
        assert "uv pip install -e <插件目录>" in output
        assert "xadmin package remove missing_doctor_plugin_xyz --confirm missing_doctor_plugin_xyz" in output

    def test_unimportable_app_uses_unrelated_label_when_target_differs(self, monkeypatch):
        from django.conf import settings

        monkeypatch.setattr(settings, "XADMIN_APPS", ["other_missing_app_xyz"])

        output = _run_plugin_expecting_exit("some_other_plugin")

        assert "XADMIN_APPS 中的 app 无法导入：other_missing_app_xyz" in output
        assert "xadmin package remove other_missing_app_xyz --confirm other_missing_app_xyz" in output
