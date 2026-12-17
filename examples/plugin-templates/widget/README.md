# Plugin Template Widget

由 `python manage.py xadmin package create plugin-template-widget --template widget` 生成的前端扩展骨架
（`xadmin-client/src/extensions/plugin-template-widget/`：`defineExtension` 贡献 + 组件 + 词条 + 样式 + README）
以及最小后端清单包（`xadmin.json`，无 Django app）。

## 一、上手三步

```bash
# 1. 校验清单（最小后端清单包可直接 validate / build / install）
python manage.py xadmin package validate <插件目录> --json

# 2. 本地调试清单加载结果
python manage.py xadmin dev <插件目录> --once --json

# 3. 接入宿主前端（pnpm dev 或 pnpm build）
cd xadmin-client && pnpm dev
```

前端扩展目录已按约定放在 `xadmin-client/src/extensions/plugin-template-widget/`：`defineExtension` 的
`id` 与目录一致，`locales/{zh-CN,en}.yaml` 顶层键为 `pluginTemplateWidget`（zh/en 对称）。
