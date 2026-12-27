<script setup lang="ts">
defineProps<{ content: string }>();
</script>

<template>
  <div class="user-msg-row">
    <div class="user-bubble">{{ content }}</div>
  </div>
</template>

<style scoped lang="less">
.user-msg-row {
  display: flex;
  justify-content: flex-end;
}
.user-bubble {
  max-width: min(680px, 84%);
  padding: 11px 16px;
  background: var(--rh-ink);
  color: var(--rh-ink-inverse);
  box-shadow: var(--td-shadow-1);
  font-size: 14px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
:root[theme-mode="dark"] .user-bubble {
  background: #1d1e20;
  color: #f2f0eb;
  border: 1px solid rgba(255, 123, 0, 0.35);
}
</style>
