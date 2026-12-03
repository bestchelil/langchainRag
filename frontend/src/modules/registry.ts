import askModule from "@/modules/ask";
import authModule from "@/modules/auth";
import chatModule from "@/modules/chat";
import chunksModule from "@/modules/chunks";
import documentsModule from "@/modules/documents";
import type { ModuleDefinition } from "@/modules/types";

// 集中注册业务模块：路由使用各模块的懒加载页面，导航按 order 排序。
export const modules: ModuleDefinition[] = [
  documentsModule,
  chunksModule,
  askModule,
  chatModule,
  authModule,
];

export const navItems = modules
  .flatMap((module) => module.navItems)
  .sort((a, b) => a.order - b.order);
