import { defineComponent, h } from "vue";
import type { ModuleDefinition } from "@/modules/types";

export const ChunkIcon = defineComponent(() => () => h("svg", { width: 18, height: 18, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" }, [h("path", { d: "m12 2 9 5-9 5-9-5z" }), h("path", { d: "m3 12 9 5 9-5M3 17l9 5 9-5" })]));

const chunksModule: ModuleDefinition = {
  name: "chunks",
  description: "Milvus 向量分块只读看板",
  routes: [{ path: "chunks", name: "chunks", component: () => import("@/modules/chunks/views/ChunksView.vue"), meta: { title: "分块看板" } }],
  navItems: [{ key: "chunks", label: "分块看板", icon: ChunkIcon, to: "chunks", order: 20 }],
};
export default chunksModule;
