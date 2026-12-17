<script lang="ts" setup>
import { transformI18n } from "@/sdk/plugin";

defineOptions({ name: "PluginTemplateWidgetWidget" });
</script>

<template>
  <span class="plugin-template-widget-widget">{{ transformI18n("pluginTemplateWidget.title") }}</span>
</template>
