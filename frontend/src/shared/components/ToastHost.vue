<script setup lang="ts">
import { useToastStore } from "@/shared/stores/toast";

const store = useToastStore();
</script>

<template>
  <div class="toast-region" aria-live="polite" aria-atomic="false">
    <div v-for="toast in store.toasts" :key="toast.id" class="toast" :class="`toast-${toast.kind}`" role="status">
      <span>{{ toast.message }}</span>
      <button type="button" aria-label="关闭通知" @click="store.dismiss(toast.id)">×</button>
    </div>
  </div>
</template>

<style scoped>
.toast-region { position: fixed; right: 24px; bottom: 24px; z-index: 100; display: grid; gap: 12px; max-width: min(420px, calc(100vw - 32px)); }
.toast { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 14px 16px; border-radius: 10px; box-shadow: var(--shadow-lg); background: var(--surface); color: var(--text); border-left: 4px solid var(--success); font-size: .9rem; }
.toast-error { border-left-color: var(--danger); }
.toast button { flex: 0 0 32px; border: 0; background: transparent; color: var(--text-secondary); font-size: 22px; cursor: pointer; }
@media (max-width: 640px) { .toast-region { right: 16px; bottom: 16px; } }
</style>
