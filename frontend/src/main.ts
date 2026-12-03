import { createApp } from "vue";
import { createPinia } from "pinia";
import TDesign from "tdesign-vue-next";
import "tdesign-vue-next/dist/tdesign.css";
import "katex/dist/katex.min.css";
import "@/assets/theme/theme.css";
import "@/assets/theme/tdesign-overrides.less";
import "@/assets/dropdown-menu.less";
import "@/components/css/chat-hljs-theme.less";
import "@/components/css/chat-markdown.less";

import App from "./App.vue";
import i18n from "./i18n";
import router, { watchSession } from "./router";
import { useAuthStore } from "@/stores/auth";
import { applyTheme } from "@/stores/ui";
import { installTDesignIconOfflineGuard } from "@/utils/tdesign-icon-offline";

installTDesignIconOfflineGuard();

const savedTheme =
  typeof localStorage !== "undefined" && localStorage.getItem("WeKnora_theme") === "dark"
    ? "dark"
    : "light";
applyTheme(savedTheme);

async function bootstrap() {
  const app = createApp(App);
  app.config.errorHandler = (err, _instance, info) => {
    console.error("[WeKnora] Unhandled Vue error:", err, info);
  };

  app.use(TDesign);
  const pinia = createPinia();
  app.use(pinia);

  const authStore = useAuthStore();
  if (authStore.isAuthenticated) {
    try {
      await authStore.refreshFromAuthMe();
    } catch {
      /* best effort */
    }
  }

  app.use(router);
  app.use(i18n);
  watchSession();

  await router.isReady();
  app.mount("#app");
}

void bootstrap();
