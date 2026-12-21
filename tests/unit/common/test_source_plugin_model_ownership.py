# -*- coding: utf-8 -*-
"""源码插件包模型/表归属守护：模型/迁移/种子不在核心，包内契约可解析。"""

from pathlib import Path

import pytest
from django.apps import apps

REPO_ROOT = Path(__file__).resolve().parents[3]

MOVED_MODELS = (
    ("ldap", "LdapUserBinding", "ldap_ldapuserbinding", "packages/xadmin-ldap/ldap"),
    ("ops_monitor", "Monitor", "ops_monitor_monitor", "packages/xadmin-ops/ops_monitor"),
    ("ops_monitor", "MonitorAlert", "ops_monitor_monitoralert", "packages/xadmin-ops/ops_monitor"),
    ("datamask", "DataMaskRule", "datamask_datamaskrule", "packages/xadmin-datamask/datamask"),
)


def test_moved_models_live_in_source_plugin_packages():
    for app_label, model_name, table, package_dir in MOVED_MODELS:
        model = apps.get_model(app_label, model_name)
        assert model._meta.app_label == app_label
        assert model._meta.db_table == table
        assert (REPO_ROOT / package_dir / "migrations/0001_initial.py").is_file()


def test_core_apps_no_longer_register_moved_models():
    for core_app, model_name in (
        ("identity", "LdapUserBinding"),
        ("system", "Monitor"),
        ("system", "MonitorAlert"),
        ("audit", "DataMaskRule"),
    ):
        with pytest.raises(LookupError):
            apps.get_model(core_app, model_name)


def test_moved_model_labels_in_seeds_are_package_owned():
    import json

    for relative, expected in (
        ("packages/xadmin-ldap/ldap/seeds/modellabelfield.json", "ldap.ldapuserbinding"),
        ("packages/xadmin-datamask/datamask/seeds/modellabelfield.json", "datamask.datamaskrule"),
        ("packages/xadmin-datamask/datamask/seeds/datamaskrule.json", "datamask.datamaskrule"),
    ):
        data = json.loads((REPO_ROOT / relative).read_text(encoding="utf-8"))
        if relative.endswith("modellabelfield.json"):
            names = [row["fields"].get("name") for row in data if row.get("model") == "system.modellabelfield"]
            assert expected in names
        else:
            assert {row["model"] for row in data} == {expected}
