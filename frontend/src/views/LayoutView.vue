<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";

import { useAuthStore } from "@/modules/auth/store";
import { navItems } from "@/modules/registry";

const auth = useAuthStore();
const router = useRouter();
const menuOpen = ref(false);

function logout() {
  auth.logout();
  void router.replace({ name: "login" });
}
</script>

<template>
  <div class="app-shell">
    <a class="skip-link" href="#main-content">跳转到主要内容</a>
    <aside class="sidebar" :class="{ open: menuOpen }">
      <div class="brand"><span class="brand-mark">政</span><span>政务知识库<small>POLICY KNOWLEDGE</small></span></div>
      <nav aria-label="主导航" class="side-nav">
        <RouterLink v-for="item in navItems" :key="item.key" :to="{ name: item.to }" class="nav-link" @click="menuOpen = false">
          <component :is="item.icon" />{{ item.label }}
        </RouterLink>
      </nav>
      <div class="side-note"><span class="live-dot"></span>知识服务运行中<p>让政策文件成为可检索的知识</p></div>
    </aside>
    <div v-if="menuOpen" class="sidebar-scrim" @click="menuOpen = false"></div>
    <div class="workspace">
      <header class="topbar">
        <button class="menu-btn" type="button" aria-label="展开导航" @click="menuOpen = !menuOpen">☰</button>
        <span class="breadcrumb">工作台 <span>/</span> {{ $route.meta.title }}</span>
        <div class="account"><div class="avatar">{{ auth.username.slice(0, 1).toUpperCase() }}</div><div><strong>{{ auth.username }}</strong><span>{{ auth.roleLabel }}</span></div><button type="button" class="btn btn-ghost logout" @click="logout">退出</button></div>
      </header>
      <main id="main-content" class="main-content" tabindex="-1"><RouterView /></main>
    </div>
  </div>
</template>
