<script setup lang="ts">
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";

import { login } from "@/modules/auth/api";
import { useAuthStore } from "@/modules/auth/store";
import { ApiError } from "@/shared/http/client";

const auth = useAuthStore();
const router = useRouter();
const route = useRoute();
const username = ref("");
const password = ref("");
const showPassword = ref(false);
const loading = ref(false);
const error = ref("");

async function submit() {
  if (!username.value.trim() || !password.value) { error.value = "请输入用户名和密码"; return; }
  loading.value = true;
  error.value = "";
  try {
    const result = await login(username.value.trim(), password.value);
    auth.setToken(result.access_token);
    const redirect = typeof route.query.redirect === "string" ? route.query.redirect : "/";
    await router.replace(redirect);
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : "登录失败，请检查网络后重试";
  } finally { loading.value = false; }
}
</script>

<template>
  <main class="login-page">
    <section class="login-intro"><div class="brand"><span class="brand-mark">技</span>技术文档知识库</div><div><p class="eyebrow">TECH DOC INTELLIGENCE</p><h1>让每一份技术文档，<br />都成为可检索的知识。</h1><p class="intro-text">统一管理技术文档，自动完成语义切分与向量入库，为技术文档知识服务提供可靠的数据基础。</p></div><p class="copyright">安全 · 规范 · 高效</p></section>
    <section class="login-form-section"><form class="login-card" novalidate @submit.prevent="submit"><p class="eyebrow">WELCOME BACK</p><h2>登录工作台</h2><p class="login-subtitle">使用您的账号访问知识库</p>
      <div class="field"><label class="field-label" for="username">用户名</label><input id="username" v-model="username" class="field-input" autocomplete="username" placeholder="请输入用户名" /></div>
      <div class="field"><label class="field-label" for="password">密码</label><div class="password-wrap"><input id="password" v-model="password" class="field-input" :type="showPassword ? 'text' : 'password'" autocomplete="current-password" placeholder="请输入密码" /><button type="button" @click="showPassword = !showPassword">{{ showPassword ? "隐藏" : "显示" }}</button></div></div>
      <p v-if="error" class="field-error" role="alert">{{ error }}</p>
      <button class="btn btn-primary login-submit" type="submit" :disabled="loading">{{ loading ? "正在登录…" : "登录" }}</button>
    </form></section>
  </main>
</template>

<style scoped>
.login-page { min-height: 100dvh; display: grid; grid-template-columns: 1.1fr 1fr; background: var(--surface); }
.login-intro { display: flex; flex-direction: column; justify-content: space-between; padding: 48px clamp(32px, 7vw, 100px); background: var(--primary); color: white; }
.login-intro .brand { font-size: 1.25rem; }.brand-mark { background: white; color: var(--primary); }
.eyebrow { font-size: .75rem; font-weight: 700; letter-spacing: .16em; color: var(--primary-light); }
.login-intro h1 { margin: 16px 0 24px; font-size: clamp(2rem, 3vw, 3rem); line-height: 1.35; }
.intro-text { max-width: 480px; color: #d0e1f5; line-height: 1.9; }.copyright { color: #adc5de; font-size: .875rem; }
.login-form-section { display: grid; place-items: center; padding: 32px; }.login-card { width: min(400px, 100%); }.login-card h2 { margin: 12px 0 8px; font-size: 2rem; }.login-subtitle { color: var(--text-secondary); margin-bottom: 32px; }
.password-wrap { position: relative; }.password-wrap input { padding-right: 64px; }.password-wrap button { position: absolute; right: 8px; top: 6px; height: 36px; border: 0; background: transparent; color: var(--primary); cursor: pointer; }
.login-submit { width: 100%; margin-top: 24px; }
@media (max-width: 760px) { .login-page { grid-template-columns: 1fr; }.login-intro { min-height: 280px; padding: 32px 24px; }.login-intro h1 { font-size: 1.75rem; }.intro-text, .copyright { display: none; }.login-form-section { padding: 40px 24px; } }
</style>
