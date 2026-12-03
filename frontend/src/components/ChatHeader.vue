<script setup lang="ts">
const props = withDefaults(
  defineProps<{
    title: string;
    mode: "react" | "ask";
    kbNames?: string[];
    referencesCount?: number;
    drawerOpen?: boolean;
  }>(),
  { kbNames: () => [], referencesCount: 0, drawerOpen: false },
);

const emit = defineEmits<{
  toggleReferences: [];
  clearAsk: [];
}>();
</script>

<template>
  <header class="chat-header">
    <div class="chat-header-left">
      <strong class="chat-title">{{ props.title }}</strong>
      <t-tag size="small" :theme="mode === 'react' ? 'primary' : 'success'" variant="light">
        {{ mode === "react" ? "ReAct Agent" : "RAG 双路检索" }}
      </t-tag>
      <t-tag v-for="name in kbNames" :key="name" size="small" variant="outline">{{ name }}</t-tag>
    </div>

    <div class="chat-header-right">
      <t-button v-if="mode === 'ask'" size="small" variant="text" @click="emit('clearAsk')">
        清空对话
      </t-button>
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
  height: var(--app-chat-header-height, 44px);
  padding: 0 20px;
  border-bottom: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-container);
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
  font-size: 14px;
  font-weight: 600;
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
