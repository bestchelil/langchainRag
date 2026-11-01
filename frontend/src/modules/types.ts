import type { Component } from "vue";
import type { RouteRecordRaw } from "vue-router";

export interface NavItem {
  key: string;
  label: string;
  icon: Component;
  to: string;
  order: number;
}

/** 业务模块向路由与导航注册自身，新增模块无需改应用外壳。 */
export interface ModuleDefinition {
  name: string;
  description: string;
  routes: RouteRecordRaw[];
  navItems: NavItem[];
}
