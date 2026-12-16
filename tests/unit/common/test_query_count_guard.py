# -*- coding: utf-8 -*-
"""重复 SQL 门禁脚本的行为测试（``scripts/check_query_counts.py``）。

判定逻辑（归一化 / 阈值 / 探测失败归类 / 端点发现跳过规则 / 基线豁免）出错会让门禁
静默假绿，因此逐项守护。脚本不是包，经 importlib 按路径加载；探测用例用假 client
构造响应，端点发现用小型 URLconf 替身（不真跑全站、不依赖真实端点）。
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"


@pytest.fixture(scope="module")
def guard():
    """按路径加载门禁脚本为独立模块（脚本无包结构；dataclass 需要模块先入 sys.modules）。"""
    name = "query_count_guard_under_test"
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / "check_query_counts.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class TestNormalizeSql:
    """同一语义的 SQL 必须归一成同一文本，否则重复计数失真。"""

    def test_literals_and_whitespace_collapse(self, guard):
        left = guard.normalize_sql('SELECT * FROM "t" WHERE "t"."id" = 12 AND "t"."name" = \'a\' LIMIT 20')
        right = guard.normalize_sql('SELECT *   FROM "t"\n WHERE "t"."id" = 7 AND "t"."name" = \'b\' LIMIT 1')
        assert left == right
        assert left.endswith("LIMIT ?")

    def test_in_list_collapses(self, guard):
        assert guard.normalize_sql("SELECT 1 FROM t WHERE id IN (1, 2, 3)") == "SELECT ? FROM t WHERE id IN (?)"

    def test_string_literal_is_not_treated_as_number(self, guard):
        text = guard.normalize_sql("SELECT * FROM t WHERE phone = '13800001111'")
        assert text == "SELECT * FROM t WHERE phone = ?"

    def test_trailing_semicolon_ignored(self, guard):
        assert guard.normalize_sql("SELECT 1;") == guard.normalize_sql("SELECT 1")


class TestInfraSql:
    """框架 / 连接层语句重复属正常，不得计入候选。"""

    @pytest.mark.parametrize(
        "sql",
        [
            "SAVEPOINT s1",
            "RELEASE SAVEPOINT s1",
            "ROLLBACK TO SAVEPOINT s1",
            "BEGIN",
            "COMMIT",
            "SET TIME ZONE 'UTC'",
            "select pg_advisory_lock(1)",
            "SELECT pg_try_advisory_lock(42)",
        ],
    )
    def test_infra_detected(self, guard, sql):
        assert guard.is_infra_sql(sql), sql

    @pytest.mark.parametrize(
        "sql",
        ['SELECT "t"."id" FROM "t"', 'SELECT COUNT(*) FROM "audit_log"', 'SELECT * FROM "settings_setting"'],
    )
    def test_business_sql_not_infra(self, guard, sql):
        assert not guard.is_infra_sql(sql), sql


class TestCountRepeats:
    def test_threshold_filters_and_orders(self, guard):
        queries = [
            "SELECT a FROM t",
            "SELECT a FROM t",
            "SELECT b FROM t",
            "SELECT c FROM t",
            "SELECT c FROM t",
            "SELECT c FROM t",
        ]
        assert guard.count_repeats(queries, threshold=2) == [(3, "SELECT c FROM t"), (2, "SELECT a FROM t")]
        assert guard.count_repeats(queries, threshold=3) == [(3, "SELECT c FROM t")]
        assert guard.count_repeats(queries, threshold=4) == []

    def test_infra_sql_excluded_from_counting(self, guard):
        queries = ["SAVEPOINT s1", "SAVEPOINT s1", "RELEASE SAVEPOINT s1", "SELECT a FROM t"]
        assert guard.count_repeats(queries, threshold=2) == []

    def test_literal_variants_merge_into_one_bucket(self, guard):
        queries = ["SELECT * FROM t WHERE id = 1", "SELECT * FROM t WHERE id = 2", "SELECT * FROM t WHERE id = 3"]
        assert guard.count_repeats(queries, threshold=3) == [(3, "SELECT * FROM t WHERE id = ?")]


class TestProbeFailure:
    """探测失败（500 / 403 / 异常）单独归类，不得混进重复 SQL。"""

    @pytest.mark.parametrize("status", [500, 403, 404, 400])
    def test_non_200_is_failure_not_repeat(self, guard, status):
        client = _FakeClient([_FakeResponse(status, data={"detail": "nope"})])
        item = guard.measure(client, guard.Endpoint("/api/x", "list", "x.View"))
        assert item.status == status
        assert item.repeats == []
        assert item.queries == 0
        assert "nope" in item.error

    def test_exception_is_failure_not_repeat(self, guard):
        item = guard.measure(_RaisingClient(), guard.Endpoint("/api/x", "list", "x.View"))
        assert item.status == 0
        assert item.repeats == []
        assert "RuntimeError" in item.error

    def test_failures_never_become_findings(self, guard):
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        failed = guard.Measurement(endpoint=endpoint, status=503, error="unavailable")
        assert guard.collect_findings([failed], {}) == []
        assert not guard.has_blocking([])


class TestFindings:
    def test_sorted_by_count_desc(self, guard):
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        item = guard.Measurement(endpoint=endpoint, status=200, queries=9, repeats=[(2, "SELECT a"), (5, "SELECT b")])
        findings = guard.collect_findings([item], [])
        assert [finding.count for finding in findings] == [5, 2]
        assert guard.has_blocking(findings)

    def test_baseline_exempts_within_allowed_count(self, guard):
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        item = guard.Measurement(endpoint=endpoint, status=200, repeats=[(3, "SELECT a"), (4, "SELECT b")])
        baseline = [
            guard.BaselineEntry(endpoint="/api/x", max_repeat=3, sql_hint="SELECT a"),
            guard.BaselineEntry(endpoint="/api/x", max_repeat=1, sql_hint="SELECT b"),
        ]
        findings = guard.collect_findings([item], baseline)
        exempt = {finding.sql: finding.exempt for finding in findings}
        assert exempt == {"SELECT a": True, "SELECT b": False}
        assert guard.has_blocking(findings)

    def test_all_exempt_is_green(self, guard):
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        item = guard.Measurement(endpoint=endpoint, status=200, repeats=[(2, "SELECT a")])
        baseline = [guard.BaselineEntry(endpoint="/api/x", max_repeat=2)]
        findings = guard.collect_findings([item], baseline)
        assert findings[0].exempt
        assert not guard.has_blocking(findings)

    def test_exceeding_max_repeat_still_blocks(self, guard):
        """基线不是免死金牌：次数超过登记的 max_repeat 仍判红（随行数增长必然越界）。"""
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        baseline = [guard.BaselineEntry(endpoint="/api/x", max_repeat=2)]
        growth = guard.Measurement(endpoint=endpoint, status=200, repeats=[(3, "SELECT a")])
        findings = guard.collect_findings([growth], baseline)
        assert findings[0].allowed == 2
        assert not findings[0].exempt
        assert guard.has_blocking(findings)

    def test_baseline_matches_by_endpoint_only(self, guard):
        """端点命中即豁免该端点上的所有形态（SQL 文本漂移不再让条失配）。"""
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        item = guard.Measurement(endpoint=endpoint, status=200, repeats=[(2, "SELECT a WHERE t = ?")])
        baseline = [guard.BaselineEntry(endpoint="/api/x", max_repeat=2)]
        assert guard.collect_findings([item], baseline)[0].exempt

    def test_sql_hint_narrows_scope(self, guard):
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        item = guard.Measurement(
            endpoint=endpoint, status=200, repeats=[(2, "SELECT a FROM known_table"), (2, "SELECT a FROM other_table")]
        )
        baseline = [guard.BaselineEntry(endpoint="/api/x", max_repeat=2, sql_hint="FROM known_table")]
        exempt = {finding.sql: finding.exempt for finding in guard.collect_findings([item], baseline)}
        assert exempt == {"SELECT a FROM known_table": True, "SELECT a FROM other_table": False}

    def test_other_endpoint_not_exempted(self, guard):
        endpoint = guard.Endpoint("/api/y", "list", "y.View")
        item = guard.Measurement(endpoint=endpoint, status=200, repeats=[(2, "SELECT a")])
        baseline = [guard.BaselineEntry(endpoint="/api/x", max_repeat=5)]
        findings = guard.collect_findings([item], baseline)
        assert findings[0].allowed == 0
        assert guard.has_blocking(findings)

    def test_duplicate_entries_take_largest_allowance(self, guard):
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        item = guard.Measurement(endpoint=endpoint, status=200, repeats=[(3, "SELECT a FROM t")])
        baseline = [
            guard.BaselineEntry(endpoint="/api/x", max_repeat=1),
            guard.BaselineEntry(endpoint="/api/x", max_repeat=3, sql_hint="FROM t"),
        ]
        assert guard.collect_findings([item], baseline)[0].exempt

    def test_unused_entries_reported(self, guard):
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        item = guard.Measurement(endpoint=endpoint, status=200, repeats=[(2, "SELECT a")])
        baseline = [
            guard.BaselineEntry(endpoint="/api/x", max_repeat=2),
            guard.BaselineEntry(endpoint="/api/gone", max_repeat=2),
        ]
        unused = guard.unused_baseline_entries(guard.collect_findings([item], baseline), baseline)
        assert [entry.endpoint for entry in unused] == ["/api/gone"]


class TestBaselineFile:
    """基线文件格式：端点 + 允许次数（可选 SQL 子串），不采用整条 SQL 文本做键。"""

    def test_loads_new_format(self, guard, tmp_path):
        path = tmp_path / "baseline.json"
        path.write_text(
            json.dumps(
                {
                    "entries": [
                        {"endpoint": "/api/x", "max_repeat": 2, "reason": "常量", "sql_hint": "FROM t"},
                        {"endpoint": "/api/y", "max_repeat": 3, "reason": "常量"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        entries = guard.load_baseline(path)
        assert [(entry.endpoint, entry.max_repeat, entry.sql_hint) for entry in entries] == [
            ("/api/x", 2, "FROM t"),
            ("/api/y", 3, ""),
        ]

    def test_entry_without_max_repeat_rejected(self, guard, tmp_path):
        path = tmp_path / "baseline.json"
        path.write_text(json.dumps({"entries": [{"endpoint": "/api/x", "sql": "SELECT a"}]}), encoding="utf-8")
        with pytest.raises(ValueError):
            guard.load_baseline(path)

    def test_shipped_baseline_matches_new_format(self, guard):
        """仓库里的基线文件必须是新格式（防止旧「整条 SQL」格式回潮）。

        清单为空同样合法：重复项收敛干净后就不该再登记豁免。
        """
        entries = guard.load_baseline(SCRIPTS / "query_count_baseline.json")
        for entry in entries:
            assert entry.endpoint.startswith("/api/")
            assert entry.max_repeat >= 2
            assert entry.reason


class TestDiscovery:
    """端点发现的取舍规则：保留无参 GET，跳过详情 / 导出 / 写操作 / 非 ViewSet。"""

    @pytest.fixture
    def endpoints(self, guard):
        resolver = _resolver(
            [
                _resolver(
                    [_leaf("user/", "list"), _leaf("user/<int:pk>/", "retrieve"), _leaf("user/export/", "export")]
                ),
                _resolver([_leaf("role/", "list"), _leaf("role/search-fields/", "search_fields")]),
                _resolver([_leaf("upload/", None, methods=("post",))]),
                _leaf("health/", None),
            ]
        )
        found, skipped = guard.discover_endpoints(resolver)
        return found, skipped

    def test_keeps_list_and_metadata_actions(self, endpoints):
        found, _ = endpoints
        assert [endpoint.path for endpoint in found] == ["/api/role/", "/api/user/", "/api/role/search-fields/"]

    def test_list_action_sorted_first(self, endpoints):
        found, _ = endpoints
        assert found[0].action == "list"

    def test_dynamic_and_export_skipped(self, endpoints):
        found, skipped = endpoints
        paths = [endpoint.path for endpoint in found]
        assert "/api/user/<int:pk>/" not in paths
        assert "/api/user/export/" not in paths
        assert any("export" in note for note in skipped)

    def test_non_viewset_and_write_only_ignored(self, endpoints):
        found, _ = endpoints
        paths = [endpoint.path for endpoint in found]
        assert "/health/" not in paths
        assert "/api/upload/" not in paths


class TestArgs:
    def test_threshold_below_two_rejected(self, guard):
        with pytest.raises(SystemExit):
            guard.parse_args(["--threshold", "1"])

    def test_seed_requires_prepare_db(self, guard):
        with pytest.raises(SystemExit):
            guard.parse_args(["--seed"])

    def test_defaults_are_bounded(self, guard):
        args = guard.parse_args([])
        assert args.threshold == 2
        assert args.max_endpoints == 40
        assert args.baseline == ""


class TestEnvironmentErrors:
    """环境不可用（库连不上 / 没有超管）必须退出码 2，不能伪装成「有重复」或假绿。"""

    @pytest.fixture(autouse=True)
    def _no_test_environment(self, guard, monkeypatch):
        # pytest-django 已 setup 过测试环境，脚本再调一次会 RuntimeError
        monkeypatch.setattr(guard, "setup_test_environment", lambda: None)

    def test_missing_superuser_returns_two(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_resolve_superuser", lambda create: None)
        assert guard.main(["--max-endpoints", "1"]) == 2

    def test_unreachable_database_returns_two(self, guard, monkeypatch):
        def boom(*args, **kwargs):
            raise guard.OperationalError("couldn't get a connection")

        monkeypatch.setattr(guard, "_resolve_superuser", boom)
        assert guard.main(["--max-endpoints", "1"]) == 2


class TestReportExitContract:
    """报告与退出码口径：有未豁免重复 → 1；只有豁免/探测失败 → 0。"""

    def test_exit_code_mapping(self, guard):
        endpoint = guard.Endpoint("/api/x", "list", "x.View")
        hit = guard.Measurement(endpoint=endpoint, status=200, repeats=[(3, "SELECT a")])
        assert guard.has_blocking(guard.collect_findings([hit], []))
        exempt = [guard.BaselineEntry(endpoint="/api/x", max_repeat=5)]
        assert not guard.has_blocking(guard.collect_findings([hit], exempt))
        assert not guard.has_blocking(guard.collect_findings([], []))


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status_code, data=None):
        self.status_code = status_code
        self.data = data


class _FakeClient:
    """按序返回预设响应的假 client（请求数超过预设时复用最后一个）。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def get(self, path, params=None):
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return self.responses[index]


class _RaisingClient:
    def get(self, path, params=None):
        raise RuntimeError("boom")


def _leaf(route, action=None, methods=("get",)):
    actions = {method: action for method in methods} if action else None
    return SimpleNamespace(pattern=route, callback=SimpleNamespace(actions=actions), url_patterns=None)


def _resolver(children):
    return SimpleNamespace(pattern="api/", url_patterns=children)
