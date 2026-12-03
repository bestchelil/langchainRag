<script setup lang="ts">
import { onBeforeUnmount, onMounted } from "vue";

const props = withDefaults(
  defineProps<{
    visible: boolean;
    title?: string;
  }>(),
  { title: "设置" },
);

const emit = defineEmits<{ close: [] }>();

function onKeydown(e: KeyboardEvent) {
  if (props.visible && e.key === "Escape") {
    emit("close");
  }
}

onMounted(() => window.addEventListener("keydown", onKeydown));
onBeforeUnmount(() => window.removeEventListener("keydown", onKeydown));
</script>

<template>
  <Teleport to="body">
    <Transition name="wk-modal-fade">
      <div v-if="visible" class="wk-settings-overlay" @click.self="emit('close')">
        <div class="wk-settings-shell" role="dialog" aria-modal="true" :aria-label="title">
          <slot name="sidebar" />
          <div class="wk-settings-main">
            <div class="wk-settings-header">
              <slot name="header" />
              <button type="button" class="wk-settings-close" aria-label="关闭" @click="emit('close')">
                <t-icon name="close" size="18px" />
              </button>
            </div>
            <div class="wk-settings-body">
              <slot />
            </div>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped lang="less">
.wk-settings-overlay {
  position: fixed;
  inset: 0;
  z-index: var(--z-modal);
  background: rgba(0, 0, 0, 0.48);
  backdrop-filter: blur(2px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}

.wk-settings-shell {
  width: min(960px, 100%);
  height: min(680px, calc(100dvh - 40px));
  display: flex;
  border-radius: var(--app-radius-xl);
  background: var(--td-bg-color-container);
  border: 1px solid var(--td-component-stroke);
  box-shadow: var(--td-shadow-3);
  overflow: hidden;
}

.wk-settings-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.wk-settings-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 24px;
  border-bottom: 1px solid var(--td-component-stroke);
}

.wk-settings-close {
  width: 32px;
  height: 32px;
  border-radius: var(--app-radius-sm);
  border: 0;
  background: transparent;
  color: var(--td-text-color-secondary);
  display: grid;
  place-items: center;
  cursor: pointer;

  &:hover {
    background: var(--td-bg-color-secondarycontainer);
    color: var(--td-text-color-primary);
  }
}

.wk-settings-body {
  flex: 1;
  overflow-y: auto;
  padding: 20px 24px;
}

.wk-modal-fade-enter-active,
.wk-modal-fade-leave-active {
  transition: opacity 0.16s ease;
}
.wk-modal-fade-enter-from,
.wk-modal-fade-leave-to {
  opacity: 0;
}

@media (max-width: 720px) {
  .wk-settings-shell {
    flex-direction: column;
    height: calc(100dvh - 24px);
  }
}
</style>
