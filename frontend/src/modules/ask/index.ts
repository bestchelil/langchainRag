import { defineComponent, h } from "vue";
import type { ModuleDefinition } from "@/modules/types";

export const AskIcon = defineComponent(() => () => h("svg", { width: 18, height: 18, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" }, [h("path", { d: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" })]));

const askModule: ModuleDefinition = {
  name: "ask",
  description: "知识库问答：混合检索 + LLM 生成带出处回答",
  routes: [{ path: "ask", name: "ask", component: () => import("@/modules/ask/views/AskView.vue"), meta: { title: "智能问答" } }],
  navItems: [{ key: "ask", label: "智能问答", icon: AskIcon, to: "ask", order: 30 }],
};
export default askModule;
