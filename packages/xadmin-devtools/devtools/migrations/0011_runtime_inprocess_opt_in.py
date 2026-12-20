# -*- coding: utf-8 -*-
"""第三方插件 inprocess 管理员授权物化表 + 从生命周期事件回填当前状态."""

from __future__ import annotations

from django.db import migrations, models

_OPT_IN_ACTIONS = ("inprocess_opt_in", "inprocess_opt_in_revoked")


def backfill_runtime_inprocess_opt_in(apps, schema_editor):
    lifecycle = apps.get_model("devtools", "PackageLifecycleEvent")
    opt_in = apps.get_model("devtools", "RuntimeInprocessOptIn")
    latest: dict[str, tuple[str, str, str]] = {}
    rows = (
        lifecycle.objects.filter(action__in=_OPT_IN_ACTIONS)
        .order_by("created_at", "id")
        .values_list("package_id", "action", "actor", "payload")
    )
    for package_id, action, actor, payload in rows:
        reason = str((payload or {}).get("reason") or "")
        latest[str(package_id)] = (str(action), str(actor or "")[:128], reason)
    for package_id, (action, actor, reason) in latest.items():
        opt_in.objects.update_or_create(
            package_id=package_id,
            defaults={
                "enabled": action == "inprocess_opt_in",
                "actor": actor,
                "reason": reason,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("devtools", "0010_package_installation_signer_key_id"),
    ]

    operations = [
        migrations.CreateModel(
            name="RuntimeInprocessOptIn",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("package_id", models.CharField(max_length=128, unique=True, verbose_name="Package ID")),
                ("enabled", models.BooleanField(default=False, verbose_name="Enabled")),
                ("actor", models.CharField(blank=True, default="", max_length=128, verbose_name="Actor")),
                ("reason", models.TextField(blank=True, default="", verbose_name="Reason")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="Updated at")),
            ],
            options={
                "verbose_name": "Runtime inprocess opt-in",
                "verbose_name_plural": "Runtime inprocess opt-ins",
                "db_table": "devtools_runtime_inprocess_opt_in",
                "ordering": ["package_id"],
            },
        ),
        migrations.RunPython(backfill_runtime_inprocess_opt_in, migrations.RunPython.noop),
    ]
