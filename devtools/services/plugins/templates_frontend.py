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
