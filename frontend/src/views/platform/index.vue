<script setup lang="ts">
import Menu from "@/components/menu.vue";
import GlobalCommandPalette from "@/components/GlobalCommandPalette.vue";
import Settings from "@/views/settings/Settings.vue";
import { useUIStore } from "@/stores/ui";

const uiStore = useUIStore();
</script>

<template>
  <div class="main" :style="{ '--sidebar-width': `${uiStore.sidebarDisplayWidth}px` }">
    <Menu />
    <div class="platform-route-outlet">
      <RouterView />
    </div>
    <Settings />
    <GlobalCommandPalette />
  </div>
</template>

<style scoped lang="less">
.main {
  display: flex;
  width: 100%;
  height: 100dvh;
  background: var(--td-bg-color-page);
  overflow: hidden;
}
.platform-route-outlet {
  flex: 1;
  min-width: 0;
  height: 100dvh;
  overflow-y: auto;
  background: var(--td-bg-color-container);
}
</style>
