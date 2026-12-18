// Acme Demo runtime 扩展示例入口：经宿主 import map 复用共享运行时（vue / element-plus / @xadmin-io/sdk）
import { defineComponent, h, ref } from "vue";
import { ElButton, ElInput } from "element-plus";
import { defineExtension, transformI18n } from "@xadmin-io/sdk";

const AcmeDemoWidget = defineComponent({
  name: "AcmeDemoWidget",
  setup() {
    const open = ref(false);
    const count = ref(0);
    const note = ref("");
    const toggle = () => {
      open.value = !open.value;
    };
    const increment = () => {
      count.value += 1;
    };
    const decrement = () => {
      count.value -= 1;
    };
    const updateNote = value => {
      note.value = typeof value === "string" ? value : String(value ?? "");
    };
    return () => {
      const panel = open.value
        ? h(
            "div",
            {
              class: "acme-demo-panel",
              "data-testid": "acme-demo-panel",
              role: "dialog",
              "aria-label": transformI18n("acmeDemo.title")
            },
            [
              h("div", { class: "acme-demo-panel__header" }, [
                h(
                  "strong",
                  { class: "acme-demo-panel__title" },
                  transformI18n("acmeDemo.title")
                ),
                h(
                  ElButton,
                  {
                    class: "acme-demo-close",
                    size: "small",
                    text: true,
                    "aria-label": transformI18n("acmeDemo.close"),
                    onClick: toggle
                  },
                  { default: () => "×" }
                )
              ]),
              h(
                "p",
                { class: "acme-demo-panel__subtitle" },
                transformI18n("acmeDemo.subtitle")
              ),
              h("div", { class: "acme-demo-counter" }, [
                h(
                  ElButton,
                  {
                    size: "small",
                    "data-testid": "acme-demo-decrement",
                    "aria-label": transformI18n("acmeDemo.decrement"),
                    onClick: decrement
                  },
                  { default: () => "-" }
                ),
                h(
                  "span",
                  {
                    class: "acme-demo-count",
                    "data-testid": "acme-demo-count",
                    "aria-label": transformI18n("acmeDemo.counterLabel")
                  },
                  String(count.value)
                ),
                h(
                  ElButton,
                  {
                    size: "small",
                    type: "primary",
                    "data-testid": "acme-demo-increment",
                    "aria-label": transformI18n("acmeDemo.increment"),
                    onClick: increment
                  },
                  { default: () => "+" }
                )
              ]),
              h(ElInput, {
                class: "acme-demo-note",
                size: "small",
                modelValue: note.value,
                placeholder: transformI18n("acmeDemo.notePlaceholder"),
                "onUpdate:modelValue": updateNote
              }),
              h(
                "div",
                { class: "acme-demo-echo", "data-testid": "acme-demo-echo" },
                note.value
                  ? `${transformI18n("acmeDemo.echoPrefix")}${note.value}`
                  : transformI18n("acmeDemo.echoPlaceholder")
              )
            ]
          )
        : null;
      return h("div", { class: "acme-demo-root", "data-testid": "acme-demo-root" }, [
        h(
          ElButton,
          {
            class: "acme-demo-trigger",
            size: "small",
            "data-testid": "acme-demo-trigger",
            onClick: toggle
          },
          { default: () => transformI18n("acmeDemo.open") }
        ),
        panel
      ]);
    };
  }
});

export default defineExtension({
  id: "acme-demo",
  name: "Acme Demo",
  version: "1.0.0",
  contributions: {
    shellSlots: [
      { slot: "navbar-actions", component: AcmeDemoWidget, order: 10 }
    ]
  }
});
