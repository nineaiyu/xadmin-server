# 5.0 / 4.x 升级历史说明

> **历史页**：本文描述 5.0 发布时期的迁移链与升级步骤。**6.0.0 是大版本且不兼容旧表名 / 旧数据**
> （[ADR-113](../adr/ADR-113-source-plugin-model-ownership.md)）：4.x / 5.x / 5.0.x 存量库升级到
> 6.0.0 统一按 [upgrade-stock.md](upgrade-stock.md)「备份 → 清库重建 → 按需回灌」处理。
>
> 5.0 时期的迁移账本认领、原地对齐与跨版本导出 / 导入工具（`upgrade_check` / `legacy_align` /
> `upgrade_ledger` / `legacy_export` / `legacy_import` 等）已从 6.0 代码中移除，
> 不再作为升级步骤或兼容入口。

## 当前升级入口

- 存量库升级口径与清库重建步骤：[upgrade-stock.md](upgrade-stock.md)
- 当前标准升级流程：[deployment-upgrade.md](deployment-upgrade.md)
- 本机清库与初始化：`python manage.py migrate` → `python ops/init_data.py` → `python manage.py post_upgrade`
