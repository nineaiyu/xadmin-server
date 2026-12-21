# -*- coding: utf-8 -*-
"""升级前体检命令（upgrade_check）守护：判定分支 + 真实库对账 + JSON 输出与退出码。"""

import json
import re
import subprocess
from io import StringIO
from pathlib import Path
from unittest import mock

import pytest
from django.core.management import call_command
from django.db import connection, models
from django.db import migrations as django_migrations
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder

from identity.models import UserInfo
from system.management.commands.upgrade_check import collect_report, evaluate, is_post_split_legacy
from system.services.schema_drift import bounded_varchar_fields, collect_column_drift

REPO_ROOT = Path(__file__).resolve().parents[3]
#: 已发布的 5.0.x：其后的基线迁移被按原文件名重写，这些版本的库必须始终能被认出来
RELEASED_50X_TAGS = ("v5.0.0", "v5.0.1", "v5.0.2")
_MIGRATION_FILE_RE = re.compile(r"^([a-z_]+)/migrations/(\d{4}_[a-z0-9_]+)\.py$")
_DRIFT = {"table": "identity_userinfo", "column": "otp_secret_key", "expected_length": 256, "actual_length": 64}


def _report(
    orphan=(),
    legacy_orphan=(),
    pending=(),
    missing_tables=(),
    missing_columns=(),
    applied=1,
    pre_split=(),
    column_drift=(),
    orphan_apps=(),
    chain_apps=(),
    inplace=None,
    unknown_orphan=None,
    removed_plugin_orphan=(),
):
    report = {
        "migrations": {
            "applied": applied,
            "pending": list(pending),
            "orphan": list(orphan),
            "legacy_orphan": list(legacy_orphan),
            "removed_plugin_orphan": list(removed_plugin_orphan),
            "unknown_orphan": list(orphan) if unknown_orphan is None else list(unknown_orphan),
            "orphan_apps": list(orphan_apps),
            "chain_apps": list(chain_apps),
        },
        "schema": {
            "tables_checked": 1,
            "missing_tables": list(missing_tables),
            "missing_columns": list(missing_columns),
            "pre_split_tables": list(pre_split),
            "column_drift": list(column_drift),
        },
    }
    if inplace is not None:
        report["inplace"] = inplace
    return report


class TestEvaluate:
    def test_up_to_date(self):
        assert evaluate(_report()) == ("up-to-date", 0)

    def test_pending_marks_needs_migrate(self):
        assert evaluate(_report(pending=["dataset.0002_webhookdelivery_generation"])) == ("needs-migrate", 0)

    def test_orphan_wins_over_pending(self):
        report = _report(orphan=["system.0005_ai_profile"], pending=["dataset.0002_x"])
        assert evaluate(report) == ("legacy-chain", 1)

    def test_legacy_orphan_is_reconcilable(self):
        report = _report(legacy_orphan=["system.0002_monitor_monitoralert"])
        assert evaluate(report) == ("legacy-chain-reconcilable", 0)

    def test_removed_plugin_orphan_does_not_block(self):
        """已卸载但保留数据的插件迁移记录不是未知游离记录（不判 legacy-chain）。"""
        report = _report(
            removed_plugin_orphan=["xadmin_demo_plugin.0001_initial"],
            unknown_orphan=[],
        )
        assert evaluate(report) == ("up-to-date", 0)

    def test_unknown_orphan_still_blocks_beside_removed_plugin(self):
        """墓碑只豁免已卸载插件自己的记录，真正未知链路的游离记录仍阻断。"""
        report = _report(
            orphan=["legacy_app.0001_initial"],
            removed_plugin_orphan=["xadmin_demo_plugin.0001_initial"],
        )
        assert evaluate(report) == ("legacy-chain", 1)

    def test_missing_table_marks_schema_drift(self):
        assert evaluate(_report(missing_tables=["dataset_dynamicform"])) == ("schema-drift", 1)

    def test_missing_column_marks_schema_drift(self):
        report = _report(missing_columns=[{"table": "identity_userinfo", "columns": ["date_expired"]}])
        assert evaluate(report) == ("schema-drift", 1)

    def test_schema_drift_beats_reconcilable(self):
        report = _report(legacy_orphan=["system.0002_monitor_monitoralert"], missing_tables=["ops_monitor_monitor"])
        assert evaluate(report) == ("schema-drift", 1)

    def test_empty_database_is_needs_migrate_not_drift(self):
        """全新空库（首次安装）：没有任何已应用迁移时，缺表是 migrate 的正常前态。

        空库的 django_migrations 为空、业务表一张没有，若按「缺表 = schema-drift」判定，
        首次安装会被体检拦下（安装器 preflight 默认中止）。
        """
        report = _report(
            applied=0,
            pending=["system.0001_initial", "dataset.0001_initial"],
            missing_tables=["system_menu", "identity_userinfo"],
        )
        assert evaluate(report) == ("needs-migrate", 0)

    def test_empty_database_with_unknown_orphan_still_blocks(self):
        """未知游离记录（旧链路的库）即便没有已应用迁移也不能放行。"""
        report = _report(applied=0, orphan=["legacy_app.0001_initial"])
        assert evaluate(report) == ("legacy-chain", 1)

    def test_missing_column_on_empty_database_is_needs_migrate(self):
        report = _report(
            applied=0,
            pending=["identity.0001_initial"],
            missing_columns=[{"table": "identity_userinfo", "columns": ["date_expired"]}],
        )
        assert evaluate(report) == ("needs-migrate", 0)

    def test_pre_split_database_is_blocked_with_dedicated_verdict(self):
        """四域切分前的旧库（表名仍是 system_*）单独判定，不做账本认领。

        这类库的表名与列集都与合并链不一致——认领只写迁移记录，无法把它变成 5.0 的库，
        必须走「清库重建 + 回灌」；判定也不能笼统归到 legacy-chain（那样会误导用户以为
        版本号够就能原地升级）。
        """
        report = _report(pre_split=[{"legacy": "system_userinfo", "current": "identity_userinfo"}])
        assert evaluate(report) == ("legacy-chain-pre-split", 1)

    def test_pre_split_wins_over_reconcilable(self):
        """即使游离记录全部命中白名单，切分前的旧库也不得进入认领路径。"""
        report = _report(
            legacy_orphan=["system.0002_monitor_monitoralert"],
            pre_split=[{"legacy": "system_userinfo", "current": "identity_userinfo"}],
        )
        assert evaluate(report) == ("legacy-chain-pre-split", 1)

    def test_pre_split_wins_over_column_drift(self):
        """切分前的旧库本身就有列定义差异：仍先按预演结论判定，不落到 schema-drift。"""
        report = _report(
            pre_split=[{"legacy": "system_userinfo", "current": "identity_userinfo"}], column_drift=[_DRIFT]
        )
        assert evaluate(report) == ("legacy-chain-pre-split", 1)

    def test_column_drift_marks_schema_drift(self):
        """同名迁移被改写：表与列都不缺、只有列定义停旧——同样判 schema-drift。"""
        assert evaluate(_report(column_drift=[_DRIFT])) == ("schema-drift", 1)

    def test_column_drift_beats_reconcilable(self):
        report = _report(legacy_orphan=["system.0002_monitor_monitoralert"], column_drift=[_DRIFT])
        assert evaluate(report) == ("schema-drift", 1)

    def test_unknown_orphan_beats_column_drift(self):
        """旧链库同时带着旧迁移记录与列漂移：仍先按迁移记录判 legacy-chain（优先级不变）。"""
        report = _report(orphan=["audit.0003_operationlog_trgm_indexes"], column_drift=[_DRIFT])
        assert evaluate(report) == ("legacy-chain", 1)

    def test_post_split_legacy_with_capable_inplace_is_inplace_capable(self):
        """5.0.x 形态（游离记录来自当前链内 app、表名已新）：结构可对齐时给原地升级路径。"""
        report = _report(
            orphan=["audit.0003_operationlog_trgm_indexes"],
            orphan_apps=["audit"],
            chain_apps=["audit", "identity", "system"],
            inplace={"capable": True, "shape": "post-split", "blockers": []},
        )
        assert evaluate(report) == ("legacy-inplace-capable", 0)

    def test_post_split_legacy_without_inplace_report_stays_legacy_chain(self):
        """没有预演信息（纯函数调用方）时保持保守：仍判 legacy-chain。"""
        report = _report(
            orphan=["audit.0003_operationlog_trgm_indexes"],
            orphan_apps=["audit"],
            chain_apps=["audit"],
        )
        assert evaluate(report) == ("legacy-chain", 1)

    def test_orphan_from_unknown_app_is_not_inplace_capable(self):
        """游离记录来自当前链外的 app（如已下线第三方 app）：即便预演可对齐也不放行。"""
        report = _report(
            orphan=["silk.0001_initial"],
            orphan_apps=["silk"],
            chain_apps=["audit", "identity"],
            inplace={"capable": True, "shape": "post-split", "blockers": []},
        )
        assert evaluate(report) == ("legacy-chain", 1)

    def test_blocked_post_split_legacy_stays_legacy_chain(self):
        report = _report(
            orphan=["audit.0003_operationlog_trgm_indexes"],
            orphan_apps=["audit"],
            chain_apps=["audit"],
            inplace={"capable": False, "shape": "post-split", "blockers": ["x"]},
        )
        assert evaluate(report) == ("legacy-chain", 1)

    def test_is_post_split_legacy_requires_orphans_within_chain_apps(self):
        assert is_post_split_legacy({"orphan_apps": ["audit"], "chain_apps": ["audit", "identity"]}) is True
        assert is_post_split_legacy({"orphan_apps": ["silk"], "chain_apps": ["audit"]}) is False
        assert is_post_split_legacy({"orphan_apps": [], "chain_apps": ["audit"]}) is False

    def test_column_drift_on_empty_database_is_needs_migrate(self):
        """全新空库不参与结构判据（与缺表缺列同口径）。"""
        report = _report(applied=0, pending=["identity.0001_initial"], column_drift=[_DRIFT])
        assert evaluate(report) == ("needs-migrate", 0)

    def test_report_without_column_drift_key_still_evaluates(self):
        """报告里没有 column_drift 键（旧调用方手工拼的报告）时判定不受影响。"""
        report = _report()
        del report["schema"]["column_drift"]
        assert evaluate(report) == ("up-to-date", 0)


def _shorten(column: str = "otp_secret_key") -> None:
    """把 identity_userinfo 的一个定长 varchar 列改回 5.0.x 的长度（DDL 随用例事务回滚）。"""
    with connection.cursor() as cursor:
        cursor.execute(f"alter table identity_userinfo alter column {column} type varchar(64)")


def _write_removed_tombstone(tmp_path, package_id, apps, version="0.1.0"):
    """在临时 ``PROJECT_DIR/plugins/.removed/<id>/`` 写入最小墓碑清单。"""

    tombstone = tmp_path / "plugins" / ".removed" / package_id
    tombstone.mkdir(parents=True)
    (tombstone / "xadmin.json").write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "id": package_id,
                "name": package_id,
                "version": version,
                "backend": {"apps": list(apps)},
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.django_db
class TestAgainstRealDatabase:
    def test_current_database_is_consistent(self):
        """测试库刚跑完全链迁移：无游离记录、无缺表缺列。"""
        report = collect_report(connection)
        assert report["migrations"]["orphan"] == []
        assert report["schema"]["missing_tables"] == []
        assert report["schema"]["missing_columns"] == []
        assert evaluate(report) == ("up-to-date", 0)

    def test_current_database_has_no_column_drift(self):
        """测试库由当前链迁出：定长 varchar 列的长度与模型声明逐一相符（且比对面非空）。"""
        assert bounded_varchar_fields(UserInfo, connection)["otp_secret_key"] == 256
        assert collect_column_drift(connection) == []
        assert collect_report(connection)["schema"]["column_drift"] == []

    def test_shortened_varchar_column_is_schema_drift(self):
        """5.0.x 形态的漂移：同名迁移把 otp_secret_key 从 varchar(64) 改成了 varchar(256)。

        旧库里这条迁移已记为「已应用」，表在、列也在——缺表缺列检查看不见，只有比对列长度才能发现。
        """
        _shorten()
        report = collect_report(connection)
        assert report["schema"]["missing_columns"] == []
        assert report["schema"]["column_drift"] == [_DRIFT]
        assert evaluate(report) == ("schema-drift", 1)

    def test_pending_alter_field_explains_column_drift(self):
        """待应用迁移（AlterField 扩列）会改写的列不算漂移：那是 migrate 的正常增量。

        6.0.0 基线迁移按当前模型生成，不再保留历史的 ``AlterField`` 增量；这里用合成待应用迁移
        （按模型当前定义重写 ``identity_userinfo.otp_secret_key``）验证判定路径：无待应用迁移时
        旧长度仍报漂移，有待应用 AlterField 时归入 needs-migrate（可继续）。
        """
        _shorten()
        assert collect_column_drift(connection) == [_DRIFT]
        pending = ["identity.0099_pending_otp_widen"]
        fake_migration = django_migrations.Migration("0099_pending_otp_widen", "identity")
        fake_migration.operations = [
            django_migrations.AlterField(
                model_name="userinfo",
                name="otp_secret_key",
                field=models.CharField(blank=True, default="", max_length=256),
            )
        ]

        class _FakeLoader:
            def __init__(self, *args, **kwargs):
                self.disk_migrations = {("identity", "0099_pending_otp_widen"): fake_migration}

        with mock.patch("django.db.migrations.loader.MigrationLoader", _FakeLoader):
            assert collect_column_drift(connection, pending=pending) == []
        report = _report(pending=pending, column_drift=[])
        assert evaluate(report) == ("needs-migrate", 0)

    def test_varchar_column_of_unbounded_type_is_drift(self):
        """声明为定长 varchar 的列在库里成了非定长字符列：同样算漂移（实际长度记为 null）。"""
        with connection.cursor() as cursor:
            cursor.execute("alter table identity_userinfo alter column otp_secret_key type text")
        assert collect_column_drift(connection) == [{**_DRIFT, "actual_length": None}]

    def test_missing_table_is_left_to_the_missing_table_check(self):
        """表不存在时不在漂移清单里重复报告（缺表由缺表检查负责）。"""
        original = connection.introspection.table_names

        def fake_table_names(cursor):
            return [name for name in original(cursor) if name != "identity_userinfo"]

        _shorten()
        with mock.patch.object(connection.introspection, "table_names", side_effect=fake_table_names):
            assert collect_column_drift(connection) == []

    def test_orphan_record_detected(self):
        recorder = MigrationRecorder(connection)
        recorder.record_applied("legacy_app", "0001_initial")
        report = collect_report(connection)
        assert "legacy_app.0001_initial" in report["migrations"]["orphan"]
        assert evaluate(report) == ("legacy-chain", 1)

    def test_legacy_4x_record_is_reconcilable(self):
        """4.2.5 链的游离记录可认领（不阻断升级），与未知链路区分开。"""
        recorder = MigrationRecorder(connection)
        recorder.record_applied("task", "0003_periodictaskowner")
        report = collect_report(connection)
        assert "task.0003_periodictaskowner" in report["migrations"]["legacy_orphan"]
        assert report["migrations"]["unknown_orphan"] == []
        assert evaluate(report) == ("legacy-chain-reconcilable", 0)

    def test_removed_plugin_record_is_not_legacy_chain(self, tmp_path, monkeypatch):
        """已卸载插件（墓碑存在、app 未装配）的遗留迁移记录不阻断升级。"""
        from django.conf import settings

        _write_removed_tombstone(tmp_path, "xadmin_demo_plugin", ["xadmin_demo_plugin"])
        monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))
        MigrationRecorder(connection).record_applied("xadmin_demo_plugin", "0001_initial")
        report = collect_report(connection)
        assert report["migrations"]["removed_plugin_orphan"] == ["xadmin_demo_plugin.0001_initial"]
        assert report["migrations"]["unknown_orphan"] == []
        assert evaluate(report) == ("up-to-date", 0)

    def test_removed_tombstone_does_not_mask_unknown_orphan(self, tmp_path, monkeypatch):
        """墓碑存在时真正未知 app 的游离记录仍按 legacy-chain 阻断。"""
        from django.conf import settings

        _write_removed_tombstone(tmp_path, "xadmin_demo_plugin", ["xadmin_demo_plugin"])
        monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))
        recorder = MigrationRecorder(connection)
        recorder.record_applied("xadmin_demo_plugin", "0001_initial")
        recorder.record_applied("legacy_app", "0001_initial")
        report = collect_report(connection)
        assert report["migrations"]["removed_plugin_orphan"] == ["xadmin_demo_plugin.0001_initial"]
        assert report["migrations"]["unknown_orphan"] == ["legacy_app.0001_initial"]
        assert evaluate(report) == ("legacy-chain", 1)

    def test_tombstone_of_installed_app_does_not_hide_real_orphan(self, tmp_path, monkeypatch):
        """墓碑里的 app 若仍在当前迁移链内，其游离记录仍按未知链路处理（过期墓碑不豁免）。"""
        from django.conf import settings

        _write_removed_tombstone(tmp_path, "audit", ["audit"], version="1.0.0")
        monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))
        MigrationRecorder(connection).record_applied("audit", "0003_operationlog_trgm_indexes")
        report = collect_report(connection)
        assert report["migrations"]["removed_plugin_orphan"] == []
        assert "audit.0003_operationlog_trgm_indexes" in report["migrations"]["unknown_orphan"]


@pytest.mark.django_db
class TestCommandOutput:
    def test_json_output(self):
        out = StringIO()
        call_command("upgrade_check", "--json", stdout=out)
        payload = json.loads(out.getvalue())
        assert payload["verdict"] == "up-to-date"
        assert payload["exit_code"] == 0
        assert payload["schema"]["tables_checked"] > 0

    def test_legacy_chain_exits_nonzero(self):
        MigrationRecorder(connection).record_applied("legacy_app", "0001_initial")
        out = StringIO()
        with pytest.raises(SystemExit) as excinfo:
            call_command("upgrade_check", "--json", stdout=out)
        assert excinfo.value.code == 1
        assert json.loads(out.getvalue())["verdict"] == "legacy-chain"

    def test_column_drift_exits_nonzero(self):
        _shorten()
        out = StringIO()
        with pytest.raises(SystemExit) as excinfo:
            call_command("upgrade_check", "--json", stdout=out)
        assert excinfo.value.code == 1
        payload = json.loads(out.getvalue())
        assert payload["verdict"] == "schema-drift"
        assert payload["schema"]["column_drift"] == [_DRIFT]

    def test_human_readable_output_lists_column_drift(self):
        _shorten()
        out = StringIO()
        with pytest.raises(SystemExit):
            call_command("upgrade_check", stdout=out)
        rendered = out.getvalue()
        assert (
            "列定义漂移（定长 varchar 长度与模型不符）：identity_userinfo.otp_secret_key "
            "应为 varchar(256)，实际 varchar(64)"
        ) in rendered
        assert "结论：schema-drift" in rendered

    def test_human_readable_output(self):
        out = StringIO()
        call_command("upgrade_check", stdout=out)
        rendered = out.getvalue()
        assert "upgrade-check" in rendered
        assert "结论：up-to-date" in rendered


def _git_lines(*args: str) -> list[str] | None:
    """只读 git 调用；git 不可用 / 对象缺失（浅克隆、单仓检出）时返回 None，由调用方跳过。"""
    result = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    return None if result.returncode != 0 else result.stdout.splitlines()


class TestReleasedChainGuard:
    """已发布的 5.0.x 库必须始终被判为 legacy-chain，而不是碰巧。"""

    @pytest.mark.parametrize("tag", RELEASED_50X_TAGS)
    def test_released_records_stay_off_the_current_chain(self, tag):
        """发布 tag 上的旧记录里，至少有一条不在当前链中。

        5.0.x 的库把这些记录记为「已应用」；只要其中一条不在当前链，对账就会报未知游离记录，
        判定落到 ``legacy-chain``（退出码 1）。若将来当前链重新采用了全部旧记录名，本用例失败：
        那时 5.0.x 库的识别只剩列定义漂移一项，必须有意识地确认后再改这里。
        只比对当前仍存在的 app（已整体下线的 app，其记录天然是未知游离，不构成有效守护）。
        """
        lines = _git_lines("ls-tree", "-r", "--name-only", tag)
        if lines is None:
            pytest.skip(f"读不到 {tag} 的内容（浅克隆 / 没有 git 历史）")
        released = set()
        for line in lines:
            matched = _MIGRATION_FILE_RE.match(line)
            if matched:
                released.add((matched.group(1), matched.group(2)))
        current = set(MigrationLoader(None, ignore_no_migrations=False).disk_migrations)
        current_apps = {app for app, _name in current}
        released = {record for record in released if record[0] in current_apps}
        assert released, f"{tag} 上没有可解析的迁移文件"
        assert released - current, f"{tag} 的迁移记录名全部被当前链重新采用：5.0.x 的库将不再被判为 legacy-chain"
