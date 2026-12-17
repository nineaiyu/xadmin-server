# Plugin Template Widget 前端扩展（plugin-template-widget）

由 `python manage.py xadmin package create plugin-template-widget --template widget` 生成的最小扩展贡献：

- `index.ts`：`defineExtension(...)` 声明贡献并 `registerExtension` 注册；
- `Widget.vue`：扩展组件（只从 `@/sdk/plugin` 稳定面导入）；
- `locales/{zh-CN,en}.yaml`：扩展词条（顶层键 `pluginTemplateWidget`，zh/en 保持对称）；
- `style.css`：扩展样式（只使用宿主语义令牌）。

接入宿主：在宿主构建中引入本目录入口（`import "./extensions/plugin-template-widget"`），或按扩展目录
自动装载；同目录的后端最小清单包（`xadmin.json`）供 `xadmin package validate` /
`xadmin package build` / `xadmin runtime install` 使用。
