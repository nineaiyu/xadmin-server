# Plugin Template Adapter

由 `python manage.py xadmin package create plugin-template-adapter --template adapter` 生成的后端适配器骨架：
v2 统一包清单（`xadmin.json`）+ 能力注册示例 `adapter.py`（`register_capability`）+
`apps.py::ready()` 装配登记；不含路由与模型产物。

## 一、上手三步

```bash
# 1. 清单校验
python manage.py xadmin package validate <插件目录> --json

# 2. 本地调试：按 v2 清单加载并观测（无 plugin.py 时为声明式插件）
python manage.py xadmin dev <插件目录> --once --json

# 3. 安装 / 启用
python manage.py xadmin package install <插件目录> --dry-run
python manage.py xadmin runtime enable plugin_template_adapter --dir <运行时根目录>
```

## 二、约定

- 清单 `permissions` 含 `capability.register` / `extension.register`，`sandbox` 为默认声明。
- `adapter.py` 的 `register_adapter()` 幂等登记能力 `<包名>.adapter`；需要更多扩展点时改用
  `ctx.provide_capability` / `ctx.register_extension`（权限作用域内）。
