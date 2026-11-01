<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from "vue";

const props = withDefaults(defineProps<{ open: boolean; title: string; maxWidth?: string }>(), { maxWidth: "480px" });
const emit = defineEmits<{ close: [] }>();
const panel = ref<HTMLElement | null>(null);
let previousFocus: HTMLElement | null = null;

function onKeydown(event: KeyboardEvent) {
  if (!props.open) return;
  if (event.key === "Escape") emit("close");
  // 模态框开启时把 Tab 焦点留在面板中，避免误操作背后页面。
  if (event.key === "Tab" && panel.value) {
    const focusable = panel.value.querySelectorAll<HTMLElement>("button, input, select, textarea, [tabindex='0']");
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first && last) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last && first) { event.preventDefault(); first.focus(); }
  }
}

watch(() => props.open, async (open) => {
  if (open) {
    previousFocus = document.activeElement as HTMLElement | null;
    document.body.style.overflow = "hidden";
    await nextTick();
    panel.value?.focus();
  } else {
    document.body.style.overflow = "";
    previousFocus?.focus();
  }
});
onBeforeUnmount(() => { document.body.style.overflow = ""; });
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="modal-backdrop" @click.self="emit('close')" @keydown="onKeydown">
      <section ref="panel" class="modal-panel card" role="dialog" aria-modal="true" :aria-label="title" :style="{ maxWidth }" tabindex="-1">
        <header class="modal-header">
          <h2>{{ title }}</h2>
          <button class="icon-btn" type="button" aria-label="关闭对话框" @click="emit('close')">×</button>
        </header>
        <slot />
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.modal-backdrop { position: fixed; inset: 0; z-index: 50; display: grid; place-items: center; padding: 20px; background: rgb(15 32 51 / 45%); }
.modal-panel { width: 100%; max-height: calc(100dvh - 40px); overflow-y: auto; padding: 24px; outline: none; animation: modal-in 180ms ease-out; }
.modal-header { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 24px; }
.modal-header h2 { font-size: 1.25rem; }
.icon-btn { width: 44px; height: 44px; border: 0; border-radius: 8px; background: transparent; color: var(--text-secondary); font-size: 26px; cursor: pointer; }
.icon-btn:hover { background: var(--surface-muted); color: var(--text); }
@keyframes modal-in { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }
@media (prefers-reduced-motion: reduce) { .modal-panel { animation: none; } }
</style>
