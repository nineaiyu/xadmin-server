<script lang="ts" setup>
import { RePlusPage } from "@/sdk/plugin";

import { usePluginTemplateFullstack } from "./utils/hook";

// 组件名即路由匹配键（菜单种子的 name / 权限点后缀都按它对齐），改名即断路由
defineOptions({
  name: "PluginTemplateFullstack"
});

const { api, auth, tableRef } = usePluginTemplateFullstack();
</script>

<template>
  <RePlusPage
    ref="tableRef"
    :api="api"
    :auth="auth"
    :selection="Boolean(auth.batchDestroy)"
    locale-name="pluginTemplateFullstack"
  />
</template>
