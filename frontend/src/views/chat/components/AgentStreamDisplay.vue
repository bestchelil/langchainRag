<script setup lang="ts">
import type { ChatToolCall } from "@/types/api";
import { renderMarkdown } from "@/utils/chatMarkdownRenderer";

defineProps<{
  content: string;
  thinkingTrace?: string | null;
  toolCalls?: ChatToolCall[];
  streaming?: boolean;
}>();
</script>

<template>
  <div class="agent-stream">
    <!-- Thinking 推理链 -->
    <details v-if="thinkingTrace" class="agent-step" :open="streaming">
      <summary class="agent-step-head">
        <span class="step-dot" :class="{ 'is-live': streaming }"></span>
        <span>思考过程 (Thinking)</span>
      </summary>
      <pre class="step-pre">{{ thinkingTrace }}</pre>
    </details>

    <!-- 工具调用步骤时间线 -->
    <div v-if="toolCalls && toolCalls.length" class="tools-timeline">
      <details v-for="(tc, idx) in toolCalls" :key="idx" class="tool-step">
        <summary class="tool-step-head">
          <t-icon name="tools" size="13px" />
          <span>Step {{ tc.step }} · {{ tc.tool }}</span>
          <span v-if="!tc.output && streaming" class="tool-pending">执行中…</span>
        </summary>
        <div class="tool-step-body">
          <div class="tool-label">Args</div>
          <pre>{{ JSON.stringify(tc.args, null, 2) }}</pre>
          <template v-if="tc.output">
            <div class="tool-label">Output</div>
            <pre>{{ JSON.stringify(tc.output, null, 2) }}</pre>
          </template>
        </div>
      </details>
    </div>

    <!-- 最终回答正文 -->
    <div
      v-if="content"
      class="wk-markdown agent-answer"
      v-html="renderMarkdown(content)"
    />
    <div v-else-if="streaming" class="streaming-placeholder">
      <span class="step-dot is-live"></span>
      <span>正在思考与检索…</span>
    </div>
  </div>
</template>

<style scoped lang="less">
.agent-stream {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.agent-step {
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
  padding: 8px 12px;
}
.agent-step-head {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
}
.step-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--td-brand-color);
  &.is-live {
    box-shadow: 0 0 0 4px var(--td-brand-color-light);
  }
}
.step-pre {
  margin: 8px 0 0;
  white-space: pre-wrap;
  font-family: var(--app-font-family-mono);
  font-size: 12px;
  line-height: 1.55;
  color: var(--td-text-color-secondary);
}
.tools-timeline {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.tool-step {
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-sm);
  background: var(--td-bg-color-container);
  padding: 6px 10px;
}
.tool-step-head {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  font-size: 12px;
  font-weight: 500;
  color: var(--td-text-color-secondary);
}
.tool-pending {
  margin-left: auto;
  font-size: 11px;
  color: var(--td-brand-color);
}
.tool-step-body {
  margin-top: 6px;
  pre {
    margin: 4px 0;
    padding: 8px;
    border-radius: 4px;
    background: var(--td-bg-color-secondarycontainer);
    font-family: var(--app-font-family-mono);
    font-size: 11.5px;
    overflow-x: auto;
  }
}
.tool-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--td-text-color-placeholder);
}
.streaming-placeholder {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--td-text-color-secondary);
}
</style>
