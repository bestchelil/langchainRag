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
  padding: 10px 15px;
  border-radius: 14px 14px 4px 14px;
  background: var(--td-brand-color);
  color: #fff;
  font-size: 14px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
