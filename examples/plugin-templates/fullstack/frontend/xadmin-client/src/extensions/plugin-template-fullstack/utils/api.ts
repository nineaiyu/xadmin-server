import { BaseApi } from "@/sdk/plugin";

/**
 * 插件接口：构造方式与业务页面完全一致（BaseApi 家族 + 资源路径）。
 *
 * 路径 `/api/plugin_template_fullstack/note` 是后端插件 `config.py::URLPATTERNS` 注册的前缀；
 * 列表 / 详情 / 增删改由 RePlusPage 按约定路径自动调用。
 */
const pluginTemplateFullstackApi = new BaseApi("/api/plugin_template_fullstack/note");
export { pluginTemplateFullstackApi };
