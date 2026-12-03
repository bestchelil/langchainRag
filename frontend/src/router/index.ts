import { defineComponent, watch } from "vue";
import { createRouter, createWebHistory } from "vue-router";

import { useAuthStore } from "@/stores/auth";
import { DEFAULT_LEGACY_KB_ID } from "@/stores/knowledge";

const SettingsRouteOutlet = defineComponent({ name: "SettingsRouteOutlet", render: () => null });

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    {
      path: "/",
      redirect: "/platform/knowledge-bases",
    },
    {
      path: "/login",
      name: "login",
      component: () => import("@/views/auth/Login.vue"),
      meta: { requiresAuth: false, title: "登录" },
    },
    {
      path: "/platform",
      name: "Platform",
      redirect: "/platform/knowledge-bases",
      component: () => import("@/views/platform/index.vue"),
      meta: { requiresAuth: true },
      children: [
        {
          path: "settings",
          name: "settings",
          component: SettingsRouteOutlet,
          meta: { requiresAuth: true, title: "系统设置" },
        },
        {
          path: "knowledge-bases",
          name: "knowledgeBaseList",
          component: () => import("@/views/knowledge/KnowledgeBaseList.vue"),
          meta: { requiresAuth: true, title: "知识库" },
        },
        {
          path: "knowledge-bases/:kbId",
          name: "knowledgeBaseDetail",
          component: () => import("@/views/knowledge/KnowledgeBase.vue"),
          meta: { requiresAuth: true, title: "知识库详情" },
        },
        {
          path: "creatChat",
          name: "globalCreatChat",
          component: () => import("@/views/creatChat/creatChat.vue"),
          meta: { requiresAuth: true, title: "新对话" },
        },
        {
          path: "knowledge-bases/:kbId/creatChat",
          name: "kbCreatChat",
          component: () => import("@/views/creatChat/creatChat.vue"),
          meta: { requiresAuth: true, title: "新对话" },
        },
        {
          path: "chat/:chatid",
          name: "chat",
          component: () => import("@/views/chat/index.vue"),
          meta: { requiresAuth: true, title: "智能对话" },
        },
      ],
    },
    // 旧路由平滑重定向到 WeKnora 对齐路由体系
    {
      path: "/documents",
      redirect: `/platform/knowledge-bases/${DEFAULT_LEGACY_KB_ID}?tab=documents`,
    },
    {
      path: "/chunks",
      redirect: `/platform/knowledge-bases/${DEFAULT_LEGACY_KB_ID}?tab=chunks`,
    },
    { path: "/ask", redirect: "/platform/chat/ask" },
    { path: "/chat", redirect: "/platform/creatChat" },
    { path: "/knowledge", redirect: "/platform/knowledge-bases" },
    { path: "/:pathMatch(.*)*", redirect: "/platform/knowledge-bases" },
  ],
});

router.beforeEach(async (to) => {
  const auth = useAuthStore();
  const requiresAuth = to.meta.requiresAuth !== false;

  if (requiresAuth && !auth.isAuthenticated) {
    return { name: "login", query: { redirect: to.fullPath } };
  }
  if (auth.isAuthenticated && !auth.user) {
    await auth.ensureAuthMe();
  }
  if (to.name === "login" && auth.isAuthenticated) {
    return { name: "knowledgeBaseList" };
  }
  return true;
});

router.afterEach((to) => {
  const title = to.meta.title ? String(to.meta.title) : "工作台";
  document.title = `${title} · WeKnora 知识库`;
});

export function watchSession() {
  const auth = useAuthStore();
  watch(
    () => auth.isAuthenticated,
    (valid) => {
      const current = router.currentRoute.value;
      if (!valid && current.meta.requiresAuth !== false) {
        void router.replace({ name: "login", query: { redirect: current.fullPath } });
      }
    },
  );
}

export default router;
