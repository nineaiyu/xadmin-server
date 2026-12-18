# -*- coding: utf-8 -*-
"""插件宿主安装级矩阵脚本（scripts/run_plugin_host_matrix.py）纯函数与参数解析测试。

覆盖：镜像规格解析、宿主计划分配、临时 config.yml 生成、归档清单读取、host 约束
校验、CLI JSON 提取、版本解析、输出清洗、步骤 / 结果判定、参数解析与上下文构建；
不依赖 Docker / 数据库 / 网络。
"""

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def matrix():
    return _load_module("run_plugin_host_matrix_under_test", "run_plugin_host_matrix.py")


@pytest.fixture(scope="module")
def common():
    return _load_module("plugin_host_matrix_common_under_test", "plugin_host_matrix_common.py")


class TestHostImageSpecs:
    def test_explicit_version_and_inferred_tag(self, common):
        explicit = common.parse_host_image_spec("registry.example.com/ns/xadmin-server:5.1.0=5.1.0")
        assert explicit.image == "registry.example.com/ns/xadmin-server:5.1.0"
        assert explicit.version == "5.1.0"
        inferred = common.parse_host_image_spec("registry.example.com/ns/xadmin-server:v5.1.1")
        assert inferred.image.endswith(":v5.1.1")
        assert inferred.version == "5.1.1"

    @pytest.mark.parametrize("raw", ["", "registry.example.com/ns/xadmin-server", "repo:tag=bad version", "=5.1.0"])
    def test_invalid_specs_rejected(self, common, raw):
        with pytest.raises(ValueError):
            common.parse_host_image_spec(raw)

    def test_merge_host_images_and_image_flags_dedupes(self, common):
        specs = common.parse_host_image_specs(
            ["repo/a:5.1.0, repo/a:5.1.1"],
            ["repo/a:5.1.0=5.1.0", "repo/b:5.2.0=5.2.0"],
        )
        assert [(item.image, item.version) for item in specs] == [
            ("repo/a:5.1.0", "5.1.0"),
            ("repo/a:5.1.1", "5.1.1"),
            ("repo/b:5.2.0", "5.2.0"),
        ]

    def test_empty_specs_rejected(self, common):
        with pytest.raises(ValueError):
            common.parse_host_image_specs([], [])


class TestHostPlans:
    def test_plans_allocate_unique_names_and_cache_ids(self, common):
        specs = [
            common.HostSpec("repo:5.1.0", "5.1.0"),
            common.HostSpec("repo:5.1.1", "5.1.1"),
        ]
        plans = common.build_host_plans(specs)
        assert [plan.container for plan in plans] == [
            "xadmin-verify-matrix-510",
            "xadmin-verify-matrix-511",
        ]
        assert [plan.database for plan in plans] == ["xadmin_matrix_510", "xadmin_matrix_511"]
        assert [plan.cache_ids for plan in plans] == [(5, 6, 7), (8, 9, 10)]

    def test_duplicate_slug_gets_suffix(self, common):
        plans = common.build_host_plans([common.HostSpec("repo:a", "5.1.0"), common.HostSpec("repo:b", "5.1.0")])
        assert plans[0].container == "xadmin-verify-matrix-510"
        assert plans[1].container == "xadmin-verify-matrix-510-2"
        assert plans[1].database == "xadmin_matrix_510_2"

    def test_too_many_hosts_rejected(self, common):
        specs = [common.HostSpec(f"repo:{index}", f"5.1.{index}") for index in range(5)]
        with pytest.raises(ValueError):
            common.build_host_plans(specs)


class TestConfigAndManifest:
    def test_render_host_config_roundtrip(self, common):
        plan = common.HostPlan(
            image="repo:5.1.0",
            version="5.1.0",
            slug="510",
            container="xadmin-verify-matrix-510",
            database="xadmin_matrix_510",
            cache_ids=(5, 6, 7),
        )
        text = common.render_host_config(
            plan,
            db_password='p"w\\d',
            secret_key="secret",
            captcha_secret="captcha",
            pg_host="xadmin-test-pg",
            pg_port=5432,
            pg_user="server",
            redis_host="xadmin-test-redis",
            redis_port=6379,
        )
        parsed = yaml.safe_load(text)
        assert parsed["DEBUG"] is False
        assert parsed["ALLOWED_HOSTS"] == ["*"]
        assert parsed["DB_DATABASE"] == "xadmin_matrix_510"
        assert parsed["DB_PASSWORD"] == 'p"w\\d'
        assert parsed["DB_HOST"] == "xadmin-test-pg"
        assert parsed["REDIS_HOST"] == "xadmin-test-redis"
        assert parsed["DEFAULT_CACHE_ID"] == 5
        assert parsed["CHANNEL_LAYERS_CACHE_ID"] == 6
        assert parsed["CELERY_BROKER_CACHE_ID"] == 7
        assert parsed["XADMIN_APPS"] == ["demo"]

    def test_read_archive_manifest(self, common, tmp_path):
        archive = tmp_path / "demo.xadminpkg"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("manifest.json", json.dumps({"id": "demo", "version": "0.1.0"}))
        assert common.read_archive_manifest(archive) == {"id": "demo", "version": "0.1.0"}
        nested = tmp_path / "nested.xadminpkg"
        with zipfile.ZipFile(nested, "w") as bundle:
            bundle.writestr("files/xadmin.json", json.dumps({"id": "nested"}))
        assert common.read_archive_manifest(nested) == {"id": "nested"}

    def test_read_archive_manifest_errors(self, common, tmp_path):
        missing = tmp_path / "missing.xadminpkg"
        with pytest.raises(ValueError):
            common.read_archive_manifest(missing)
        empty = tmp_path / "empty.xadminpkg"
        with zipfile.ZipFile(empty, "w") as bundle:
            bundle.writestr("other.txt", "x")
        with pytest.raises(ValueError):
            common.read_archive_manifest(empty)
        bad = tmp_path / "bad.xadminpkg"
        with zipfile.ZipFile(bad, "w") as bundle:
            bundle.writestr("manifest.json", "[]")
        with pytest.raises(ValueError):
            common.read_archive_manifest(bad)


class TestConstraintAndOutput:
    def test_host_constraint(self, common):
        assert common.check_host_constraint(">=5.1,<6", "5.1.0")["ok"] is True
        assert common.check_host_constraint(">=5.1,<6", "5.1.1")["ok"] is True
        rejected = common.check_host_constraint(">=6,<7", "5.1.0")
        assert rejected["ok"] is False
        assert "不包含" in rejected["message"]
        assert common.check_host_constraint("", "5.1.0")["ok"] is True
        assert common.check_host_constraint("not-a-spec", "5.1.0")["ok"] is False

    def test_parse_cli_json_tolerates_log_noise(self, common):
        payload = common.parse_cli_json('WARN log\n{"ok": true, "problems": []}\n')
        assert payload == {"ok": True, "problems": []}
        assert common.parse_cli_json("no json here") is None
        assert common.parse_cli_json("[1, 2]") is None

    def test_extract_version_from_const(self, common):
        text = "VERSION = '5.1.1'\nOTHER = 1\n"
        assert common.extract_version_from_const(text) == "5.1.1"
        assert common.extract_version_from_const("OTHER = 1\n") is None

    def test_sanitize_tail_strips_ansi_and_truncates(self, common):
        raw = "\x1b[33mWARN\x1b[0m " + "x" * 20
        cleaned = common.sanitize_tail(raw, limit=10)
        assert "\x1b" not in cleaned
        assert len(cleaned) == 10
        assert cleaned.endswith("xxxxxxxxxx")


class TestStepAndOutcome:
    def test_json_step_requires_rc_and_payload_ok(self, common):
        ok = common.json_step({"ok": True, "returncode": 0, "stdout": '{"ok": true}', "stderr": ""})
        assert ok["ok"] is True
        rejected = common.json_step(
            {
                "ok": False,
                "returncode": 1,
                "stdout": '{"ok": false, "problems": [{"code": "XADM-PKG-206"}]}',
                "stderr": "x",
            }
        )
        assert rejected["ok"] is False
        assert rejected["payload"]["problems"][0]["code"] == "XADM-PKG-206"
        mismatch = common.json_step({"ok": True, "returncode": 0, "stdout": '{"ok": false}', "stderr": ""})
        assert mismatch["ok"] is False

    def test_evaluate_outcome_paths(self, common, matrix):
        plan = common.HostPlan("repo:5.1.0", "5.1.0", "510", "xadmin-verify-matrix-510", "xadmin_matrix_510", (5, 6, 7))
        manifest = {"id": "demo", "host": ">=5.1,<6"}
        record = common.host_record(plan, manifest, incompatible_package=True)
        record["plugin_cli"]["available"] = False
        assert common.evaluate_outcome(record, incompatible_package=True) == "host_unsupported"
        record["plugin_cli"]["available"] = True
        record["install"]["ok"] = True
        record["enable"]["ok"] = True
        record["status"] = {"ok": True, "payload": {"enabled": True, "available": True}}
        record["health"] = {"ok": True, "payload": {"counts": {"errors": 0}}}
        record["verify"]["ok"] = True
        record["incompatible"] = {"rejected": True}
        assert common.evaluate_outcome(record, incompatible_package=True) == "ok"
        record["health"]["payload"]["counts"]["errors"] = 1
        assert common.evaluate_outcome(record, incompatible_package=True) == "failed"
        record["health"]["payload"]["counts"]["errors"] = 0
        record["incompatible"]["rejected"] = False
        assert common.evaluate_outcome(record, incompatible_package=True) == "failed"
        assert matrix.host_record(plan, manifest, incompatible_package=False)["static_compat"]["ok"] is True


class TestParserAndContext:
    def test_parser_defaults_and_flags(self, matrix):
        args = matrix.build_parser().parse_args(
            [
                "--host-images",
                "repo/a:5.1.0,repo/a:5.1.1",
                "--image",
                "repo/b:5.2.0=5.2.0",
                "--package",
                "/tmp/demo.xadminpkg",
                "--public-key",
                "/tmp/signing.pub",
                "--json",
            ]
        )
        assert args.host_images == ["repo/a:5.1.0,repo/a:5.1.1"]
        assert args.images == ["repo/b:5.2.0=5.2.0"]
        assert args.grant_permissions == "auto"
        assert args.timeout == 300
        assert args.json is True
        assert args.keep is False

    def test_parser_requires_package(self, matrix):
        with pytest.raises(SystemExit):
            matrix.build_parser().parse_args(["--host-images", "repo/a:5.1.0"])

    def test_build_context_auto_grants_without_docker(self, matrix, tmp_path, monkeypatch):
        archive = tmp_path / "demo.xadminpkg"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr(
                "xadmin.json",
                json.dumps(
                    {"id": "matrix_demo", "version": "0.1.0", "permissions": ["service.register", "event.subscribe"]}
                ),
            )
        monkeypatch.setattr(matrix, "docker_inspect_env", lambda container: {})
        args = matrix.build_parser().parse_args(["--host-images", "repo/a:5.1.0", "--package", str(archive)])
        context = matrix._build_context(args)
        assert context["package_id"] == "matrix_demo"
        assert context["grant_permissions"] == ["service.register", "event.subscribe"]
        assert context["pg_user"] == "server"
        assert context["db_password"] == ""
        explicit = matrix.build_parser().parse_args(
            ["--host-images", "repo/a:5.1.0", "--package", str(archive), "--grant-permissions", ""]
        )
        assert matrix._build_context(explicit)["grant_permissions"] == []
        custom = matrix.build_parser().parse_args(
            ["--host-images", "repo/a:5.1.0", "--package", str(archive), "--grant-permissions", "data.read, data.write"]
        )
        assert matrix._build_context(custom)["grant_permissions"] == ["data.read", "data.write"]
