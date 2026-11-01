import type { ModuleDefinition } from "@/modules/types";

// 登录页位于布局之外，这里仅保留模块定义，避免在侧边栏产生空导航。
const authModule: ModuleDefinition = {
  name: "auth",
  description: "登录与 JWT 权限状态",
  routes: [],
  navItems: [],
};

export default authModule;
