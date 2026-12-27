<script setup lang="ts">
import type { ChatToolCall } from "@/types/api";
import { renderMarkdown } from "@/utils/chatMarkdownRenderer";
import GraphQueryResultsCard from "@/views/chat/components/GraphQueryResultsCard.vue";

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
          <GraphQueryResultsCard
            v-if="tc.tool === 'kb_graph_explore' && tc.output"
            :data="(tc.output as any)"
          />
          <template v-else>
            <div class="tool-label">Args</div>
            <pre>{{ JSON.stringify(tc.args, null, 2) }}</pre>
            <template v-if="tc.output">
              <div class="tool-label">Output</div>
              <pre>{{ JSON.stringify(tc.output, null, 2) }}</pre>
            </template>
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
  background: var(--td-bg-color-secondarycontainer);
  padding: 8px 12px;
}
.agent-step-head {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--td-text-color-primary);
}
.step-dot {
  width: 7px;
  height: 7px;
  background: var(--rh-ink);
  &.is-live {
    background: var(--rh-orange);
    animation: rh-led-pulse 0.9s ease-in-out infinite;
  }
}
.step-pre {
  margin: 8px 0 0;
  white-space: pre-wrap;
  font-family: var(--app-font-family-mono);
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--td-text-color-secondary);
}
.tools-timeline {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.tool-step {
  border: 1px solid var(--rh-hairline);
  background: var(--rh-card);
  padding: 6px 10px;
}
.tool-step-head {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  font-family: var(--app-font-family-mono);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
}
.tool-pending {
  margin-left: auto;
  font-size: 10.5px;
  font-weight: 700;
  padding: 1px 6px;
  background: var(--rh-orange);
  color: #111214;
}
.tool-step-body {
  margin-top: 6px;
  pre {
    margin: 4px 0;
    padding: 9px 10px;
    background: #111214;
    color: #f2f0eb;
    font-family: var(--app-font-family-mono);
    font-size: 11px;
    overflow-x: auto;
  }
}
.tool-label {
  font-family: var(--app-font-family-mono);
  font-size: 10.5px;
  font-weight: 700;
  color: var(--td-text-color-placeholder);
  margin-top: 6px;
}
.streaming-placeholder {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--td-text-color-secondary);
}
</style>
