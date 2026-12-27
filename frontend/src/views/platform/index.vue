<script setup lang="ts">
import Menu from "@/components/menu.vue";
import GlobalCommandPalette from "@/components/GlobalCommandPalette.vue";
import Settings from "@/views/settings/Settings.vue";
import { useUIStore } from "@/stores/ui";

const uiStore = useUIStore();
</script>

<template>
  <div class="platform-shell" :style="{ '--sidebar-width': `${uiStore.sidebarDisplayWidth}px` }">
    <div class="rh-micro-bg" aria-hidden="true"></div>
    <a href="#main-content" class="skip-link">跳到主内容</a>
    <Menu />
    <main id="main-content" class="platform-main" tabindex="-1">
      <RouterView v-slot="{ Component, route }">
        <Transition name="rh-view" mode="out-in">
          <component :is="Component" :key="route.path" />
        </Transition>
      </RouterView>
    </main>
    <Settings />
    <GlobalCommandPalette />
  </div>
</template>

<style scoped lang="less">
.platform-shell {
  position: relative;
  display: flex;
  width: 100%;
  height: 100dvh;
  background: var(--rh-paper-radial);
  overflow: hidden;
}
.rh-micro-bg {
  position: fixed;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  background-image:
    linear-gradient(to right, var(--rh-grid-line) 1px, transparent 1px),
    linear-gradient(to bottom, var(--rh-grid-line) 1px, transparent 1px);
  background-size: 48px 48px;
}
.platform-main {
  position: relative;
  z-index: 1;
  flex: 1;
  min-width: 0;
  height: 100dvh;
  overflow-y: auto;
  background: transparent;
  outline: none;
}

/* 莱茵视图切换：入场略长、退场利落 */
.rh-view-enter-active {
  transition: opacity 220ms var(--ease-settle), transform 240ms var(--ease-settle);
}
.rh-view-leave-active {
  transition: opacity 120ms ease, transform 120ms ease;
}
.rh-view-enter-from {
  opacity: 0;
  transform: translateY(6px);
}
.rh-view-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

@media (prefers-reduced-motion: reduce) {
  .rh-view-enter-from,
  .rh-view-leave-to {
    transform: none;
  }
}
</style>
