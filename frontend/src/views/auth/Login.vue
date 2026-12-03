<script setup lang="ts">
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import { MessagePlugin } from "tdesign-vue-next";

import { login } from "@/api/auth";
import { saveLocale, type SupportedLocale } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import { useUIStore } from "@/stores/ui";
import { ApiError } from "@/utils/request";

const authStore = useAuthStore();
const uiStore = useUIStore();
const router = useRouter();
const route = useRoute();
const { t, locale } = useI18n();

const username = ref("");
const password = ref("");
const loading = ref(false);
const errorText = ref("");

function toggleLang() {
  const next: SupportedLocale = locale.value === "zh-CN" ? "en-US" : "zh-CN";
  locale.value = next;
  saveLocale(next);
}

async function handleSubmit() {
  if (!username.value.trim() || !password.value) {
    errorText.value = t("auth.emptyError");
    return;
  }
  loading.value = true;
  errorText.value = "";
  try {
    const tokenRes = await login(username.value.trim(), password.value);
    authStore.setToken(tokenRes.access_token);
    await authStore.refreshFromAuthMe();
    MessagePlugin.success("登录成功");
    const redirect = typeof route.query.redirect === "string" ? route.query.redirect : "/platform/knowledge-bases";
    await router.replace(redirect);
  } catch (err) {
    errorText.value = err instanceof ApiError ? err.message : "登录失败，请检查网络后重试";
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div class="login-layout">
    <!-- 参照 WeKnora Login.vue 知识图谱节点背景 -->
    <div class="animated-bg" aria-hidden="true">
      <div class="knowledge-node node-1"><t-icon name="book" size="20px" /></div>
      <div class="knowledge-node node-2"><t-icon name="folder" size="20px" /></div>
      <div class="knowledge-node node-3"><t-icon name="layers" size="20px" /></div>
      <div class="knowledge-node node-4"><t-icon name="search" size="20px" /></div>
      <div class="knowledge-node node-5"><t-icon name="chat" size="20px" /></div>
      <svg class="knowledge-lines" viewBox="0 0 100 100" preserveAspectRatio="none">
        <line x1="16" y1="22" x2="36" y2="30" />
        <line x1="36" y1="30" x2="72" y2="18" />
        <line x1="20" y1="70" x2="55" y2="76" />
        <line x1="55" y1="76" x2="84" y2="54" />
        <line x1="16" y1="22" x2="20" y2="70" />
      </svg>
    </div>

    <div class="header-logo">
      <img src="@/assets/img/weknora.png" alt="WeKnora" class="logo-image" />
    </div>

    <div class="header-links">
      <t-button variant="text" size="small" @click="uiStore.toggleTheme()">
        <template #icon><t-icon :name="uiStore.themeMode === 'light' ? 'mode-dark' : 'mode-light'" /></template>
        {{ uiStore.themeMode === "light" ? t("settings.themeDark") : t("settings.themeLight") }}
      </t-button>
      <t-button variant="text" size="small" @click="toggleLang()">
        <template #icon><t-icon name="translate" /></template>
        {{ locale === "zh-CN" ? "EN" : "中文" }}
      </t-button>
    </div>

    <div class="login-container">
      <div class="login-card">
        <div class="login-head">
          <h1>{{ t("auth.title") }}</h1>
          <p>{{ t("auth.subtitle") }}</p>
        </div>

        <t-form layout="vertical" @submit="handleSubmit">
          <t-form-item :label="t('auth.username')">
            <t-input
              v-model="username"
              size="large"
              :placeholder="t('auth.usernamePlaceholder')"
              autocomplete="username"
              clearable
            >
              <template #prefix-icon><t-icon name="user" /></template>
            </t-input>
          </t-form-item>

          <t-form-item :label="t('auth.password')">
            <t-input
              v-model="password"
              type="password"
              size="large"
              :placeholder="t('auth.passwordPlaceholder')"
              autocomplete="current-password"
              @enter="handleSubmit"
            >
              <template #prefix-icon><t-icon name="lock-on" /></template>
            </t-input>
          </t-form-item>

          <t-alert v-if="errorText" theme="error" :message="errorText" class="login-alert" />

          <t-button
            theme="primary"
            type="submit"
            size="large"
            block
            :loading="loading"
            class="login-btn"
          >
            {{ loading ? t("auth.loggingIn") : t("auth.loginBtn") }}
          </t-button>
        </t-form>
      </div>
    </div>
  </div>
</template>

<style scoped lang="less">
.login-layout {
  position: relative;
  min-height: 100dvh;
  background: var(--td-bg-color-page);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.animated-bg {
  position: absolute;
  inset: 0;
  pointer-events: none;
}
.knowledge-node {
  position: absolute;
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: var(--td-bg-color-container);
  border: 1px solid var(--td-component-stroke);
  color: var(--td-brand-color);
  display: grid;
  place-items: center;
  opacity: 0.45;
  box-shadow: var(--td-shadow-1);
  animation: float-node 7s ease-in-out infinite;
}
.node-1 { top: 18%; left: 14%; }
.node-2 { top: 28%; left: 34%; animation-delay: 1s; }
.node-3 { top: 16%; right: 24%; animation-delay: 2s; }
.node-4 { bottom: 26%; left: 18%; animation-delay: 1.5s; }
.node-5 { bottom: 22%; right: 15%; animation-delay: 2.5s; }
@keyframes float-node {
  0%, 100% { transform: translateY(0); }
  50% { transform: translateY(-10px); }
}
.knowledge-lines {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  line {
    stroke: var(--td-brand-color);
    stroke-width: 0.14;
    stroke-dasharray: 1.5 1.5;
    opacity: 0.25;
  }
}

.header-logo {
  position: absolute;
  top: 24px;
  left: 32px;
  z-index: 2;
}
.logo-image {
  height: 30px;
}
.header-links {
  position: absolute;
  top: 22px;
  right: 28px;
  z-index: 2;
  display: flex;
  gap: 8px;
}

.login-container {
  position: relative;
  z-index: 2;
  flex: 1;
  display: grid;
  place-items: center;
  padding: 24px;
}
.login-card {
  width: min(420px, 100%);
  padding: 36px 32px;
  border-radius: 16px;
  background: var(--td-bg-color-container);
  border: 1px solid var(--td-component-stroke);
  box-shadow: var(--td-shadow-2);
}
.login-head {
  margin-bottom: 24px;
  h1 {
    margin: 0;
    font-size: 22px;
    font-weight: 700;
    color: var(--td-text-color-primary);
  }
  p {
    margin: 6px 0 0;
    font-size: 13px;
    color: var(--td-text-color-secondary);
  }
}
.login-alert {
  margin-bottom: 16px;
}
.login-btn {
  margin-top: 8px;
}
</style>
