# -*- coding: utf-8 -*-
"""种子发现 / 规划 / 校验的守护测试（``system/services/seeding``）。

锁定三件事：

1. **零行为变化**：未迁移任何 app 时，平台层装载顺序必须与拆分前的历史模型序完全一致；
2. **计划可计算**：依赖闭包、拓扑排序、成环与未知应用都要有确定结论，不依赖目录遍历顺序；
3. **问题可定位**：主键重复 / 模型未注册 / 清单写错都带文件与行号，且 ``--list`` / ``--check`` 不写库。
"""

import json
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.commands.loaddata import Command as LoadDataCommand

from system.management.commands.load_init_json import Command as LoadInitJsonCommand
from system.services.seeding import (
    PLATFORM,
    Discovery,
    SeedFileSpec,
    SeedManifest,
    SeedPlan,
    SeedPlanError,
    build_plan,
    discover,
    parse_manifest,
    platform_dir,
    read_specs,
    validate_plan,
)


def _manifest(app: str, *, depends=(), files=()) -> SeedManifest:
    return SeedManifest(app=app, depends=tuple(depends), files=tuple(files))


def _spec(app: str, model: str, path: Path, *, order: int = 10, kind: str = "contract") -> SeedFileSpec:
    return SeedFileSpec(app=app, model=model, path=path, kind=kind, order=order)


def _write(path: Path, rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return path


class TestPlatformPlan:
    """平台层顺序即历史顺序：这是「拆分不改变任何行为」的基线。"""

    def test_plan_covers_every_legacy_model(self):
        """拆分后模型分散在各层（示例层也算），但覆盖的模型集合必须与历史清单一致。"""

        plan = build_plan(discover(), include_sample=True)
        expected = [model._meta.label_lower for model in LoadInitJsonCommand.model_names]
        assert sorted(plan.model_labels()) == sorted(expected)
        assert len(plan.model_labels()) == len(expected)

    def test_layer_internal_order_follows_legacy(self):
        """每层内部的模型顺序必须遵循历史拓扑序（menumeta → menu → … → modellabelfield）。"""

        plan = build_plan(discover())
        legacy = [model._meta.label_lower for model in LoadInitJsonCommand.model_names]
        for specs in (plan.platform, *plan.files.values()):
            indices = [legacy.index(spec.model) for spec in specs]
            assert indices == sorted(indices), [spec.model for spec in specs]

    def test_platform_files_live_under_loadjson(self):
        plan = build_plan(discover())
        assert plan.platform
        assert all(spec.path.parent == platform_dir() for spec in plan.platform)

    def test_manifest_declares_only_platform_owned_files(self):
        raw = json.loads((platform_dir() / "manifest.json").read_text(encoding="utf-8"))
        assert raw["app"] == PLATFORM
        assert {item["name"] for item in raw["files"]} <= {spec.name for spec in build_plan(discover()).platform}


class TestPlanComposition:
    """依赖闭包与顺序计算（不依赖真实文件，纯结构）。"""

    def _discovery(self) -> Discovery:
        manifests = {
            "alpha": _manifest("alpha", depends=("beta",), files=[_spec("alpha", "x.alpha", Path("/tmp/a.json"))]),
            "beta": _manifest("beta", files=[_spec("beta", "x.beta", Path("/tmp/b.json"))]),
            "gamma": _manifest("gamma", files=[_spec("gamma", "x.gamma", Path("/tmp/g.json"))]),
        }
        return Discovery(platform=SeedManifest(app=PLATFORM), manifests=manifests)

    def test_dependency_closure_adds_upstream_and_orders_it_first(self):
        plan = build_plan(self._discovery(), apps=["alpha"])
        assert plan.apps == ("beta", "alpha")
        assert any("按依赖补充装载" in note for note in plan.notes)

    def test_unselected_apps_are_excluded(self):
        plan = build_plan(self._discovery(), apps=["gamma"])
        assert plan.apps == ("gamma",)
        assert "alpha" not in plan.files

    def test_unknown_app_fails_closed(self):
        with pytest.raises(SeedPlanError, match="未知应用"):
            build_plan(self._discovery(), apps=["missing"])

    def test_missing_dependency_fails_closed(self):
        discovery = Discovery(
            platform=SeedManifest(app=PLATFORM),
            manifests={"alpha": _manifest("alpha", depends=("ghost",))},
        )
        with pytest.raises(SeedPlanError, match="seeds/manifest.json"):
            build_plan(discovery, apps=["alpha"])

    def test_cycle_fails_closed(self):
        discovery = Discovery(
            platform=SeedManifest(app=PLATFORM),
            manifests={
                "alpha": _manifest("alpha", depends=("beta",)),
                "beta": _manifest("beta", depends=("alpha",)),
            },
        )
        with pytest.raises(SeedPlanError, match="成环"):
            build_plan(discovery, apps=["alpha"])

    def test_sample_files_are_excluded_by_default(self):
        discovery = Discovery(
            platform=SeedManifest(app=PLATFORM),
            manifests={
                "alpha": SeedManifest(
                    app="alpha",
                    files=(_spec("alpha", "x.alpha", Path("/tmp/a.json")),),
                    sample=(_spec("alpha", "x.alpha", Path("/tmp/sample/a.json"), kind="sample"),),
                )
            },
        )
        assert build_plan(discovery, apps=["alpha"]).samples == ()
        assert len(build_plan(discovery, apps=["alpha"], include_sample=True).samples) == 1

    def test_platform_sample_declarations_are_planned(self):
        """平台层清单的 ``sample`` 声明同样要进计划（否则被静默忽略）。

        ``loadjson/manifest.json`` 与 app 层清单同构，``sample`` 是合法声明；漏读会让
        ``--with-sample`` 装不到这批示例数据，``--check`` 也校验不到它们的结构问题。
        """

        sample = _spec(PLATFORM, "system.menu", Path("/tmp/loadjson/sample/menu.json"), kind="sample")
        discovery = Discovery(platform=SeedManifest(app=PLATFORM, sample=(sample,)), manifests={})

        assert build_plan(discovery).samples == ()
        assert build_plan(discovery, include_sample=True).samples == (sample,)


class TestManifestParsing:
    def test_valid_manifest(self, tmp_path):
        path = _write(
            tmp_path / "manifest.json",
            {
                "version": 1,
                "app": "alpha",
                "depends": ["system"],
                "url_prefixes": ["api/alpha/"],
                "files": [{"name": "menu.json", "model": "system.menu", "order": 20}],
            },
        )
        manifest, problems = parse_manifest(path, expected_app="alpha")
        assert manifest is not None and manifest.files[0].name == "menu.json"
        assert problems == []

    def test_app_mismatch_is_reported(self, tmp_path):
        path = _write(tmp_path / "manifest.json", {"version": 1, "app": "beta", "files": []})
        _manifest_obj, problems = parse_manifest(path, expected_app="alpha")
        assert any(problem.code == "MANIFEST_APP_MISMATCH" for problem in problems)

    def test_unknown_kind_is_reported(self, tmp_path):
        path = _write(
            tmp_path / "manifest.json",
            {"version": 1, "app": "alpha", "files": [{"name": "menu.json", "model": "system.menu", "kind": "weird"}]},
        )
        _manifest_obj, problems = parse_manifest(path, expected_app="alpha")
        assert any(problem.code == "MANIFEST_INVALID" and "kind" in problem.message for problem in problems)

    def test_sample_outside_sample_dir_is_reported(self, tmp_path):
        path = _write(
            tmp_path / "manifest.json",
            {"version": 1, "app": "alpha", "sample": [{"name": "demo.json", "model": "system.menu"}]},
        )
        _manifest_obj, problems = parse_manifest(path, expected_app="alpha")
        assert any("sample/" in problem.message for problem in problems)

    def test_path_traversal_is_rejected(self, tmp_path):
        path = _write(
            tmp_path / "manifest.json",
            {"version": 1, "app": "alpha", "files": [{"name": "../menu.json", "model": "system.menu"}]},
        )
        _manifest_obj, problems = parse_manifest(path, expected_app="alpha")
        assert any(problem.code == "MANIFEST_INVALID" for problem in problems)


class TestValidate:
    def test_duplicate_pk_in_same_layer_is_error(self, tmp_path):
        row = {"model": "system.menu", "pk": "same", "fields": {}}
        first = _spec("alpha", "system.menu", _write(tmp_path / "a" / "menu.json", [row]))
        second = _spec("alpha", "system.menu", _write(tmp_path / "a" / "menu2.json", [row]))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (first, second)}))
        assert any(problem.code == "SEED_PK_DUPLICATE" for problem in result.problems)
        assert result.has_error()

    def test_duplicate_pk_across_layers_is_warning(self, tmp_path):
        row = {"model": "system.menu", "pk": "same", "fields": {}}
        platform = _spec(PLATFORM, "system.menu", _write(tmp_path / "menu.json", [row]))
        app = _spec("alpha", "system.menu", _write(tmp_path / "app" / "menu.json", [row]))
        result = validate_plan(SeedPlan(platform=(platform,), apps=("alpha",), files={"alpha": (app,)}))
        assert [problem.code for problem in result.problems] == ["SEED_PK_OVERRIDE"]
        assert not result.has_error()

    def test_model_mismatch_is_reported(self, tmp_path):
        spec = _spec(
            "alpha", "system.menu", _write(tmp_path / "menu.json", [{"model": "system.x", "pk": "1", "fields": {}}])
        )
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (spec,)}))
        assert any(problem.code == "SEED_MODEL_MISMATCH" for problem in result.problems)

    def test_unknown_model_is_reported(self, tmp_path):
        spec = _spec("alpha", "nope.nothing", _write(tmp_path / "x.json", []))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (spec,)}))
        assert any(problem.code == "SEED_MODEL_UNKNOWN" for problem in result.problems)

    def test_missing_file_is_reported(self, tmp_path):
        result = validate_plan(
            SeedPlan(apps=("alpha",), files={"alpha": (_spec("alpha", "system.menu", tmp_path / "none.json"),)})
        )
        assert any(problem.code == "SEED_FILE_MISSING" for problem in result.problems)

    def test_orphan_menumeta_is_warning(self, tmp_path):
        meta = {"model": "system.menumeta", "pk": "meta-orphan", "fields": {"title": "孤立元数据"}}
        menu = {"model": "system.menu", "pk": "menu-1", "fields": {"meta": None}}
        meta_spec = _spec("alpha", "system.menumeta", _write(tmp_path / "a" / "menumeta.json", [meta]))
        menu_spec = _spec("alpha", "system.menu", _write(tmp_path / "a" / "menu.json", [menu]))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (meta_spec, menu_spec)}))
        assert [problem.code for problem in result.problems] == ["MENUMETA_ORPHAN"]
        assert not result.has_error()

    def test_referenced_menumeta_is_clean(self, tmp_path):
        meta = {"model": "system.menumeta", "pk": "meta-used", "fields": {"title": "在用元数据"}}
        menu = {"model": "system.menu", "pk": "menu-1", "fields": {"meta": "meta-used"}}
        meta_spec = _spec("alpha", "system.menumeta", _write(tmp_path / "a" / "menumeta.json", [meta]))
        menu_spec = _spec("alpha", "system.menu", _write(tmp_path / "a" / "menu.json", [menu]))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (meta_spec, menu_spec)}))
        assert not any(problem.code == "MENUMETA_ORPHAN" for problem in result.problems)

    def test_malformed_row_is_reported_not_crash(self, tmp_path):
        """坏行（非对象 / 缺 fields）必须报 SEED_ROW_INVALID，不能让后续检查抛异常。"""
        spec = _spec("alpha", "system.menu", _write(tmp_path / "menu.json", ["oops", {"pk": "x"}]))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (spec,)}))
        codes = [problem.code for problem in result.problems]
        assert codes.count("SEED_ROW_INVALID") == 2
        assert result.has_error()

    def test_duplicate_natural_key_inside_seed_is_error(self, tmp_path):
        """种子面内「不同 pk、相同自然键」必须在校验期报错。

        loaddata 是单事务：两行同 code/name 会在装库时撞唯一约束并回滚**全部**种子
        （含菜单与权限点），报错信息与具体文件无关，排查成本极高。
        """
        rows = [
            {"model": "system.systemconfig", "pk": "cfg-a", "fields": {"key": "SAME_KEY", "value": "1"}},
            {"model": "system.systemconfig", "pk": "cfg-b", "fields": {"key": "SAME_KEY", "value": "2"}},
        ]
        spec = _spec("alpha", "system.systemconfig", _write(tmp_path / "systemconfig.json", rows))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (spec,)}))
        problems = [problem for problem in result.problems if problem.code == "SEED_UNIQUE_IN_SEED"]
        assert problems and "SAME_KEY" in problems[0].message
        assert result.has_error()

    def test_duplicate_under_conditional_unique_is_error(self, tmp_path):
        """条件唯一约束（``deleted_at IS NULL``）同样要判：数据库兜底是整批回滚，不是跳过。"""
        rows = [
            {"model": "system.menu", "pk": "menu-a", "fields": {"name": "list:Dup", "menu_type": 2}},
            {"model": "system.menu", "pk": "menu-b", "fields": {"name": "list:Dup", "menu_type": 2}},
        ]
        spec = _spec("alpha", "system.menu", _write(tmp_path / "menu.json", rows))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (spec,)}))
        problems = [problem for problem in result.problems if problem.code == "SEED_UNIQUE_IN_SEED"]
        assert problems and "list:Dup" in problems[0].message and "条件唯一" in problems[0].message
        assert result.has_error()

    def test_soft_deleted_duplicate_is_not_a_conflict(self, tmp_path):
        """条件不成立的行不参与判定（软删除行释放同名），无重复时保持 0 error。"""
        rows = [
            {"model": "system.menu", "pk": "menu-a", "fields": {"name": "list:Dup", "menu_type": 2}},
            {
                "model": "system.menu",
                "pk": "menu-b",
                "fields": {"name": "list:Dup", "menu_type": 2, "deleted_at": "2026-01-01T00:00:00Z"},
            },
        ]
        spec = _spec("alpha", "system.menu", _write(tmp_path / "menu.json", rows))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (spec,)}))
        assert [problem for problem in result.problems if problem.code == "SEED_UNIQUE_IN_SEED"] == []
        assert not result.has_error()

    def test_partial_index_on_single_field_is_error(self, tmp_path):
        """字典类型层（parent 为空）的 code 全局唯一由部分索引兜底：校验期就要报错。"""
        rows = [
            {"model": "system.datadict", "pk": "dict-a", "fields": {"code": "same", "parent": None}},
            {"model": "system.datadict", "pk": "dict-b", "fields": {"code": "same", "parent": None}},
        ]
        spec = _spec("alpha", "system.datadict", _write(tmp_path / "datadict.json", rows))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (spec,)}))
        problems = [problem for problem in result.problems if problem.code == "SEED_UNIQUE_IN_SEED"]
        assert problems and "code=same" in problems[0].message
        assert result.has_error()

    def test_partial_index_with_condition_field_is_error(self, tmp_path):
        """带条件字段的组合唯一（同一父节点下 code 唯一）同样判重。"""
        rows = [
            {"model": "system.datadict", "pk": "dict-root", "fields": {"code": "group", "parent": None}},
            {"model": "system.datadict", "pk": "dict-a", "fields": {"code": "same", "parent": "dict-root"}},
            {"model": "system.datadict", "pk": "dict-b", "fields": {"code": "same", "parent": "dict-root"}},
        ]
        spec = _spec("alpha", "system.datadict", _write(tmp_path / "datadict.json", rows))
        result = validate_plan(SeedPlan(apps=("alpha",), files={"alpha": (spec,)}))
        problems = [problem for problem in result.problems if problem.code == "SEED_UNIQUE_IN_SEED"]
        assert problems and "parent=dict-root" in problems[0].message and "code=same" in problems[0].message
        assert result.has_error()

    def test_shipped_seed_files_are_clean(self):
        """仓库内种子必须通过结构 + 归属校验（进 CI 的硬门禁）。"""

        discovery = discover()
        result = validate_plan(build_plan(discovery), manifests=discovery.manifests)
        assert [problem for problem in result.problems if problem.level == "error"] == []
        assert result.ownership is not None
        assert not any(problem.code == "OWNERSHIP_PREFIX_UNCOVERED" for problem in result.problems)

    def test_shipped_seeds_cover_every_menu_and_field_row(self):
        """归属必须是全量的：菜单与字段树的每一行都要有明确归属。"""

        discovery = discover()
        result = validate_plan(build_plan(discovery), manifests=discovery.manifests)
        summary = result.ownership
        assert summary is not None
        # 2026-10 字段/设置页改只读台账 + 投递审计禁删：菜单 714 → 696、权限点 623 → 621；
        # 2026-10 我的管辖独立权限点：菜单 696 → 697、权限点 621 → 622；
        # 2026-10 Webhook 密钥轮换权限点：菜单 697 → 698、权限点 622 → 623
        # 2026-10 文件中心独立 stats 权限点：菜单 698 → 699、权限点 623 → 624
        # 2026-10 定时任务拆批量路由 + cron 预览/引用、巡检进度、规则/委托影响面、
        # 通知全读：菜单 +6（并移除重复 batchUpdate 权限点）、权限点 +6
        # 2026-10 开放平台设置页：菜单 +11（1 页面 + 10 权限点）、权限点 +10
        # 2026-10 Webhook 通知渠道权限点（归属通知渠道页）：菜单 +3、权限点 +3
        # 2026-10 AI 日报/字段草案 + MCP 调用审计报表：菜单 +5、权限点 +5；字段 +7
        # 2026-10 清理死权限点 retrieve:SystemUserLoginLog（无 detail 路由）：菜单 -1、权限点 -1、白名单 -3
        # 2026-10 验证码设置拆总配置/图片/交互式：菜单 +5（1 页面 + 4 权限点）、权限点 +4
        # 2026-10 验证码预览端点：菜单 +2、权限点 +2
        # 2026-10 设置页归类：新增通知渠道/账号安全 2 个页面（权限点仅换父菜单）
        # 2026-10 读写共码收口：验证码风险规则 PUT 拆独立权限点（菜单 +1、权限点 +1）
        # 2026-10 执行历史收敛（执行参数不进序列化面）：args/kwargs 出序列化面 → 字段树种子 -2
        # 2026-10 报表/大屏版本化：新增 versions/rollback 4 个权限点（菜单 +4、权限点 +4）
        # 2026-10 AI「测试连接」下沉 celery：新增 testResult 结果回读权限点（菜单 +1）
        # 2026-10 数据集元数据端点统一走父级 list 权限：移除运行期不命中的 meta 权限点（菜单 -1、权限点 -1）
        # 2026-10 知识块向量列收敛为 pgvector 单存储：字段树移除历史二进制列（字段 -1）
        # 2026-11 改密口令加密挑战端点：新增 passwordChallenge:UserInfo 权限点（菜单 +1、权限点 +1）
        # 2026-12 助手页「新对话」清空历史端点：新增 clearHistory:AiAssistant 权限点（菜单 +1、权限点 +1）
        # 2026-12 知识库检索测试台：新增 testRetrieve:AiKnowledge 权限点（菜单 +1、权限点 +1）
        # 2026-12 多会话管理：conversations/feedback/messages 权限点 +3；聊天室 AI 新对话 clear:ChatRoom +1（菜单 +4、权限点 +4）
        # 2026-12 审批增强：新增 node_type / node_assignees / sequence / branch_key / branch_state
        # 等字段树，并随 sync_field_permissions --app approval,dataset --update-seed 带入两个应用
        # 既有字段树的历史漂移（字段 +55、字段权限 grant +2；非本轮语义变更）
        # 2026-12 系统管理菜单分组：新增「组织与权限 / 平台配置 / 安全与运维 / 开发工具」4 个目录（菜单 +4）
        # 2026-12 全量菜单分组：审批中心 / 集成中心 / 系统设置各增 2 个分组目录（菜单 +6）
        # 2026-12 外部身份源与平台能力补点：LDAP 同步状态/触发、SCIM 示例调用、报表投递计划、
        # 验证码风控策略/演练共 6 个权限点（菜单 +6、权限点 +6）
        # 2026-12 运行时插件管理：复用 SystemCodeGen 页面挂 8 个端点权限点（菜单 +8、权限点 +8）
        # 2026-12 运行时插件回滚端点：新增 rollback:SystemCodeGen 权限点（菜单 +1、权限点 +1）
        # 2026-12 插件配置 Schema 保存端点：新增 packageSettings:SystemConfig / packageSettings:UserConfig
        # 权限点（菜单 +2、权限点 +2）
        # 2026-12 运行时扩展管理：新增 list/install/remove:ExtensionAdmin 3 个权限点（菜单 +3、权限点 +3）
        # 2026-12 运行时插件 HTTP 卸载端点：新增 remove:SystemCodeGen 权限点（菜单 +1、权限点 +1）
        # 2026-12 运行时插件路由表只读端点：新增 routes:SystemCodeGen 权限点（菜单 +1、权限点 +1）
        # 2026-12 运行时插件/扩展管理拆出独立 SystemPlugin 页面（权限点仅改名并迁父页面）：菜单 +1、权限点不变
        # 2026-12 DataPermission 字段树补反查列 roles（字段 +1；统计列补入既有白名单不增字段）
        # 2026-12 插件市场官方包：新增 PluginMarket 页面 + 14 个权限点（菜单 +15、权限点 +14）
        # 2026-12 运行时插件授权端点：listGrants/updateGrants:SystemPlugin 2 个权限点（菜单 +2、权限点 +2）
        assert summary.totals["menu"] == 804
        assert summary.totals["field"] == 2218
        assert summary.totals["grant"] == 252
        assert summary.permission_total == 713


class TestRows:
    def test_same_model_from_two_layers_merges_in_load_order(self, tmp_path):
        row_a = {"model": "system.menu", "pk": "a", "fields": {}}
        row_b = {"model": "system.menu", "pk": "b", "fields": {}}
        platform = _spec(PLATFORM, "system.menu", _write(tmp_path / "menu.json", [row_a, row_b]))
        app = _spec("alpha", "system.menu", _write(tmp_path / "app" / "menu.json", [row_a]))
        rows, non_empty = read_specs([platform, app])
        assert [row["pk"] for row in rows["system.menu"]] == ["a", "b", "a"]
        assert len(non_empty) == 2


class TestUnregisteredModels:
    """未注册模型（裁剪发行版 / 改名）按「跳过」处理：不能抛 LookupError 中断装载后处理。"""

    def test_legacy_models_skips_unregistered(self, monkeypatch):
        from system.services.seeding import legacy as legacy_module

        class _Registry:
            """最小 app registry 替身：只认识一个 label，其余按 Django 口径抛 LookupError。"""

            def get_model(self, label):
                if label == "system.menumeta":
                    return type("_Model", (), {"_meta": type("_Meta", (), {"label_lower": label})})
                raise LookupError(f"No installed app with label {label!r}")

        monkeypatch.setattr(legacy_module, "django_apps", _Registry())
        models = legacy_module.legacy_models()
        assert [model._meta.label_lower for model in models] == ["system.menumeta"]

    def test_model_classes_skips_unregistered(self):
        from system.services.seeding import loader as loader_module

        plan = SeedPlan(
            platform=(
                _spec(PLATFORM, "system.menumeta", Path("menumeta.json")),
                _spec(PLATFORM, "not_registered.model", Path("ghost.json"), order=20),
            )
        )
        assert [model._meta.label_lower for model in loader_module.model_classes(plan)] == ["system.menumeta"]


class TestCommandWiring:
    def test_list_prints_map_without_loading(self, monkeypatch):
        called = {}

        def fake_handle(self, *labels, **options):
            called["load"] = True

        monkeypatch.setattr(LoadDataCommand, "handle", fake_handle)
        out = StringIO()
        call_command("load_init_json", list=True, stdout=out)

        assert "装载计划" in out.getvalue()
        assert "load" not in called

    def test_check_passes_on_shipped_seeds(self):
        out = StringIO()
        call_command("load_init_json", check=True, stdout=out)
        assert "种子校验通过" in out.getvalue()

    def test_check_does_not_load(self, monkeypatch):
        called = {}

        def fake_handle(self, *labels, **options):
            called["load"] = True

        monkeypatch.setattr(LoadDataCommand, "handle", fake_handle)
        call_command("load_init_json", check=True, stdout=StringIO())
        assert "load" not in called

    def test_unknown_app_is_command_error(self):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match="未知应用"):
            call_command("load_init_json", apps="ghost", stdout=StringIO())


class TestReadSpecs:
    """装载路径不跑 validate：文件损坏 / 坏行必须给可读报错（含路径与行号）。"""

    def test_corrupted_file_raises_readable_error(self, tmp_path):
        path = tmp_path / "menu.json"
        path.write_text("{broken", encoding="utf-8")
        with pytest.raises(SeedPlanError) as excinfo:
            read_specs([_spec("alpha", "system.menu", path)])
        assert str(path) in str(excinfo.value)

    def test_malformed_row_raises_with_row_index(self, tmp_path):
        path = _write(tmp_path / "menu.json", ["oops"])
        with pytest.raises(SeedPlanError) as excinfo:
            read_specs([_spec("alpha", "system.menu", path)])
        assert "#0" in str(excinfo.value)
