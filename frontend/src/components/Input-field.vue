<script setup lang="ts">
import { useI18n } from "vue-i18n";
import type { KnowledgeBaseItem } from "@/types/api";

const props = withDefaults(
  defineProps<{
    modelValue: string;
    mode: "rag" | "react";
    kbs: KnowledgeBaseItem[];
    selectedKbIds: string[];
    loading?: boolean;
    allowModeSwitch?: boolean;
  }>(),
  { loading: false, allowModeSwitch: false },
);

const emit = defineEmits<{
  "update:modelValue": [val: string];
  "update:mode": [val: "rag" | "react"];
  "update:selectedKbIds": [val: string[]];
  submit: [];
  stop: [];
}>();

const { t } = useI18n();

function onKeydown(e: KeyboardEvent) {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!props.loading && props.modelValue.trim()) {
      emit("submit");
    }
  }
}
</script>

<template>
  <div class="wk-composer">
    <div class="wk-composer-controls">
      <t-radio-group
        v-if="allowModeSwitch"
        :value="mode"
        size="small"
        variant="default-filled"
        @change="(v: unknown) => emit('update:mode', v === 'react' ? 'react' : 'rag')"
      >
        <t-radio-button value="rag">RAG + Graph</t-radio-button>
        <t-radio-button value="react">ReAct Agent</t-radio-button>
      </t-radio-group>
      <t-tag v-else size="small" variant="light" theme="primary">
        {{ mode === "react" ? "ReAct Agent 推理模式" : "RAG + Graph 融合问答" }}
      </t-tag>

      <t-select
        :value="selectedKbIds"
        multiple
        :min-collapsed-num="2"
        size="small"
        placeholder="@ 选择关联知识库"
        class="kb-multi-select"
        @change="(v: unknown) => emit('update:selectedKbIds', Array.isArray(v) ? v.map(String) : [])"
      >
        <t-option v-for="kb in kbs" :key="kb.id" :value="kb.id" :label="kb.name" />
      </t-select>
    </div>

    <textarea
      :value="modelValue"
      rows="2"
      class="wk-composer-textarea"
      :placeholder="t('chat.placeholder')"
      :disabled="loading"
      @input="emit('update:modelValue', ($event.target as HTMLTextAreaElement).value)"
      @keydown="onKeydown"
    ></textarea>

    <div class="wk-composer-footer">
      <span class="char-hint">Enter 发送 · Shift+Enter 换行</span>
      <div class="composer-btns">
        <t-button v-if="loading" theme="danger" variant="outline" size="small" @click="emit('stop')">
          <template #icon><t-icon name="stop-circle" /></template>
          停止生成
        </t-button>
        <t-button
          v-else
          theme="primary"
          size="small"
          :disabled="!modelValue.trim()"
          @click="emit('submit')"
        >
          <template #icon><t-icon name="send" /></template>
          发送
        </t-button>
      </div>
    </div>
  </div>
</template>

<style scoped lang="less">
.wk-composer {
  border: 1px solid var(--td-component-border);
  border-radius: 14px;
  background: var(--td-bg-color-container);
  padding: 10px 14px;
  box-shadow: var(--td-shadow-1);
  transition: border-color 0.16s ease, box-shadow 0.16s ease;

  &:focus-within {
    border-color: var(--td-brand-color);
    box-shadow: 0 0 0 3px var(--td-brand-color-focus);
  }
}
.wk-composer-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}
.kb-multi-select {
  width: 240px;
}
.wk-composer-textarea {
  width: 100%;
  border: 0;
  outline: none;
  resize: none;
  background: transparent;
  color: var(--td-text-color-primary);
  font-size: 14px;
  line-height: 1.55;
  font-family: inherit;
}
.wk-composer-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 6px;
}
.char-hint {
  font-size: 11.5px;
  color: var(--td-text-color-placeholder);
}
.composer-btns {
  display: flex;
  gap: 8px;
}
</style>
