# -*- coding: utf-8 -*-
"""文档事实校验脚本守护测试。

1. 当前仓库的受保护事实全部与代码一致（scripts/check_doc_facts.py 在本地 pytest 同样可见，
   不只依赖 CI wiring）；
2. 校验逻辑本身：不一致可报出、事实串被删可报出（防校验器变成静默 no-op）。
"""

import importlib.util
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

_spec = importlib.util.spec_from_file_location("check_doc_facts", REPO_ROOT / "scripts" / "check_doc_facts.py")
check_doc_facts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_doc_facts)


class TestRepoDocs:
    def test_current_repo_docs_match_code_facts(self):
        assert check_doc_facts.collect_violations(REPO_ROOT) == []


class TestAdrCountSource:
    """ADR 篇数事实源（adr:count）：索引写「N 篇」必须等于实际 ADR 文件数。"""

    def test_adr_count_matches_files(self):
        expected = len(list((REPO_ROOT / "docs" / "adr").glob("ADR-*.md")))
        assert check_doc_facts._adr_count() == str(expected)

    def test_index_count_claim_matches_actual(self):
        text = (REPO_ROOT / "docs" / "README.md").read_text(encoding="utf-8")
        matched = re.search(r"架构决策记录索引（(\d+) 篇", text)
        assert matched, "文档索引里的 ADR 篇数描述被删（受保护事实失去载体）"
        assert matched.group(1) == check_doc_facts._adr_count()


class TestInstallerBaselineSource:
    """升级基线事实源（installer:required_version）：安装器脚本是唯一事实源。

    文档写「版本门槛 vX.Y.Z」必须等于 ``scripts/7_upgrade.sh`` 真正执行的门槛，
    否则用户按文档升级会在第一步被拦下（或误以为可原地升级）。
    """

    BASELINE_FACT = {
        "doc": "guide/upgrade-installer.md",
        "external": True,
        "label": "安装器升级页版本门槛",
        "pattern": r"当前版本需 ≥ `v(\d+\.\d+\.\d+)`",
        "source": "installer:required_version",
    }

    def test_script_constant_is_the_source(self, tmp_path, monkeypatch):
        script = tmp_path / "scripts" / "7_upgrade.sh"
        script.parent.mkdir(parents=True)
        script.write_text('  required_version="4.2.5"\n', encoding="utf-8")
        monkeypatch.setenv("XADMIN_INSTALLER_DIR", str(tmp_path))
        assert check_doc_facts._installer_upgrade_baseline() == "4.2.5"

    def test_missing_installer_repo_is_skipped(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XADMIN_INSTALLER_DIR", str(tmp_path / "none"))
        assert check_doc_facts._installer_upgrade_baseline() is None

    def test_stale_claim_is_reported(self, tmp_path, monkeypatch):
        docs = tmp_path / "docs"
        guide = docs / "guide"
        guide.mkdir(parents=True)
        (guide / "upgrade-installer.md").write_text(
            "2. **确认版本门槛**：当前版本需 ≥ `v3.10.11`（更早的库需走\n", encoding="utf-8"
        )
        monkeypatch.setattr(check_doc_facts, "_resolve_source", lambda source: "4.2.5")
        violations = check_doc_facts.collect_violations(
            tmp_path,
            [dict(self.BASELINE_FACT)],
            docs_root=docs,
            client_root=tmp_path / "none",
        )
        assert len(violations) == 1
        assert "3.10.11" in violations[0] and "4.2.5" in violations[0]

    def test_baseline_claim_carriers_exist(self):
        # 三处门槛文案的载体与措辞：正则写死措辞，改版时显式失败而非静默漏检
        facts = [fact for fact in check_doc_facts.FACTS if fact["source"] == "installer:required_version"]
        assert len(facts) == 3
        for fact in facts:
            assert fact["pattern"].startswith(("当前版本需 ≥", "版本门槛为", "要求当前版本 ≥"))


class TestWebImageTagSource:
    """xadmin-web 镜像 tag（跨仓）：安装文档写死的补丁版本必须等于 ``const:VERSION``。

    该 tag 由各仓打 tag 构建产出，与代码不同批发布；文档落后一个补丁版本就意味着
    读者按文档拉不到镜像，而这类版本串此前没有任何门禁。
    """

    IMAGE_FACT = {
        "doc": "guide/installation-docker.md",
        "external": True,
        "label": "容器化安装文档 xadmin-web 镜像 tag",
        "pattern": r"image: nineaiyu/xadmin-web:(\d+\.\d+\.\d+)",
        "source": "const:VERSION",
    }

    def _violations(self, tmp_path, monkeypatch, body, expected):
        guide = tmp_path / "guide"
        guide.mkdir()
        (guide / "installation-docker.md").write_text(body, encoding="utf-8")
        monkeypatch.setattr(check_doc_facts, "_resolve_source", lambda source: expected)
        return check_doc_facts.collect_violations(
            tmp_path, [dict(self.IMAGE_FACT)], docs_root=tmp_path, client_root=tmp_path / "none"
        )

    def test_matching_tag_passes(self, tmp_path, monkeypatch):
        body = "  xadmin-web:\n    image: nineaiyu/xadmin-web:5.1.1        # 与后端版本保持一致\n"
        assert self._violations(tmp_path, monkeypatch, body, "5.1.1") == []

    def test_stale_tag_is_reported(self, tmp_path, monkeypatch):
        body = "  xadmin-web:\n    image: nineaiyu/xadmin-web:5.0.2        # 与后端版本保持一致\n"
        violations = self._violations(tmp_path, monkeypatch, body, "5.1.1")
        assert len(violations) == 1
        assert "5.0.2" in violations[0] and "5.1.1" in violations[0]

    def test_zero_hit_is_reported(self, tmp_path, monkeypatch):
        # 零命中也算失败：文档改版（换镜像名 / 改成变量占位）不能让受保护事实静默消失
        body = "  xadmin-web:\n    image: nineaiyu/xadmin-web:${VERSION}\n"
        violations = self._violations(tmp_path, monkeypatch, body, "5.1.1")
        assert len(violations) == 1
        assert "未匹配到" in violations[0]

    def test_fact_is_registered_in_rules(self):
        # 守护规则本身必须登记在 FACTS 里，否则删掉规则后测试仍全绿
        assert any(
            fact.get("doc") == "guide/installation-docker.md"
            and fact.get("source") == "const:VERSION"
            and "xadmin-web" in fact.get("pattern", "")
            for fact in check_doc_facts.FACTS
        )


class TestCheckerLogic:
    def test_mismatch_is_reported(self, tmp_path, monkeypatch):
        (tmp_path / "a.md").write_text("当前运行 Django 5.2.9", encoding="utf-8")
        facts = [
            {"doc": "a.md", "label": "Django", "pattern": r"Django (\d+\.\d+\.\d+)", "source": "requirements:django"}
        ]
        monkeypatch.setattr(check_doc_facts, "_resolve_source", lambda source: "6.0.8")
        violations = check_doc_facts.collect_violations(tmp_path, facts)
        assert len(violations) == 1
        assert "5.2.9" in violations[0] and "6.0.8" in violations[0]

    def test_removed_fact_is_reported(self, tmp_path, monkeypatch):
        (tmp_path / "a.md").write_text("这里没有任何版本串", encoding="utf-8")
        facts = [
            {"doc": "a.md", "label": "Django", "pattern": r"Django (\d+\.\d+\.\d+)", "source": "requirements:django"}
        ]
        monkeypatch.setattr(check_doc_facts, "_resolve_source", lambda source: "6.0.8")
        violations = check_doc_facts.collect_violations(tmp_path, facts)
        assert len(violations) == 1
        assert "未匹配到" in violations[0]

    def test_missing_doc_is_reported(self, tmp_path):
        # docs_root / client_root 显式指向不存在目录：跨仓事实走"根缺失跳过"分支，
        # 断言只针对本地受保护事实（避免测试耦合本机跨仓检出状态）
        violations = check_doc_facts.collect_violations(
            tmp_path,
            check_doc_facts.FACTS,
            docs_root=tmp_path / "none",
            client_root=tmp_path / "none",
        )
        assert violations and all("文档不存在" in item for item in violations)
