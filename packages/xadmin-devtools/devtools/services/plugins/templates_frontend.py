#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件脚手架：前端扩展页模板（``xadmin-client/src/extensions/<插件>/``）。

形态对齐活样本 ``xadmin-client/src/extensions/demo-plugin``：最小 RePlusPage 页面
（列 / 搜索项 / 表单字段全部来自后端元数据），API 走 ``BaseApi`` 家族。
全部导入统一走 ``@/sdk/plugin`` 稳定面（不依赖会随重构移动的内部实现路径）。
``defineOptions({ name })`` 是路由匹配键，必须与后端菜单种子的页面菜单 name
与权限点后缀一致。
"""

INDEX_TEMPLATE = """\
<script lang="ts" setup>
import { RePlusPage } from "@/sdk/plugin";

import { use${component} } from "./utils/hook";

// 组件名即路由匹配键（菜单种子的 name / 权限点后缀都按它对齐），改名即断路由
defineOptions({
  name: "$component"
});

const { api, auth, tableRef } = use${component}();
</script>

<template>
  <RePlusPage
    ref="tableRef"
    :api="api"
    :auth="auth"
    :selection="Boolean(auth.batchDestroy)"
    locale-name="$locale_name"
  />
</template>
"""

API_TEMPLATE = """\
import { BaseApi } from "@/sdk/plugin";

/**
 * 插件接口：构造方式与业务页面完全一致（BaseApi 家族 + 资源路径）。
 *
 * 路径 `/$note_prefix` 是后端插件 `config.py::URLPATTERNS` 注册的前缀；
 * 列表 / 详情 / 增删改由 RePlusPage 按约定路径自动调用。
 */
const ${locale_name}Api = new BaseApi("/$note_prefix");
export { ${locale_name}Api };
"""

HOOK_TEMPLATE = """\
import { defineListPage } from "@/sdk/plugin";

import { ${locale_name}Api } from "./api";

/**
 * 插件页装配：**最小形态**——不传 columns / formOptions / buttons，
 * 列表列与表单字段全部来自后端 search-columns / search-fields 元数据，实现
 * 「后端加模型 → 前端免写列定义」。
 *
 * 需要自定义渲染 / 按钮时，参照 `src/views/demo/book/utils/hook.tsx` 逐项加回。
 */
export function use${component}() {
  return defineListPage({ api: ${locale_name}Api, localeName: "$locale_name" });
}
"""

FRONTEND_ENTRY_TEMPLATE = """\
import { defineComponent, h } from "vue";
import { defineExtension, transformI18n } from "@xadmin-io/sdk";

/** 页面组件：仅用 h() 渲染（不依赖 @vitejs/plugin-vue，xadmin-ext 只需 vite 即可构建）。 */
const Page = defineComponent({
  name: "$component",
  setup() {
    return () =>
      h("section", { class: "$frontend_dir-page" }, [
        h(
          "h1",
          { class: "$frontend_dir-page__title" },
          transformI18n("$locale_name.title")
        ),
        h("p", { class: "$frontend_dir-page__hint" }, "$display_name")
      ]);
  }
});

/** runtime 扩展定义：id 与 xadmin.extension.json 一致，pages 键对齐后端菜单 component。 */
export default defineExtension({
  id: "$frontend_dir",
  name: "$display_name",
  version: "$plugin_version",
  pages: {
    "extensions/$frontend_dir/index": Page
  }
});
"""

FRONTEND_STYLE_TEMPLATE = """\
/* $display_name 页面样式：独立扩展不依赖宿主 tailwind，仅使用基础 CSS */
.$frontend_dir-page {
  padding: 24px;
}

.$frontend_dir-page__title {
  margin: 0 0 8px;
  font-size: 20px;
  font-weight: 600;
}

.$frontend_dir-page__hint {
  margin: 0;
  opacity: 0.8;
}
"""

FRONTEND_README_TEMPLATE = """\
# $display_name 独立前端扩展（$frontend_dir）

由 `python manage.py xadmin package create $frontend_dir --template fullstack-runtime` 生成的
独立前端扩展源码（位于插件包根目录 `frontend/`，不依赖宿主 `xadmin-client` 源码树）：

- `xadmin.extension.json`：runtime 扩展清单（schemaVersion 1，`id=$frontend_dir`，entry=`entry.ts`）；
- `entry.ts`：`defineExtension(...)` 默认导出，`pages` 贡献 `extensions/$frontend_dir/index`；
- `style.css`：页面样式（基础 CSS，不依赖宿主 tailwind）；
- `locales/{zh-CN,en}.json`：扩展词条（顶层键 `$locale_name`，zh/en 对称）。

## 构建与打包

步骤 1 可在插件包根目录用独立 `xadmin-ext` 执行；步骤 2-3 依赖宿主 DB / 控制面，
在宿主 `xadmin-server` 根目录用 `python manage.py xadmin ...` 执行（`<插件目录>` 替换为包根路径）：

```bash
# 1. 构建 runtime 扩展产物（输出 <out>/<id>/<version>/；xadmin-ext 来自 @xadmin-io/cli）
xadmin-ext frontend --out dist-ext

# 2. 打包一体离线包（后端插件 + 前端扩展产物；宿主根执行）
python manage.py xadmin package build <插件目录> \\
  --frontend-dir dist-ext/$frontend_dir/$plugin_version \\
  --output $frontend_dir-$plugin_version.xadminpkg --force --json

# 3. 安装并启用（同时落位后端 runtime 插件与前端扩展）
python manage.py xadmin runtime install $frontend_dir-$plugin_version.xadminpkg --enable --json
# 严格权限模式需显式授权菜单注册权限
python manage.py xadmin package grant $package extension.register
```

宿主仓内开发时可用等价脚本：`cd xadmin-client && pnpm build:runtime-extension <插件根>/frontend --out <插件根>/dist-ext`。

后端 `plugin.py` 默认 `sandbox.mode="subprocess"`（安全默认）：`on_enable` 经 `import xadmin_host`
调用 `register_menu` 等受控宿主 API；确需进程内 `ctx` 能力的受信插件才用
`--trusted-inprocess`（或等价环境变量 `XADMIN_PACKAGE_TRUSTED_INPROCESS=1`）生成 inprocess 版本。
生产严格模式下第三方 subprocess 需宿主实测生效的 OS 隔离（`bwrap` / `XADMIN_PLUGIN_WORKER_WRAPPER`）
或管理员逐包 `xadmin package inprocess-opt-in $package`；生产发布需签名归档（可信公钥）并在安装后
显式授权（`xadmin package grant`），严格模式才会放行。
"""
