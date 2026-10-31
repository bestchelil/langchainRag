import { defineComponent, h } from "vue";

import type { ModuleDefinition } from "@/modules/types";

/** 文档图标（内联 SVG，导航与页面共用同一视觉语言） */
export const DocumentIcon = defineComponent({
  name: "DocumentIcon",
  setup() {
    return () =>
      h(
        "svg",
        {
          width: "18",
          height: "18",
          viewBox: "0 0 24 24",
          fill: "none",
          stroke: "currentColor",
          "stroke-width": "1.8",
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
          "aria-hidden": "true",
        },
        [
          h("path", { d: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" }),
          h("path", { d: "M14 2v6h6" }),
        ],
      );
  },
});

export const documentsModule: ModuleDefinition = {
  name: "documents",
  description: "文档管理：上传、列表、软删除",
  routes: [
    {
      path: "",
      name: "documents",
      component: () => import("@/modules/documents/views/DocumentsView.vue"),
      meta: { title: "文档管理" },
    },
  ],
  navItems: [
    {
      key: "documents",
      label: "文档管理",
      icon: DocumentIcon,
      to: "documents",
      order: 10,
    },
  ],
};

export default documentsModule;
