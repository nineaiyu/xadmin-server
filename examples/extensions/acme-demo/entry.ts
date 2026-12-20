/**
 * Acme Demo runtime 扩展（源码样例）。
 *
 * 对应仓内已签名产物 `xadmin-server/extensions/acme-demo/1.0.0/`：那份产物只演示了
 * `shellSlots` 与词条，本源码在其基础上补齐 runtime 扩展的四类能力：
 *
 * 1. `shellSlots`：向宿主顶栏动作区贡献一个组件；
 * 2. `pages`：贡献一个页面，菜单种子的 `component` 写 `extensions/acme-demo/index` 即可命中；
 * 3. `extensionPoints`：向扩展点贡献处理器；
 * 4. 扩展点定义：带 owner 注册自己对外提供的扩展点（卸载 / 重载时由加载器清理）。
 *
 * 只从宿主共享运行时导入（`vue` / `element-plus` / `@xadmin-io/sdk`），由宿主 import map
 * 提供；普通 npm 依赖会在构建时被打进 `entry.js`。构建与签名见同目录 README。
 */
import { defineComponent, h, ref } from "vue";
import { ElButton, ElInput } from "element-plus";
import {
  defineExtension,
  invokeExtensionPoint,
  registerExtensionPoint,
  transformI18n
} from "@xadmin-io/sdk";
import type { ExtensionPointContribution } from "@xadmin-io/sdk";

const EXTENSION_ID = "acme-demo";
/** 本扩展对外提供的扩展点：其它扩展可向它贡献「问候语生成器」 */
const GREETING_POINT = "acme-demo.greeting";

/**
 * 注册扩展点定义并声明归属。入口模块在求值期执行到这里；带 owner 后，本扩展被卸载 /
 * 重载时加载器会清理它，入口重新求值再次注册不会抛「扩展点已注册」。
 */
registerExtensionPoint(
  { id: GREETING_POINT, version: "1.0.0", description: "Acme Demo 问候语" },
  { owner: EXTENSION_ID }
);

/** 顶栏弹层：与已签名产物中的组件一致（计数器 + 备注） */
const AcmeDemoWidget = defineComponent({
  name: "AcmeDemoWidget",
  setup() {
    const open = ref(false);
    const count = ref(0);
    const note = ref("");
    const toggle = () => {
      open.value = !open.value;
    };
    const updateNote = (value: unknown) => {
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
                    onClick: () => {
                      count.value -= 1;
                    }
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
                    onClick: () => {
                      count.value += 1;
                    }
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

/** pages 贡献的示例页面：调用扩展点并把各贡献的返回值列出来 */
const AcmeDemoPage = defineComponent({
  name: "AcmeDemoPage",
  setup() {
    const count = ref(0);
    const loading = ref(false);
    const greetings = ref<string[]>([]);
    const greet = async () => {
      loading.value = true;
      try {
        // 依次执行该扩展点下各贡献的 handler（按 priority 降序），单个失败只记入 errors
        const summary = await invokeExtensionPoint<string>(
          GREETING_POINT,
          count.value
        );
        greetings.value = summary.results.map(item => String(item.value));
      } finally {
        loading.value = false;
      }
    };
    return () =>
      h("div", { class: "acme-demo-page", "data-testid": "acme-demo-page" }, [
        h("h2", { class: "acme-demo-page__title" }, transformI18n("acmeDemo.pageTitle")),
        h(
          "p",
          { class: "acme-demo-page__subtitle" },
          transformI18n("acmeDemo.pageSubtitle")
        ),
        h("div", { class: "acme-demo-page__actions" }, [
          h(
            ElButton,
            { size: "small", onClick: () => {
              count.value -= 1;
            } },
            { default: () => "-" }
          ),
          h("span", { "data-testid": "acme-demo-page-count" }, String(count.value)),
          h(
            ElButton,
            { size: "small", onClick: () => {
              count.value += 1;
            } },
            { default: () => "+" }
          ),
          h(
            ElButton,
            {
              size: "small",
              type: "primary",
              loading: loading.value,
              "data-testid": "acme-demo-page-greet",
              onClick: greet
            },
            { default: () => transformI18n("acmeDemo.greet") }
          )
        ]),
        h("p", { class: "acme-demo-page__hint" }, transformI18n("acmeDemo.pointHint")),
        greetings.value.length > 0
          ? h(
              "ul",
              { class: "acme-demo-page__list", "data-testid": "acme-demo-page-list" },
              greetings.value.map(text => h("li", { key: text }, text))
            )
          : h("p", { class: "acme-demo-page__hint" }, transformI18n("acmeDemo.greetingEmpty"))
      ]);
  }
});

/** 本扩展对自己扩展点的默认贡献：其它扩展可用更高 priority 覆盖排序 */
const greetingContribution: ExtensionPointContribution = {
  id: "acme-demo.default",
  version: "1.0.0",
  priority: 10,
  handler: (...args: unknown[]) =>
    `${transformI18n("acmeDemo.greetingPrefix")}${String(args[0] ?? 0)}`
};

export default defineExtension({
  id: EXTENSION_ID,
  name: "Acme Demo",
  version: "1.0.0",
  contributions: {
    shellSlots: [
      { slot: "navbar-actions", component: AcmeDemoWidget, order: 10 }
    ],
    extensionPoints: {
      [GREETING_POINT]: [greetingContribution]
    }
  },
  pages: { "extensions/acme-demo/index": AcmeDemoPage }
});
