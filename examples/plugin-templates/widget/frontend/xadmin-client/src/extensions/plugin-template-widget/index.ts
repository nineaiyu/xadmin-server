import { defineExtension, registerExtension } from "@/sdk/plugin";

import Widget from "./Widget.vue";
import "./style.css";

/** 最小扩展贡献：把 Widget 挂到宿主顶栏动作槽位（id 即扩展目录名）。 */
const widgetExtension = defineExtension({
  id: "plugin-template-widget",
  name: "Plugin Template Widget",
  version: "0.1.0",
  contributions: {
    shellSlots: [{ slot: "navbar-actions", component: Widget, order: 100 }]
  }
});

registerExtension(widgetExtension);

export default widgetExtension;
