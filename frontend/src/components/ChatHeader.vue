<script setup lang="ts">
const props = withDefaults(
  defineProps<{
    title: string;
    mode: "rag" | "react";
    kbNames?: string[];
    referencesCount?: number;
    drawerOpen?: boolean;
  }>(),
  { kbNames: () => [], referencesCount: 0, drawerOpen: false },
);

const emit = defineEmits<{
  toggleReferences: [];
}>();
</script>

<template>
  <header class="chat-header">
    <div class="chat-header-left">
      <h1 class="chat-title">{{ props.title }}</h1>
      <t-tag size="small" theme="primary" variant="light">
        {{ mode === "react" ? "ReAct Agent" : "RAG + Graph" }}
      </t-tag>
      <t-tag v-for="name in kbNames" :key="name" size="small" variant="outline">{{ name }}</t-tag>
    </div>

    <div class="chat-header-right">
      <t-button
        size="small"
        :variant="drawerOpen ? 'base' : 'outline'"
        :theme="drawerOpen ? 'primary' : 'default'"
        @click="emit('toggleReferences')"
      >
        <template #icon><t-icon name="book" /></template>
        引用出处 ({{ referencesCount }})
      </t-button>
    </div>
  </header>
</template>

<style scoped lang="less">
.chat-header {
  height: var(--app-chat-header-height, 54px);
  padding: 0 24px;
  border-bottom: 1px solid var(--rh-hairline-strong);
  background: var(--rh-card);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
}
.chat-header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  overflow: hidden;
}
.chat-title {
  margin: 0;
  font-size: 15px;
  font-weight: 800;
  letter-spacing: -0.02em;
  color: var(--td-text-color-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.chat-header-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
</style>
