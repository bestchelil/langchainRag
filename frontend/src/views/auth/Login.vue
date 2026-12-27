<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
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

const clockHM = ref("00:00");
const clockSec = ref("00");
const clockDate = ref("");
let clockTimer: ReturnType<typeof setInterval> | null = null;

function updateClock() {
  const now = new Date();
  clockHM.value = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
  clockSec.value = String(now.getSeconds()).padStart(2, "0");
  clockDate.value = `${now.getFullYear()}.${String(now.getMonth() + 1).padStart(2, "0")}.${String(now.getDate()).padStart(2, "0")}`;
}

const capabilities = [
  { code: "KB-01", title: "多知识库隔离", desc: "按租户与成员角色独立管控文档、分块、索引代际与访问权限" },
  { code: "IR-02", title: "双路混合检索", desc: "语义向量与 BM25 字面召回融合，回表校验有效状态，附原文出处" },
  { code: "KG-03", title: "知识图谱与自动 Wiki", desc: "支持 MySQL / Neo4j 双后端关系抽取、断点续传与互链维基" },
];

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
    const redirect =
      typeof route.query.redirect === "string" ? route.query.redirect : "/platform/knowledge-bases";
    await router.replace(redirect);
  } catch (err) {
    errorText.value = err instanceof ApiError ? err.message : "登录失败，请检查账号或网络后重试";
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  updateClock();
  clockTimer = setInterval(updateClock, 1000);
});

onBeforeUnmount(() => {
  if (clockTimer !== null) clearInterval(clockTimer);
});
</script>

<template>
  <div class="login-shell rh-grid-bg">
    <!-- 左侧：莱茵生命暖石纸 / 黑曜终端主视觉场 -->
    <aside class="login-aside">
      <div class="orbital-field" aria-hidden="true">
        <svg class="orbital-ring is-outer" viewBox="0 0 520 520" fill="none">
          <circle cx="260" cy="260" r="244" stroke="currentColor" stroke-width="0.9" stroke-dasharray="2 8" />
          <circle cx="260" cy="260" r="210" stroke="currentColor" stroke-width="0.7" opacity="0.55" />
          <line x1="260" y1="0" x2="260" y2="28" stroke="currentColor" stroke-width="1.2" />
          <line x1="260" y1="492" x2="260" y2="520" stroke="currentColor" stroke-width="1.2" />
          <line x1="0" y1="260" x2="28" y2="260" stroke="currentColor" stroke-width="1.2" />
          <line x1="492" y1="260" x2="520" y2="260" stroke="currentColor" stroke-width="1.2" />
        </svg>
        <svg class="orbital-ring is-inner" viewBox="0 0 520 520" fill="none">
          <circle cx="260" cy="260" r="168" stroke="currentColor" stroke-width="1" stroke-dasharray="18 10" />
          <circle cx="260" cy="260" r="122" stroke="currentColor" stroke-width="0.8" opacity="0.6" />
          <rect x="424" y="256" width="8" height="8" fill="var(--rh-orange)" />
          <rect x="88" y="256" width="8" height="8" fill="var(--rh-accent)" />
        </svg>
        <div class="orbital-crosshair" />
      </div>

      <header class="aside-top">
        <div class="brand-line">
          <span class="rh-kicker">LANGCHAIN RAG</span>
          <span class="rh-mono aside-path">KNOWLEDGE TERMINAL / 01</span>
        </div>
        <div class="brand-wordmark rh-aperture-title">
          langchainRag<span class="rh-dot" aria-hidden="true"></span>
        </div>
      </header>

      <div class="aside-body">
        <h2 class="aside-headline rh-aperture-title">面向多业务文档的<br />检索增强与知识工作台</h2>
        <p class="aside-copy">
          统一接入制度手册、合同协议、产品说明与研发资料，让每次回答都有可核验的段落与关系依据。
        </p>

        <ul class="cap-list">
          <li
            v-for="(item, idx) in capabilities"
            :key="item.code"
            class="cap-item"
            :style="{ animationDelay: `${80 + idx * 55}ms` }"
          >
            <span class="cap-code rh-mono">{{ item.code }}</span>
            <div class="cap-copy">
              <strong>{{ item.title }}</strong>
              <p>{{ item.desc }}</p>
            </div>
          </li>
        </ul>
      </div>

      <footer class="aside-foot">
        <span class="status-led" aria-hidden="true"></span>
        <span class="rh-mono">STANDBY // FASTAPI · VUE 3 · MILVUS · MYSQL / NEO4J</span>
      </footer>
    </aside>

    <!-- 右侧：纯直角档案登录面板 -->
    <main class="login-main">
      <div class="top-tools">
        <div class="live-clock rh-mono" aria-label="系统时间">
          <span class="clock-hm">{{ clockHM }}</span>
          <span class="clock-sec">{{ clockSec }}</span>
          <span class="clock-date">{{ clockDate }}</span>
        </div>
        <div class="util-group">
          <button type="button" class="util-btn" @click="uiStore.toggleTheme()">
            <t-icon :name="uiStore.themeMode === 'light' ? 'mode-dark' : 'mode-light'" size="14px" />
            <span>{{ uiStore.themeMode === "light" ? t("settings.themeDark") : t("settings.themeLight") }}</span>
          </button>
          <button type="button" class="util-btn" @click="toggleLang()">
            <t-icon name="translate" size="14px" />
            <span>{{ locale === "zh-CN" ? "EN" : "中文" }}</span>
          </button>
        </div>
      </div>

      <div class="login-panel">
        <div class="mobile-brand">
          <span class="rh-kicker">LANGCHAIN RAG</span>
          <span class="mobile-brand-name">Terminal<span class="rh-dot" aria-hidden="true"></span></span>
        </div>

        <div class="login-head">
          <div class="login-head-row">
            <h1>{{ t("auth.title") }}</h1>
            <span class="rh-mono head-code">AUTH // 00</span>
          </div>
          <p>{{ t("auth.subtitle") }}</p>
        </div>

        <t-form label-align="top" @submit="handleSubmit">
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

          <t-alert v-if="errorText" theme="error" :message="errorText" class="login-alert" role="alert" />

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
    </main>
  </div>
</template>

<style scoped lang="less">
.login-shell {
  min-height: 100dvh;
  display: grid;
  grid-template-columns: minmax(430px, 53%) 1fr;
  background: var(--rh-paper-radial);
}

.login-aside {
  position: relative;
  isolation: isolate;
  overflow: hidden;
  background: transparent;
  color: var(--rh-ink);
  padding: 32px clamp(28px, 4vw, 60px);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  border-right: 1px solid var(--rh-hairline-strong);
}

.orbital-field {
  position: absolute;
  inset: 0;
  z-index: -1;
  pointer-events: none;
  overflow: hidden;
}

.orbital-ring {
  position: absolute;
  right: -195px;
  top: 50%;
  width: clamp(360px, 34vw, 480px);
  height: auto;
  margin-top: clamp(-240px, -17vw, -180px);
  color: var(--rh-ink);
  opacity: 0.16;

  &.is-outer {
    animation: rh-orbit-cw 68s linear infinite;
  }
  &.is-inner {
    opacity: 0.24;
    animation: rh-orbit-ccw 46s linear infinite;
  }
}

.orbital-crosshair {
  position: absolute;
  inset: 18px;
  background:
    linear-gradient(var(--rh-hairline-strong), var(--rh-hairline-strong)) top left / 14px 1px no-repeat,
    linear-gradient(var(--rh-hairline-strong), var(--rh-hairline-strong)) top left / 1px 14px no-repeat,
    linear-gradient(var(--rh-hairline-strong), var(--rh-hairline-strong)) bottom right / 14px 1px no-repeat,
    linear-gradient(var(--rh-hairline-strong), var(--rh-hairline-strong)) bottom right / 1px 14px no-repeat;
}

.aside-top {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.brand-line {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.aside-path {
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.12em;
  color: var(--rh-mute);
}

.brand-wordmark {
  font-family: var(--app-font-display);
  font-size: clamp(24px, 2.2vw, 34px);
  font-weight: 800;
  letter-spacing: -0.04em;
  line-height: 1.05;
  color: var(--rh-ink);
}

.aside-body {
  position: relative;
  max-width: 450px;
  margin: auto 0;
  padding: 24px 0;
}

.aside-headline {
  margin: 0 0 14px;
  font-size: clamp(26px, 2.7vw, 38px);
  line-height: 1.22;
  font-weight: 800;
  letter-spacing: -0.03em;
  color: var(--rh-ink);
}

.aside-copy {
  margin: 0 0 32px;
  font-size: 14px;
  line-height: 1.72;
  color: var(--rh-ink-soft);
  max-width: 410px;
}

.cap-list {
  list-style: none;
  margin: 0;
  padding: 0;
  border-top: 1px solid var(--rh-ink);
}

.cap-item {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 15px 0;
  border-bottom: 1px solid var(--rh-hairline);
  animation: rh-row-enter 0.34s var(--ease-settle) both;
}

.cap-code {
  flex-shrink: 0;
  padding: 3px 6px;
  margin-top: 2px;
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.06em;
  background: var(--rh-tab);
  color: var(--rh-ink);
  border: 1px solid var(--rh-hairline-strong);
}

.cap-copy {
  strong {
    display: block;
    font-size: 14px;
    font-weight: 700;
    color: var(--rh-ink);
    margin-bottom: 3px;
  }
  p {
    margin: 0;
    font-size: 12.5px;
    line-height: 1.55;
    color: var(--rh-ink-soft);
  }
}

.aside-foot {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 10.5px;
  letter-spacing: 0.06em;
  color: var(--rh-mute);
}

.status-led {
  width: 6px;
  height: 6px;
  background: var(--rh-accent);
  flex-shrink: 0;
  animation: rh-led-pulse 2s ease-in-out infinite;
}

.login-main {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px 28px;
  background: var(--rh-card);
}

.top-tools {
  position: absolute;
  top: 22px;
  left: 28px;
  right: 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.live-clock {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
  color: var(--rh-ink);
}

.clock-hm {
  font-family: var(--app-font-display);
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.04em;
}

.clock-sec {
  font-size: 11px;
  font-weight: 700;
  color: var(--rh-orange-deep);
}

.clock-date {
  margin-left: 8px;
  font-size: 10.5px;
  color: var(--rh-mute);
  letter-spacing: 0.06em;
}

.util-group {
  display: flex;
  gap: 6px;
}

.util-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 11px;
  border: 1px solid var(--rh-hairline-strong);
  background: var(--rh-paper);
  color: var(--rh-ink);
  font-family: inherit;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 150ms var(--ease-settle), color 150ms var(--ease-settle), border-color 150ms var(--ease-settle);

  &:hover {
    background: var(--rh-ink);
    border-color: var(--rh-ink);
    color: var(--rh-ink-inverse);
  }
}

.login-panel {
  width: min(392px, 100%);
  padding: 28px 28px 30px;
  background: var(--rh-paper);
  border: 1px solid var(--rh-hairline-strong);
  box-shadow: var(--td-shadow-1);

  :deep(.t-input) {
    background: var(--rh-card);
  }
}

.mobile-brand {
  display: none;
  align-items: center;
  gap: 8px;
  margin-bottom: 20px;
}

.mobile-brand-name {
  font-family: var(--app-font-display);
  font-size: 16px;
  font-weight: 800;
  color: var(--rh-ink);
}

.login-head {
  margin-bottom: 24px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--rh-ink);

  p {
    margin: 6px 0 0;
    font-size: 13px;
    line-height: 1.55;
    color: var(--rh-ink-soft);
  }
}

.login-head-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  h1 {
    margin: 0;
    font-size: 24px;
    font-weight: 800;
    letter-spacing: -0.025em;
    color: var(--rh-ink);
  }
}

.head-code {
  font-size: 10px;
  font-weight: 700;
  color: var(--rh-mute);
  letter-spacing: 0.1em;
}

.login-alert {
  margin-bottom: 16px;
}

.login-btn {
  margin-top: 8px;
  height: 44px;
  font-size: 14.5px;
  letter-spacing: 0.06em;
}

@media (max-width: 940px) {
  .login-shell {
    grid-template-columns: 1fr;
  }
  .login-aside {
    display: none;
  }
  .mobile-brand {
    display: inline-flex;
  }
  .clock-date {
    display: none;
  }
}
</style>
