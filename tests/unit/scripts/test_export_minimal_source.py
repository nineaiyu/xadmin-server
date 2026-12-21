# -*- coding: utf-8 -*-
"""最小核心源码导出脚本测试。"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]


def _export(out: Path):
    result = subprocess.run(
        [sys.executable, "scripts/export_minimal_source.py", "--out", str(out), "--force", "--json"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, result.stdout, result.stderr


def test_export_minimal_source_server_and_client(tmp_path):
    out = tmp_path / "minimal"
    code, stdout, stderr = _export(out)
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    server = out / "xadmin-server"
    client = out / "xadmin-client"

    # 核心包与核心 app 存在；可选包仅保留 xadmin.json 存根
    for app in ("identity", "system", "file", "audit", "task", "settings", "notifications"):
        assert (server / app / "apps.py").is_file()
    for package in ("xadmin-common", "xadmin-devtools", "xadmin-cli", "xadmin-io", "xadmin-auth-extras"):
        assert (server / "packages" / package / "pyproject.toml").is_file()
    for relative in (
        "packages/xadmin-ai/ai/xadmin.json",
        "packages/xadmin-approval/approval/xadmin.json",
        "packages/xadmin-chat/message/xadmin.json",
        "packages/xadmin-dataset/dataset/xadmin.json",
        "packages/xadmin-integrations/integrations/xadmin.json",
        "packages/xadmin-open-platform/open_platform/xadmin.json",
        "packages/xadmin-market/plugin_market/xadmin.json",
        "packages/xadmin-ldap/ldap/xadmin.json",
        "packages/xadmin-ops/ops_monitor/xadmin.json",
        "packages/xadmin-datamask/datamask/xadmin.json",
    ):
        stub = server / relative
        assert stub.is_file(), relative
        data = json.loads(stub.read_text(encoding="utf-8"))
        assert all("frontend" not in module for module in data.get("modules", []))
        assert "settingsSchema" not in data.get("backend", {})
        assert data["frontend"]["extensions"] == ""
        assert data["frontend"]["i18n"] == ""
    assert not (server / "packages/xadmin-ai/ai/models.py").exists()
    assert not (server / "packages/xadmin-chat/message/views.py").exists()
    assert not (server / "packages/xadmin-demo").exists()
    assert (server / "plugins").is_dir()
    # 模型/迁移已随插件包走：核心初始迁移不得再建 LDAP / 监控 / 脱敏表，最小树也不带可选包迁移
    for migration_text in (
        (server / "identity/migrations/0001_initial.py").read_text(encoding="utf-8"),
        (server / "identity/migrations/0002_initial.py").read_text(encoding="utf-8"),
        (server / "system/migrations/0001_initial.py").read_text(encoding="utf-8"),
        (server / "audit/migrations/0001_initial.py").read_text(encoding="utf-8"),
        (server / "audit/migrations/0002_initial.py").read_text(encoding="utf-8"),
    ):
        for moved in ("LdapUserBinding", "MonitorAlert", "DataMaskRule"):
            assert moved not in migration_text, moved
    for relative in (
        "packages/xadmin-ldap/ldap/migrations",
        "packages/xadmin-ops/ops_monitor/migrations",
        "packages/xadmin-datamask/datamask/migrations",
    ):
        assert not (server / relative).exists(), relative

    # 最小配置
    for name in ("config_example.yml", "config.yml"):
        config = yaml.safe_load((server / name).read_text(encoding="utf-8"))
        assert config["DEBUG"] is True
        assert config["ALLOWED_HOSTS"] == ["*"]
        assert config["MODULE_PRESET"] == "core"
        assert config["MODULE_ENABLE"] == ["plugin_runtime"]
        assert set(config["PACKAGE_DISABLE"]) == {
            "ai",
            "approval",
            "dataset",
            "integrations",
            "message",
            "open_platform",
            "plugin_market",
            "ldap",
            "ops_monitor",
            "datamask",
        }
        assert config["XADMIN_APPS"] == []

    # 精简 pyproject：不引用被移除的 workspace 包
    pyproject = tomllib.loads((server / "pyproject.toml").read_text(encoding="utf-8"))
    deps = set(pyproject["project"]["dependencies"])
    for dist in (
        "xadmin-ai",
        "xadmin-approval",
        "xadmin-chat",
        "xadmin-dataset",
        "xadmin-integrations",
        "xadmin-open-platform",
        "xadmin-market",
        "xadmin-ldap",
        "xadmin-ops",
        "xadmin-datamask",
        "xadmin-demo",
        "xadmin-demo-seed",
    ):
        assert dist not in deps
    assert set(pyproject["tool"]["uv"]["sources"]) >= {
        "xadmin-common",
        "xadmin-devtools",
        "xadmin-cli",
        "xadmin-io",
        "xadmin-auth-extras",
    }

    # 客户端：扩展为空，可选模块前端与模块语言包被剔除，最小模块清单已生成
    extensions_dir = client / "src" / "extensions"
    assert (extensions_dir / ".gitkeep").is_file()
    assert sorted(path.name for path in extensions_dir.iterdir()) == [".gitkeep"]
    for extension in (
        "ai",
        "approval",
        "message",
        "dataset",
        "open_platform",
        "plugin_market",
        "ldap",
        "ops_monitor",
        "datamask",
    ):
        assert not (extensions_dir / extension).exists()
    for old_view in ("analysis", "dashboard", "form", "approval", "chat"):
        assert not (client / "src" / "views" / old_view).exists()
    for old_integration in ("ai", "knowledge", "api-app", "subscription", "delivery", "webhook"):
        assert not (client / "src" / "views" / "integration" / old_integration).exists()
    assert not (client / "src" / "views" / "oauth" / "authorize.vue").exists()
    assert not (client / "src" / "views" / "oauth" / "routes.ts").exists()
    assert not (client / "src" / "views" / "system" / "mask").exists()
    assert not (client / "src" / "views" / "system" / "monitor").exists()
    assert not (client / "src" / "views" / "settings" / "ldap").exists()
    # 核心共享契约必须保留（否则宿主欢迎页 / 审批徽章 / WS 协议无法 typecheck/build）
    assert (client / "src" / "api" / "ai" / "ai.ts").is_file()
    assert (client / "src" / "api" / "approval" / "approval.ts").is_file()
    assert (client / "src" / "api" / "approval" / "approvalFlow.ts").is_file()
    assert (client / "src" / "api" / "chat" / "sharedTypes.ts").is_file()
    assert (client / "src" / "api" / "system" / "monitorShared.ts").is_file()
    # 第三方登录回调属核心登录链路，留在 src/views/oauth/
    assert (client / "src" / "views" / "oauth" / "callback.vue").is_file()
    for old_module in (
        "ai",
        "analysis",
        "approval",
        "approval_flow",
        "chat",
        "dform",
        "open_platform",
        "plugin_market",
        "ldap",
        "ops_monitor",
        "webhook",
    ):
        assert not (client / "src" / "modules" / old_module).exists()
    manifest = json.loads((client / "src" / "modules" / "manifest.json").read_text(encoding="utf-8"))
    for kind in ("views", "api", "i18n"):
        for migrated_module in (
            "ai",
            "analysis",
            "approval",
            "approval_flow",
            "chat",
            "dform",
            "oauth_server",
            "open_platform",
            "plugin_market",
            "ldap",
            "ops_monitor",
            "webhook",
        ):
            assert migrated_module not in manifest["ownership"][kind]
    assert sorted(path.name for path in (client / "e2e").iterdir()) == ["insecure-host.ts"]
    # vite-plugin-fake-server 在 dev/build 配置阶段要求 mock 目录存在
    assert (client / "mock" / "version.ts").is_file()
    assert (client / "package.json").is_file()


def test_export_refuses_non_empty_output_without_force(tmp_path):
    out = tmp_path / "minimal"
    out.mkdir()
    (out / "keep.txt").write_text("x", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "scripts/export_minimal_source.py", "--out", str(out), "--json"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["ok"] is False
    assert (out / "keep.txt").is_file()
