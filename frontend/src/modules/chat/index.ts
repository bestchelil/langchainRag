import { defineComponent, h } from "vue";
import type { ModuleDefinition } from "@/modules/types";

export const ChatIcon = defineComponent(() => () =>
  h(
    "svg",
    {
      width: 18,
      height: 18,
      viewBox: "0 0 24 24",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": 1.8,
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
      "aria-hidden": "true",
    },
    [h("path", { d: "M12 2a10 10 0 0 1 10 10c0 5.52-4.48 10-10 10H2l2.9-2.9A9.96 9.96 0 0 1 2 12 10 10 0 0 1 12 2z" })],
  ),
);

const chatModule: ModuleDefinition = {
  name: "chat",
  description: "ReAct 自主推理 Agent 流式对话（Thinking + 工具调用 + 引用溯源）",
  routes: [
    {
      path: "chat",
      name: "chat",
      component: () => import("@/modules/chat/views/ChatView.vue"),
      meta: { title: "Agent 对话" },
    },
  ],
  navItems: [{ key: "chat", label: "Agent 对话", icon: ChatIcon, to: "chat", order: 35 }],
};

export default chatModule;
