<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import type { KnowledgeBaseItem } from "@/types/api";

const props = withDefaults(
  defineProps<{
    modelValue: string;
    mode: "react" | "ask";
    kbs: KnowledgeBaseItem[];
    selectedKbIds: string[];
    loading?: boolean;
    allowModeSwitch?: boolean;
  }>(),
  { loading: false, allowModeSwitch: true },
);

const emit = defineEmits<{
  "update:modelValue": [val: string];
  "update:mode": [val: "react" | "ask"];
  "update:selectedKbIds": [val: string[]];
  submit: [];
  stop: [];
}>();

const { t } = useI18n();

const charCount = computed(() => Array.from(props.modelValue.trim()).length);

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
        @change="(v: string | number) => emit('update:mode', v === 'ask' ? 'ask' : 'react')"
      >
        <t-radio-button value="react">{{ t("chat.modeReact") }}</t-radio-button>
        <t-radio-button value="ask">{{ t("chat.modeAsk") }}</t-radio-button>
      </t-radio-group>

      <t-select
        v-if="mode === 'react'"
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

      <t-tag v-else size="small" variant="light" theme="success">
        主文档库（Dense + BM25 + RRF + 澄清门控）
      </t-tag>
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
      <span class="char-hint">
        <template v-if="mode === 'ask'">{{ charCount }} / 2000 字符</template>
        <template v-else>Enter 发送 · Shift+Enter 换行</template>
      </span>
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
  flex-wrap: wrap;
  margin-bottom: 8px;
}
.kb-multi-select {
  min-width: 220px;
  max-width: 380px;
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
  min-height: 48px;
  max-height: 180px;
}
.wk-composer-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 6px;
}
.char-hint {
  font-size: 11.5px;
  color: var(--td-text-color-placeholder);
}
</style>
