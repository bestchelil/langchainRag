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
  background: rgba(12, 16, 20, 0.6);
  backdrop-filter: blur(4px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}

.wk-settings-shell {
  width: min(960px, 100%);
  height: min(680px, calc(100dvh - 40px));
  display: flex;
  background: var(--td-bg-color-container);
  border: 1px solid var(--rh-ink);
  border-top: 3px solid var(--rh-orange);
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
  padding: 14px 20px 14px 24px;
  border-bottom: 1px solid var(--td-component-stroke);
}

.wk-settings-close {
  width: 34px;
  height: 34px;
  border: 0;
  background: var(--rh-ink);
  color: var(--rh-ink-inverse);
  display: grid;
  place-items: center;
  cursor: pointer;
  transition: background-color 140ms var(--ease-settle), color 140ms var(--ease-settle), transform 180ms var(--ease-settle);

  &:hover {
    background: var(--rh-orange);
    color: #111214;
    svg {
      transform: rotate(90deg);
    }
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
