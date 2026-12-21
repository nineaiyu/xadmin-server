# -*- coding: utf-8 -*-
"""插件兼容矩阵门禁（scripts/check_plugin_compat_matrix.py）行为测试。

覆盖：真实仓库矩阵通过、临时 v2 清单的兼容 / 宿主区间 / SDK 区间 / 依赖缺失 /
契约缺失 / 依赖环 / 清单加载失败、缺前端仓时失败（不可假绿）、前端 SDK 区间校验与
``--json`` 子进程输出结构。
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from packaging.specifiers import InvalidSpecifier
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "check_plugin_compat_matrix.py"


def _load_gate():
    spec = importlib.util.spec_from_file_location("plugin_compat_matrix_gate_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gate():
    return _load_gate()


@pytest.fixture(scope="module")
def versions(gate):
    host = gate.resolve_host_version()
    release = Version(host).release
    major = release[0]
    minor = release[1] if len(release) > 1 else 0
    sdk = gate.resolve_sdk_backend_version()
    sdk_major = int(sdk.split(".", 1)[0])
    return {
        "host_ok": f">={major}.{minor},<{major + 1}",
        "host_bad": f">={major + 1},<{major + 2}",
        "host_next_major": f"{major + 1}.0.0",
        "sdk_ok": f">={sdk},<{sdk_major + 1}",
        "sdk_bad": f">={sdk_major + 1},<{sdk_major + 2}",
    }


def _write_manifest(
    root: Path,
    directory: str,
    package_id: str,
    versions: dict,
    *,
    host: str = "",
    sdk_backend: str = "",
    sdk_frontend: str = "",
    requires=(),
    provides=(),
    contract_requires=(),
    modules=(),
) -> Path:
    payload = {
        "schemaVersion": 2,
        "id": package_id,
        "name": package_id,
        "version": "1.0.0",
        "kind": "third-party",
        "description": "兼容矩阵测试清单",
        "host": host or versions["host_ok"],
        "sdk": {"backend": sdk_backend or versions["sdk_ok"]},
        "requires": list(requires),
        "contracts": {
            "provides": [{"name": name, "version": "1"} for name in provides],
            "requires": [{"name": name, "version": "1"} for name in contract_requires],
        },
        "modules": [{"id": module_id, "depends": list(depends)} for module_id, depends in modules],
    }
    if sdk_frontend:
        payload["sdk"]["frontend"] = sdk_frontend
    path = root / directory / "xadmin.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _write_compatible_pair(root: Path, versions: dict) -> None:
    _write_manifest(
        root,
        "alpha",
        "alpha",
        versions,
        provides=["alpha_cap"],
        modules=[("alpha_mod", [])],
    )
    _write_manifest(
        root,
        "beta",
        "beta",
        versions,
        requires=["alpha"],
        contract_requires=["alpha_cap"],
        modules=[("beta_mod", ["alpha_mod"])],
        sdk_frontend="^1",
    )


def _write_client(root: Path, version: str = "1.0.0") -> Path:
    package = root / "packages" / "xadmin-sdk" / "package.json"
    package.parent.mkdir(parents=True, exist_ok=True)
    package.write_text(json.dumps({"name": "@xadmin-io/sdk", "version": version}), encoding="utf-8")
    return root


def _run_json(gate, tmp_path, monkeypatch, capsys, root: Path, extra_args=()):
    monkeypatch.setenv("XADMIN_CLIENT_DIR", str(_write_client(tmp_path / "client")))
    code = gate.main(["--root", str(root), "--json", *extra_args])
    return code, json.loads(capsys.readouterr().out)


def _problems_for(payload: dict, package_id: str) -> list[dict]:
    for item in payload["packages"]:
        if item["id"] == package_id:
            return item["problems"]
    return []


class TestRepositoryMatrix:
    @pytest.fixture(autouse=True)
    def _require_client_repo(self):
        clients = (REPO_ROOT.parent / "xadmin-client", REPO_ROOT / "xadmin-client")
        if not any(item.is_dir() for item in clients):
            pytest.skip("单仓检出缺少 ../xadmin-client，跳过真实仓库矩阵用例")

    def test_real_repo_matrix_passes(self, gate, capsys):
        assert gate.main(["--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert payload["checked"] >= 1
        ids = {item["id"] for item in payload["packages"]}
        assert {"approval", "audit", "xadmin_demo_plugin"} <= ids
        assert all(item["ok"] for item in payload["packages"])

    def test_real_repo_cli_subprocess_json(self):
        env = os.environ.copy()
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is True
        assert payload["checked"] == len(payload["packages"])


class TestTempMatrix:
    def test_compatible_manifests_pass(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root)
        assert code == 0
        assert payload["ok"] is True
        assert payload["checked"] == 2
        assert {item["id"] for item in payload["packages"]} == {"alpha", "beta"}
        assert payload["skipped"] == []

    def test_missing_client_fails_instead_of_skipping(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        monkeypatch.setenv("XADMIN_CLIENT_DIR", str(tmp_path / "missing-client"))
        assert gate.main(["--root", str(root), "--json"]) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert any(problem["code"] == "XADM-PKG-209" for problem in payload["problems"])
        assert any(
            "未检出" in problem["message"] for problem in payload["problems"] if problem["code"] == "XADM-PKG-209"
        )
        assert payload["skipped"]

    def test_default_client_root_falls_back_to_subdirectory(self, gate, tmp_path, monkeypatch, capsys, versions):
        monkeypatch.delenv("XADMIN_CLIENT_DIR", raising=False)
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        client = _write_client(root / "xadmin-client")
        assert gate.resolve_client_root(root) == client
        assert gate.main(["--root", str(root), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert payload["sdk_frontend"] == "1.0.0"
        assert payload["skipped"] == []

    def test_checked_out_client_without_sdk_version_reports_path_hint(
        self, gate, tmp_path, monkeypatch, capsys, versions
    ):
        monkeypatch.delenv("XADMIN_CLIENT_DIR", raising=False)
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        (root / "xadmin-client").mkdir()
        assert gate.main(["--root", str(root), "--json"]) == 1
        payload = json.loads(capsys.readouterr().out)
        problem = next(item for item in payload["problems"] if item["code"] == "XADM-PKG-209")
        assert "已检出" in problem["message"]
        assert "XADMIN_CLIENT_DIR" in problem["message"]

    def test_missing_client_text_output_shows_failure_and_hint(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        monkeypatch.setenv("XADMIN_CLIENT_DIR", str(tmp_path / "missing-client"))
        assert gate.main(["--root", str(root)]) == 1
        output = capsys.readouterr().out
        assert "XADM-PKG-209" in output
        assert "结果：失败" in output
        assert "xadmin-client" in output

    def test_host_range_incompatible_fails_206(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        _write_manifest(root, "gamma", "gamma", versions, host=versions["host_bad"])
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root)
        assert code == 1
        assert payload["ok"] is False
        problems = _problems_for(payload, "gamma")
        assert any(problem["code"] == "XADM-PKG-206" and "host" in problem["message"] for problem in problems)

    def test_sdk_backend_incompatible_fails_206(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        _write_manifest(root, "gamma", "gamma", versions, sdk_backend=versions["sdk_bad"])
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root)
        assert code == 1
        problems = _problems_for(payload, "gamma")
        assert any(problem["code"] == "XADM-PKG-206" and "sdk.backend" in problem["message"] for problem in problems)

    def test_missing_package_require_fails_203(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        _write_manifest(root, "gamma", "gamma", versions, requires=["not-installed"])
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root)
        assert code == 1
        problems = _problems_for(payload, "gamma")
        assert any(problem["code"] == "XADM-PKG-203" and "not-installed" in problem["message"] for problem in problems)

    def test_unresolved_contract_fails_205(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        _write_manifest(root, "gamma", "gamma", versions, contract_requires=["ghost_contract"])
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root)
        assert code == 1
        problems = _problems_for(payload, "gamma")
        assert any(problem["code"] == "XADM-PKG-205" for problem in problems)

    def test_package_dependency_cycle_fails_213(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_manifest(root, "alpha", "alpha", versions, requires=["beta"])
        _write_manifest(root, "beta", "beta", versions, requires=["alpha"])
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root)
        assert code == 1
        assert any(problem["code"] == "XADM-PKG-213" for item in payload["packages"] for problem in item["problems"])

    def test_manifest_load_error_carries_code(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        broken = root / "broken" / "xadmin.json"
        broken.parent.mkdir(parents=True)
        broken.write_text('{"schemaVersion": 1, "id": "broken"}', encoding="utf-8")
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root)
        assert code == 1
        problems = _problems_for(payload, "broken")
        assert problems and problems[0]["code"].startswith("XADM-PKG-1")

    def test_module_depends_missing_fails_204(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_manifest(root, "alpha", "alpha", versions, modules=[("alpha_mod", ["ghost_mod"])])
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root)
        assert code == 1
        problems = _problems_for(payload, "alpha")
        assert any(problem["code"] == "XADM-PKG-204" for problem in problems)


class TestFrontendSdkAndCli:
    def test_frontend_sdk_range_checked_when_client_present(self, gate, tmp_path, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        client = tmp_path / "client"
        (client / "packages" / "xadmin-sdk").mkdir(parents=True)
        (client / "packages" / "xadmin-sdk" / "package.json").write_text(
            json.dumps({"name": "@xadmin-io/sdk", "version": "1.0.0"}), encoding="utf-8"
        )
        result = gate.check_matrix(root, client_root=client)
        assert result["ok"] is True
        assert result["sdk_frontend"] == "1.0.0"
        assert result["skipped"] == []

    def test_frontend_sdk_range_incompatible_fails_206(self, gate, tmp_path, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        _write_manifest(root, "gamma", "gamma", versions, sdk_frontend="^2")
        client = tmp_path / "client"
        (client / "packages" / "xadmin-sdk").mkdir(parents=True)
        (client / "packages" / "xadmin-sdk" / "package.json").write_text(
            json.dumps({"name": "@xadmin-io/sdk", "version": "1.0.0"}), encoding="utf-8"
        )
        result = gate.check_matrix(root, client_root=client)
        assert result["ok"] is False
        problems = _problems_for(result, "gamma")
        assert any(problem["code"] == "XADM-PKG-206" for problem in problems)

    def test_extension_manifest_ranges_checked(self, gate, tmp_path, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        extension = root / "extensions" / "acme-demo" / "1.0.0" / "xadmin.extension.json"
        extension.parent.mkdir(parents=True)
        extension.write_text(
            json.dumps(
                {"schemaVersion": 1, "id": "acme-demo", "version": "1.0.0", "host": versions["host_ok"], "sdk": "^1"}
            ),
            encoding="utf-8",
        )
        client = tmp_path / "client"
        (client / "packages" / "xadmin-sdk").mkdir(parents=True)
        (client / "packages" / "xadmin-sdk" / "package.json").write_text(
            json.dumps({"name": "@xadmin-io/sdk", "version": "1.0.0"}), encoding="utf-8"
        )
        result = gate.check_matrix(root, client_root=client)
        assert result["ok"] is True
        assert result["checked"] == 3

        extension.write_text(
            json.dumps(
                {"schemaVersion": 1, "id": "acme-demo", "version": "1.0.0", "host": versions["host_bad"], "sdk": "^2"}
            ),
            encoding="utf-8",
        )
        failed = gate.check_matrix(root, client_root=client)
        assert failed["ok"] is False
        problems = _problems_for(failed, "acme-demo")
        assert sum(1 for problem in problems if problem["code"] == "XADM-PKG-206") == 2

    def test_semver_range_parsing(self, gate):
        assert gate.semver_satisfies("1.0.0", "^1") is True
        assert gate.semver_satisfies("2.0.0", "^1") is False
        assert gate.semver_satisfies("1.2.3", "~1.2.0") is True
        assert gate.semver_satisfies("1.3.0", "~1.2.0") is False
        assert gate.semver_satisfies("1.5.0", "1.x") is True
        assert gate.semver_satisfies("3.0.0", "^1 || >=3,<4") is True
        with pytest.raises(InvalidSpecifier):
            gate.semver_satisfies("1.0.0", "latest")

    def test_json_shape_and_exit_code_via_subprocess(self, tmp_path, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        env = os.environ.copy()
        env["XADMIN_CLIENT_DIR"] = str(_write_client(tmp_path / "client"))
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(root), "--json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is True
        assert payload["checked"] == 2
        assert isinstance(payload["skipped"], list)
        for item in payload["packages"]:
            assert {"id", "version", "source", "ok", "problems"} <= set(item)
            assert item["ok"] is True and item["problems"] == []
        _write_manifest(root, "gamma", "gamma", versions, host=versions["host_bad"])
        failed = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(root), "--json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert failed.returncode == 1
        assert json.loads(failed.stdout)["ok"] is False

    def test_missing_client_exit_code_via_subprocess(self, tmp_path, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        env = os.environ.copy()
        env["XADMIN_CLIENT_DIR"] = str(tmp_path / "missing-client")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(root), "--json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert proc.returncode == 1, proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert any(problem["code"] == "XADM-PKG-209" for problem in payload["problems"])


class TestMultiHostVersions:
    def test_default_output_has_no_matrix_key(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root)
        assert code == 0
        assert "matrix" not in payload
        assert {"ok", "checked", "host", "sdk_backend", "sdk_frontend", "packages"} <= set(payload)

    def test_multi_host_versions_report_per_host_matrix(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        host = gate.resolve_host_version()
        bad_host = versions["host_next_major"]
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root, ["--host-versions", f"{host},{bad_host}"])
        assert code == 1
        assert payload["ok"] is False
        assert payload["host"] == host
        matrix = {item["host"]: item for item in payload["matrix"]}
        assert set(matrix) == {host, bad_host}
        assert matrix[host]["ok"] is True and matrix[host]["problems"] == []
        assert matrix[bad_host]["ok"] is False
        assert any(
            problem["code"] == "XADM-PKG-206" and "host" in problem["message"]
            for problem in matrix[bad_host]["problems"]
        )

    def test_repeatable_host_version_and_target_alias(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        monkeypatch.setenv("XADMIN_CLIENT_DIR", str(_write_client(tmp_path / "client")))
        host = gate.resolve_host_version()
        bad_host = versions["host_next_major"]
        code = gate.main(["--target", str(root), "--host-version", host, "--host-version", bad_host, "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert code == 1
        assert [item["host"] for item in payload["matrix"]] == [host, bad_host]
        assert payload["matrix"][0]["ok"] is True
        assert payload["matrix"][1]["ok"] is False

    def test_invalid_host_version_reports_103(self, gate, tmp_path, monkeypatch, capsys, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        code, payload = _run_json(gate, tmp_path, monkeypatch, capsys, root, ["--host-versions", "not-a-version"])
        assert code == 1
        entry = payload["matrix"][0]
        assert entry["host"] == "not-a-version" and entry["ok"] is False
        assert entry["problems"][0]["code"] == "XADM-PKG-103"

    def test_check_matrix_host_versions_kwarg(self, gate, tmp_path, versions):
        root = tmp_path / "repo"
        _write_compatible_pair(root, versions)
        client = tmp_path / "client"
        (client / "packages" / "xadmin-sdk").mkdir(parents=True)
        (client / "packages" / "xadmin-sdk" / "package.json").write_text(
            json.dumps({"name": "@xadmin-io/sdk", "version": "1.0.0"}), encoding="utf-8"
        )
        host = gate.resolve_host_version()
        ok_result = gate.check_matrix(root, client_root=client, host_versions=[host])
        assert ok_result["ok"] is True
        assert ok_result["matrix"] == [{"host": host, "ok": True, "checked": 2, "problems": []}]
        bad_result = gate.check_matrix(root, client_root=client, host_versions=[host, versions["host_next_major"]])
        assert bad_result["ok"] is False
        assert bad_result["matrix"][0]["ok"] is True
        assert bad_result["matrix"][1]["ok"] is False
