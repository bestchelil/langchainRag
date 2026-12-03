import { watch } from "vue";
import { createRouter, createWebHistory } from "vue-router";

import { useAuthStore } from "@/modules/auth/store";
import { modules } from "@/modules/registry";

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    {
      path: "/login",
      name: "login",
      component: () => import("@/modules/auth/views/LoginView.vue"),
      meta: { public: true, title: "登录" },
    },
    {
      path: "/",
      component: () => import("@/views/LayoutView.vue"),
      redirect: { name: "documents" },
      children: [
        ...modules.flatMap((module) => module.routes),
        { path: "knowledge", name: "knowledge", component: () => import("@/modules/knowledge/KnowledgeView.vue"), meta: { title: "知识库查看", adminOnly: true } },
      ],
    },
    { path: "/:pathMatch(.*)*", redirect: "/" },
  ],
});

// 无 token 只允许进入登录页；已登录用户访问登录页则跳回工作台。
router.beforeEach((to) => {
  const auth = useAuthStore();
  if (!to.meta.public && !auth.isAuthenticated) return { name: "login", query: { redirect: to.fullPath } };
  if (to.name === "login" && auth.isAuthenticated) return { name: "documents" };
  if (to.meta.adminOnly && auth.role !== "admin") return { name: "documents" };
  return true;
});

router.afterEach((to) => {
  document.title = `${String(to.meta.title ?? "工作台")} · 技术文档知识库`;
});

export function watchSession() {
  const auth = useAuthStore();
  watch(() => auth.isAuthenticated, (valid) => {
    const current = router.currentRoute.value;
    if (!valid && !current.meta.public) {
      void router.replace({ name: "login", query: { redirect: current.fullPath } });
    }
  });
}

export default router;
