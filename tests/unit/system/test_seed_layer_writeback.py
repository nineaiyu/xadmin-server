# -*- coding: utf-8 -*-
"""种子分层回写：规范文件名、同模型兄弟文件收敛、按归属落到应用层。

守护两条易漂移的口径：

1. 生成器早期按模型拆分的 ``menu_<model>.json`` 与分层工具的 ``menu.json`` 并存时，
   必须收敛到一个文件（否则同层同主键两份，``load_init_json --check`` 直接报错）；
2. ``sync_menu_permissions --update-seed`` 必须写到**所属应用**的种子目录，
   而不是一律塞回平台层（否则又要人工跑一次 ``seed_split``）。
"""

import json
from pathlib import Path

import pytest

from system.services.seeding import PLATFORM, SeedManifest, SeedPlanError
from system.services.seeding.split import write_buckets, write_layer_model

MANIFEST = {"version": 1, "app": "crm", "depends": ["system"], "url_prefixes": ["api/crm/"], "files": []}


def _write(path: Path, rows: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def _rows(path: Path) -> list:
    return json.loads(path.read_text(encoding="utf-8"))


def _row(pk: str, name: str) -> dict:
    return {"model": "system.menu", "pk": pk, "fields": {"name": name, "menu_type": 2}}


class TestWriteLayerModel:
    def test_merge_absorbs_legacy_sibling_and_registers_canonical(self, tmp_path):
        seed_dir = tmp_path / "crm" / "seeds"
        manifest = dict(MANIFEST)
        manifest["files"] = [{"name": "menu_book.json", "model": "system.menu", "kind": "contract", "order": 20}]
        _write(seed_dir / "manifest.json", manifest)
        _write(seed_dir / "menu_book.json", [_row("pk-old", "list:Old")])

        write_layer_model(tmp_path, "crm", "system.menu", [_row("pk-new", "list:New")], merge=True)

        canonical = seed_dir / "menu.json"
        assert canonical.is_file()
        assert {row["pk"] for row in _rows(canonical)} == {"pk-old", "pk-new"}
        assert _rows(seed_dir / "menu_book.json") == []
        entries = json.loads((seed_dir / "manifest.json").read_text(encoding="utf-8"))["files"]
        assert [item["name"] for item in entries] == ["menu.json"]

    def test_merge_updates_same_pk_in_place(self, tmp_path):
        seed_dir = tmp_path / "crm" / "seeds"
        _write(seed_dir / "menu.json", [_row("pk-1", "list:Old"), _row("pk-2", "list:Keep")])

        write_layer_model(tmp_path, "crm", "system.menu", [_row("pk-1", "list:New")], merge=True)

        rows = _rows(seed_dir / "menu.json")
        assert [row["fields"]["name"] for row in rows] == ["list:New", "list:Keep"]

    def test_corrupted_manifest_fails_before_writing_rows(self, tmp_path):
        """清单损坏必须 fail-closed，且不得留下「行已写盘、清单未登记」的半迁移状态。"""
        seed_dir = tmp_path / "crm" / "seeds"
        seed_dir.mkdir(parents=True)
        (seed_dir / "manifest.json").write_text("{broken", encoding="utf-8")

        with pytest.raises(SeedPlanError):
            write_layer_model(tmp_path, "crm", "system.menu", [_row("pk-new", "list:New")])

        assert not (seed_dir / "menu.json").exists()

    def test_authoritative_write_drops_stale_sibling_rows(self, tmp_path):
        """导出/重排（``merge=False``）以库或文件全量为准：兄弟文件清空且不再登记。"""

        seed_dir = tmp_path / "crm" / "seeds"
        manifest = dict(MANIFEST)
        manifest["files"] = [{"name": "menu_legacy.json", "model": "system.menu", "kind": "contract", "order": 20}]
        seed_dir.mkdir(parents=True)
        (seed_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        _write(seed_dir / "menu_legacy.json", [_row("pk-old", "list:Old")])

        write_layer_model(tmp_path, "crm", "system.menu", [_row("pk-new", "list:New")])

        assert [row["pk"] for row in _rows(seed_dir / "menu.json")] == ["pk-new"]
        assert _rows(seed_dir / "menu_legacy.json") == []
        entries = json.loads((seed_dir / "manifest.json").read_text(encoding="utf-8"))["files"]
        assert [item["name"] for item in entries] == ["menu.json"]

    def test_new_manifest_inherits_ownership_declarations(self, tmp_path):
        """新建清单必须完整复制模板的归属声明（丢失会让导出层被判「未归属」）。"""

        manifests = {
            "crm": SeedManifest(
                app="crm",
                depends=("system",),
                url_prefixes=("api/crm/",),
                menu_roots=("CrmRoot",),
                config_keys=("CRM_SYNC_ENABLED",),
                dict_codes=("crm_stage",),
            )
        }

        write_layer_model(tmp_path, "crm", "system.menu", [_row("pk-1", "list:Crm")], manifests=manifests)

        manifest = json.loads((tmp_path / "crm" / "seeds" / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["menu_roots"] == ["CrmRoot"]
        assert manifest["config_keys"] == ["CRM_SYNC_ENABLED"]
        assert manifest["dict_codes"] == ["crm_stage"]
        assert manifest["url_prefixes"] == ["api/crm/"]


class TestEmptiedLayer:
    """某层某模型的行全部迁走后，原层必须落空列表文件（否则旧行残留原层）。"""

    def test_emptied_layer_is_written_as_empty_list(self, tmp_path):
        seed_dir = tmp_path / "crm" / "seeds"
        _write(seed_dir / "menu.json", [_row("pk-old", "list:Old")])

        write_buckets(
            {"identity": {"system.menu": [_row("pk-old", "list:Old")]}},
            root=tmp_path,
            layers=["crm", "identity"],
        )

        assert _rows(seed_dir / "menu.json") == []
        assert [row["pk"] for row in _rows(tmp_path / "identity" / "seeds" / "menu.json")] == ["pk-old"]

    def test_layer_that_never_held_the_model_gets_no_empty_file(self, tmp_path):
        """从未承载过该模型的层不产生空文件（否则每层都被灌满 ``[]``）。"""

        write_buckets(
            {"crm": {"system.menu": [_row("pk-1", "list:Crm")]}},
            root=tmp_path,
            manifests={},
            layers=["crm", "identity"],
        )

        assert (tmp_path / "crm" / "seeds" / "menu.json").is_file()
        assert not (tmp_path / "identity" / "seeds" / "menu.json").exists()
        assert not (tmp_path / "identity" / "seeds" / "systemconfig.json").exists()


class TestSeedSplitCommandWrite:
    """``seed_split`` 的落盘：迁空层写 ``[]``，平台层保留文件但不产生无主空文件。"""

    @staticmethod
    def _seed_split_command():
        from system.management.commands.seed_split import Command

        return Command()

    def test_emptied_app_layer_is_cleared(self, settings, tmp_path):
        settings.PROJECT_DIR = str(tmp_path)
        seed_dir = tmp_path / "crm" / "seeds"
        _write(seed_dir / "menu.json", [_row("pk-old", "list:Old")])
        manifests = {"crm": SeedManifest(app="crm", depends=("system",), url_prefixes=("api/crm/",))}

        self._seed_split_command()._write(
            {"identity": {"system.menu": [_row("pk-old", "list:Old")]}}, manifests, {"crm", "identity"}
        )

        assert _rows(seed_dir / "menu.json") == []
        assert [row["pk"] for row in _rows(tmp_path / "identity" / "seeds" / "menu.json")] == ["pk-old"]

    def test_platform_layer_keeps_its_files_only(self, settings, tmp_path):
        """平台层的既有文件被重写（迁空则清空），从未有过的模型不产生空文件。"""

        settings.PROJECT_DIR = str(tmp_path)
        _write(tmp_path / "loadjson" / "menu.json", [_row("pk-shared", "list:Shared")])
        manifests = {"system": SeedManifest(app="system", depends=(PLATFORM,), url_prefixes=("api/system/",))}

        self._seed_split_command()._write(
            {"system": {"system.menu": [_row("pk-app", "list:App")]}}, manifests, {"system"}
        )

        assert _rows(tmp_path / "loadjson" / "menu.json") == []
        assert not (tmp_path / "loadjson" / "systemconfig.json").exists()
        assert not (tmp_path / "loadjson" / "fieldpermission.json").exists()
        assert [row["pk"] for row in _rows(tmp_path / "system" / "seeds" / "menu.json")] == ["pk-app"]


@pytest.mark.django_db
class TestUpdateSeedWriteback:
    def test_write_seed_layers_targets_app_layer(self, settings, tmp_path):
        """按归属表写：应用行落 ``<app>/seeds/``，平台行落 ``loadjson/``。"""

        settings.PROJECT_DIR = str(tmp_path)
        manifests = {
            "crm": SeedManifest(app="crm", depends=("system",), url_prefixes=("api/crm/",)),
        }
        command = _command()
        entries = [
            {"model": "system.menu", "pk": "pk-app", "fields": {"name": "list:CrmCustomer", "menu_type": 2}},
            {"model": "system.menu", "pk": "pk-platform", "fields": {"name": "list:Menu", "menu_type": 2}},
        ]
        # 直接验证命令内部回写助手的落点（不经 --update-seed 的全量扫描）
        command._write_seed_layers({"pk-app": "crm", "pk-platform": "__platform__"}, "system.menu", entries, manifests)

        app_file = tmp_path / "crm" / "seeds" / "menu.json"
        platform_file = tmp_path / "loadjson" / "menu.json"
        assert [row["pk"] for row in _rows(app_file)] == ["pk-app"]
        assert [row["pk"] for row in _rows(platform_file)] == ["pk-platform"]
        app_manifest = json.loads((tmp_path / "crm" / "seeds" / "manifest.json").read_text(encoding="utf-8"))
        assert app_manifest["app"] == "crm"
        assert [item["name"] for item in app_manifest["files"]] == ["menu.json"]


@pytest.mark.django_db
class TestFieldSeedDrift:
    """字段种子按归属收敛：归属漂移（A → B）后旧层副本必须删除。

    回写使用 ``merge=True``（保留同层其它行），只增不删会让同一主键同时留在旧层与
    归属层——装载顺序决定谁生效，旧层在后时新内容永远不落地。
    """

    def test_drifted_copy_is_removed_from_old_layer(self, settings, tmp_path):
        from system.models import ModelLabelField
        from system.services.permission_sync.seed import write_field_seed_layers

        settings.PROJECT_DIR = str(tmp_path)
        field_type = ModelLabelField.FieldChoices.ROLE
        root = ModelLabelField.objects.create(name="identity.driftmodel", label="漂移模型", field_type=field_type)
        child = ModelLabelField.objects.create(name="title", label="标题", parent=root, field_type=field_type)
        # 旧层（dataset）残留同主键副本：归属已漂到 identity
        stale = [
            {
                "model": "system.modellabelfield",
                "pk": str(root.pk),
                "fields": {"name": "identity.driftmodel", "parent": None},
            },
            {
                "model": "system.modellabelfield",
                "pk": str(child.pk),
                "fields": {"name": "title", "parent": str(root.pk)},
            },
        ]
        _write(tmp_path / "dataset" / "seeds" / "modellabelfield.json", stale)

        write_field_seed_layers(apps=["identity"])

        assert _rows(tmp_path / "dataset" / "seeds" / "modellabelfield.json") == []
        identity_rows = _rows(tmp_path / "identity" / "seeds" / "modellabelfield.json")
        assert {row["pk"] for row in identity_rows} == {str(root.pk), str(child.pk)}

    def test_only_drifted_rows_are_removed(self, settings, tmp_path):
        """收敛只删漂移主键：同层仍归属本层的字段节点保持原样。"""

        from system.models import ModelLabelField
        from system.services.permission_sync.seed import write_field_seed_layers

        settings.PROJECT_DIR = str(tmp_path)
        field_type = ModelLabelField.FieldChoices.ROLE
        own = ModelLabelField.objects.create(name="dataset.ownmodel", label="本层模型", field_type=field_type)
        moved = ModelLabelField.objects.create(name="identity.movedmodel", label="漂移模型", field_type=field_type)
        _write(
            tmp_path / "dataset" / "seeds" / "modellabelfield.json",
            [
                {
                    "model": "system.modellabelfield",
                    "pk": str(own.pk),
                    "fields": {"name": "dataset.ownmodel", "parent": None},
                },
                {
                    "model": "system.modellabelfield",
                    "pk": str(moved.pk),
                    "fields": {"name": "identity.movedmodel", "parent": None},
                },
            ],
        )

        write_field_seed_layers(apps=["dataset", "identity"])

        assert [row["pk"] for row in _rows(tmp_path / "dataset" / "seeds" / "modellabelfield.json")] == [str(own.pk)]
        identity_rows = _rows(tmp_path / "identity" / "seeds" / "modellabelfield.json")
        assert str(moved.pk) in {row["pk"] for row in identity_rows}

    def test_scoped_writeback_does_not_drop_rows_of_unwritten_layers(self, settings, tmp_path):
        """``--app`` 限定时只回写指定层：归属层不在范围内就不能删旧层副本。

        删除是为了「同一主键只留在归属层」，但归属层本次不写盘时删掉旧副本等于把这批行
        从仓库种子里直接抹掉（既不在旧层、也不在新层）。
        """

        from system.models import ModelLabelField
        from system.services.permission_sync.seed import write_field_seed_layers

        settings.PROJECT_DIR = str(tmp_path)
        field_type = ModelLabelField.FieldChoices.ROLE
        root = ModelLabelField.objects.create(name="identity.scopedmodel", label="限定回写模型", field_type=field_type)
        stale = [
            {
                "model": "system.modellabelfield",
                "pk": str(root.pk),
                "fields": {"name": "identity.scopedmodel", "parent": None},
            }
        ]
        _write(tmp_path / "dataset" / "seeds" / "modellabelfield.json", stale)

        write_field_seed_layers(apps=["dataset"])

        # 归属层 identity 未在回写范围内：旧层副本必须原样保留，不能被「收敛」掉
        assert _rows(tmp_path / "dataset" / "seeds" / "modellabelfield.json") == stale
        assert not (tmp_path / "identity" / "seeds" / "modellabelfield.json").exists()


def _command():
    from system.management.commands.sync_menu_permissions import Command

    return Command()
