# -*- coding: utf-8 -*-
"""发布后核验脚本（scripts/verify_pypi_publish.py）的行为守护。

不访问网络：venv 创建 / pip 安装 / 版本导入 / 入口 --help 均由假 runner 模拟，
重点断言命令与凭据传递形态（凭据只在临时 netrc 文件中，不进 argv 与日志）。
"""

import json
import os
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import release_pypi_artifacts as artifacts  # noqa: E402
import verify_pypi_publish as verify  # noqa: E402


@dataclass
class FakeRunner:
    installed_version: str = "1.2.3"
    create_entrypoint: bool = True
    install_returncode: int = 0
    install_stderr: str = ""
    calls: list[list[str]] = field(default_factory=list)
    envs: list[dict[str, str]] = field(default_factory=list)
    cwds: list[Path] = field(default_factory=list)
    netrc_contents: list[str] = field(default_factory=list)

    def __call__(self, cmd: list[str], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
        self.calls.append(list(cmd))
        self.envs.append(env)
        self.cwds.append(cwd)
        if "venv" in cmd and cmd[1:3] == ["-m", "venv"]:
            venv_dir = Path(cmd[-1])
            (venv_dir / "bin").mkdir(parents=True, exist_ok=True)
            python = venv_dir / "bin" / "python"
            python.write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(python, 0o755)
            if self.create_entrypoint:
                script = venv_dir / "bin" / "xadmin"
                script.write_text("#!/bin/sh\n", encoding="utf-8")
                os.chmod(script, 0o755)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "pip" in cmd and "install" in cmd:
            netrc_path = env.get("NETRC")
            self.netrc_contents.append(Path(netrc_path).read_text(encoding="utf-8") if netrc_path else "")
            return subprocess.CompletedProcess(cmd, self.install_returncode, "Installed\n", self.install_stderr)
        if "-c" in cmd and "importlib.metadata" in " ".join(cmd):
            modules = cmd[4:]
            payload = {"version": self.installed_version, "imports": modules}
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload) + "\n", "")
        if cmd[-1:] == ["--help"]:
            return subprocess.CompletedProcess(cmd, 0, "usage: xadmin\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")


def _clean_env(monkeypatch):
    for name in (
        verify.ENV_INDEX_URL,
        verify.ENV_PUBLISH_URL,
        verify.ENV_KERNEL_PUBLISH_URL,
        verify.ENV_PUBLISH_TOKEN,
        verify.ENV_PUBLISH_USERNAME,
        verify.ENV_PUBLISH_PASSWORD,
    ):
        monkeypatch.delenv(name, raising=False)


class TestIndexAndCredentialResolution:
    def test_index_url_precedence_and_legacy_conversion(self):
        env = {
            verify.ENV_PUBLISH_URL: "https://pypi.example.com/root/pypi/",
            verify.ENV_INDEX_URL: "https://index.example.com/simple/",
        }
        assert verify.resolve_index_url("https://explicit.example.com/simple/", env) == (
            "https://explicit.example.com/simple/"
        )
        assert verify.resolve_index_url(None, env) == "https://index.example.com/simple/"
        assert verify.resolve_index_url(None, {"XADMIN_PYPI_PUBLISH_URL": "https://upload.pypi.org/legacy/"}) == (
            "https://pypi.org/simple/"
        )
        assert verify.resolve_index_url(None, {"XADMIN_PYPI_PUBLISH_URL": "https://pypi.example.com/legacy/"}) == (
            "https://pypi.example.com/simple/"
        )
        assert verify.resolve_index_url(None, {"XADMIN_PYPI_PUBLISH_URL": "https://pypi.example.com/repo/legacy/"}) == (
            "https://pypi.example.com/repo/simple/"
        )
        assert verify.resolve_index_url(None, {"XADMIN_PYPI_PUBLISH_URL": "https://pypi.example.com/simple"}) == (
            "https://pypi.example.com/simple/"
        )
        assert verify.resolve_index_url(
            None, {verify.ENV_KERNEL_PUBLISH_URL: "https://pypi.example.com/root/pypi"}
        ) == ("https://pypi.example.com/root/pypi/")
        assert verify.resolve_index_url(None, {}) == ""

    def test_credentials_token_basic_anonymous_and_partial(self):
        token, problems = verify.resolve_credentials({verify.ENV_PUBLISH_TOKEN: "pypi-token"})
        assert problems == []
        assert token.kind == "token" and token.username == "__token__" and token.password == "pypi-token"
        assert token.secrets == ("pypi-token",)

        basic, problems = verify.resolve_credentials(
            {verify.ENV_PUBLISH_USERNAME: "ci", verify.ENV_PUBLISH_PASSWORD: "secret"}
        )
        assert problems == []
        assert basic.kind == "basic" and basic.username == "ci" and basic.password == "secret"

        anonymous, problems = verify.resolve_credentials({})
        assert problems == [] and anonymous.kind == "anonymous" and anonymous.secrets == ()

        partial_user, problems = verify.resolve_credentials({verify.ENV_PUBLISH_USERNAME: "ci"})
        assert partial_user.kind == "anonymous"
        assert problems and verify.ENV_PUBLISH_PASSWORD in problems[0]

        partial_password, problems = verify.resolve_credentials({verify.ENV_PUBLISH_PASSWORD: "secret"})
        assert partial_password.kind == "anonymous"
        assert problems and verify.ENV_PUBLISH_USERNAME in problems[0]

    def test_sanitize_url_and_redaction(self):
        assert verify.sanitize_url("https://user:pass@pypi.example.com:8443/simple/") == (
            "https://pypi.example.com:8443/simple/"
        )
        assert verify.sanitize_url("https://pypi.example.com/simple/") == "https://pypi.example.com/simple/"
        secret = "tok/en+ 值"
        redacted = verify._redact(f"raw={secret} quoted={verify.urllib.parse.quote(secret, safe='')}", (secret,))
        assert secret not in redacted and "tok%2Fen%2B" not in redacted
        assert redacted.count("***") == 2

    def test_write_netrc_is_private_and_quoted(self, tmp_path):
        credentials, _problems = verify.resolve_credentials({verify.ENV_PUBLISH_TOKEN: 'tok "x"\\y'})
        path = verify.write_netrc(tmp_path, "https://pypi.example.com/simple/", credentials)
        assert path is not None
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        content = path.read_text(encoding="utf-8")
        assert "machine pypi.example.com" in content
        assert 'login "__token__"' in content
        assert 'password "tok \\"x\\"\\\\y"' in content
        anonymous, _ = verify.resolve_credentials({})
        assert verify.write_netrc(tmp_path, "https://pypi.example.com/simple/", anonymous) is None
        with pytest.raises(ValueError, match="缺少主机名"):
            verify.write_netrc(tmp_path, "not-a-url", credentials)


class TestVerifyPackage:
    def test_success_isolates_venv_and_keeps_token_out_of_argv_and_logs(self, monkeypatch, capsys):
        _clean_env(monkeypatch)
        secret = "secret-token/with+chars"
        environ = {
            verify.ENV_PUBLISH_URL: "https://pypi.example.com/root/pypi/",
            verify.ENV_PUBLISH_TOKEN: secret,
        }
        runner = FakeRunner()
        assert verify.verify_package("xadmin-cli", "1.2.3", environ=environ, runner=runner) == 0
        out = capsys.readouterr().out
        assert "发布后核验通过：xadmin-cli 1.2.3" in out
        assert secret not in out and verify.urllib.parse.quote(secret, safe="") not in out
        assert "凭据：token" in out

        install_calls = [call for call in runner.calls if "pip" in call and "install" in call]
        assert len(install_calls) == 1
        install = install_calls[0]
        assert "--index-url" in install
        assert install[install.index("--index-url") + 1] == "https://pypi.example.com/root/pypi/"
        assert "xadmin-cli==1.2.3" in install
        assert secret not in " ".join(install), "凭据不得进入命令行参数"

        install_index = runner.calls.index(install)
        env = runner.envs[install_index]
        assert "PYTHONPATH" not in env
        assert env["PIP_CONFIG_FILE"] == os.devnull
        assert env["NETRC"] == str(runner.cwds[install_index] / ".netrc")
        assert secret in runner.netrc_contents[-1]
        assert 'login "__token__"' in runner.netrc_contents[-1]
        assert str(runner.cwds[install_index]) not in str(REPO_ROOT)
        assert any(call[-1:] == ["--help"] for call in runner.calls), "cli 应执行入口 --help"

    def test_basic_auth_and_kernel_target(self, monkeypatch, capsys):
        _clean_env(monkeypatch)
        environ = {
            verify.ENV_KERNEL_PUBLISH_URL: "https://upload.pypi.org/legacy/",
            verify.ENV_PUBLISH_USERNAME: "ci",
            verify.ENV_PUBLISH_PASSWORD: "p@ss word",
        }
        runner = FakeRunner(installed_version=artifacts.read_source_version("xadmin-common")[0])
        version = artifacts.read_source_version("xadmin-common")[0]
        assert verify.verify_package("xadmin-common", version, environ=environ, runner=runner) == 0
        out = capsys.readouterr().out
        assert "凭据：basic" in out and "p@ss word" not in out
        install = next(call for call in runner.calls if "pip" in call and "install" in call)
        assert install[install.index("--index-url") + 1] == "https://pypi.org/simple/"
        content = runner.netrc_contents[-1]
        assert 'login "ci"' in content and 'password "p@ss word"' in content
        inspect = next(call for call in runner.calls if "-c" in call)
        assert inspect[4:] == ["common"]
        assert not any(call[-1:] == ["--help"] for call in runner.calls)

    def test_version_mismatch_fails(self, monkeypatch, capsys):
        _clean_env(monkeypatch)
        runner = FakeRunner(installed_version="9.9.9")
        environ = {verify.ENV_PUBLISH_URL: "https://pypi.example.com/simple/"}
        assert verify.verify_package("xadmin-io", "1.2.3", environ=environ, runner=runner) == 1
        out = capsys.readouterr().out
        assert "已安装版本 9.9.9 与目标版本 1.2.3 不一致" in out

    def test_missing_entrypoint_fails(self, monkeypatch, capsys):
        _clean_env(monkeypatch)
        runner = FakeRunner(create_entrypoint=False)
        environ = {verify.ENV_PUBLISH_URL: "https://pypi.example.com/simple/"}
        assert verify.verify_package("xadmin-cli", "1.2.3", environ=environ, runner=runner) == 1
        out = capsys.readouterr().out
        assert "缺少 console entry point 脚本：xadmin" in out

    def test_install_failure_redacts_token(self, monkeypatch, capsys):
        _clean_env(monkeypatch)
        secret = "secret-token"
        runner = FakeRunner(install_returncode=1, install_stderr=f"401 Unauthorized token={secret}")
        environ = {
            verify.ENV_PUBLISH_URL: "https://pypi.example.com/simple/",
            verify.ENV_PUBLISH_TOKEN: secret,
        }
        assert verify.verify_package("xadmin-io", "1.2.3", environ=environ, runner=runner) == 1
        out = capsys.readouterr().out
        assert "安装 xadmin-io==1.2.3 失败" in out
        assert secret not in out and "token=***" in out

    def test_missing_index_or_partial_basic_auth_or_unknown_package_fails(self, capsys):
        assert verify.verify_package("xadmin-io", "1.2.3", environ={}, runner=FakeRunner()) == 1
        assert "缺少核验索引地址" in capsys.readouterr().out
        partial = {verify.ENV_PUBLISH_URL: "https://pypi.example.com/simple/", verify.ENV_PUBLISH_USERNAME: "ci"}
        assert verify.verify_package("xadmin-io", "1.2.3", environ=partial, runner=FakeRunner()) == 1
        assert verify.ENV_PUBLISH_PASSWORD in capsys.readouterr().out
        assert verify.verify_package("xadmin-missing", "1.2.3", environ=partial, runner=FakeRunner()) == 1
        assert "未知可分发的 PyPI 分发包" in capsys.readouterr().out


class TestCli:
    def test_cli_reads_source_version_and_forwards_index_url(self, monkeypatch, capsys):
        calls: list[tuple[str, str, str | None]] = []

        def _fake_verify(package, version, *, index_url=None, **kwargs):
            calls.append((package, version, index_url))
            return 0

        monkeypatch.setattr(verify, "verify_package", _fake_verify)
        version = artifacts.read_source_version("xadmin-io")[0]
        assert verify.main(["--package", "xadmin-io"]) == 0
        assert calls[-1] == ("xadmin-io", version, None)
        assert verify.main(["--package", "xadmin-io", "--version", "2.0.0", "--index-url", "https://x/simple/"]) == 0
        assert calls[-1] == ("xadmin-io", "2.0.0", "https://x/simple/")
        assert capsys.readouterr().out == ""
