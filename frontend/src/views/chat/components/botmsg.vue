<script setup lang="ts">
import { computed } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import StatusBadge from "@/components/StatusBadge.vue";
import type { ChatMessageItem } from "@/types/api";
import { renderMarkdown } from "@/utils/chatMarkdownRenderer";
import AgentStreamDisplay from "@/views/chat/components/AgentStreamDisplay.vue";

const props = defineProps<{
  message: ChatMessageItem;
  streaming?: boolean;
}>();

const emit = defineEmits<{
  openReferences: [];
  chooseClarification: [option: string];
}>();

const askOverrides = {
  generated: { label: "已生成 (generated)", kind: "success" as const },
  retrieval_only: { label: "仅检索 (retrieval_only)", kind: "warning" as const },
  clarification: { label: "需澄清 (clarification)", kind: "warning" as const },
  failed: { label: "失败 (failed)", kind: "danger" as const },
};

const refCount = computed(() => {
  if (props.message.askResult) {
    return (
      (props.message.askResult.sources?.length ?? 0) +
      (props.message.askResult.context_blocks?.length ?? 0)
    );
  }
  return (props.message.citations?.length ?? 0) + (props.message.graph_triples?.length ?? 0);
});

async function copyText() {
  try {
    await navigator.clipboard.writeText(props.message.content);
    MessagePlugin.success("已复制回答内容");
  } catch {
    MessagePlugin.warning("复制失败");
  }
}
</script>

<template>
  <div class="bot-msg-row">
    <div class="bot-avatar" aria-hidden="true">AI</div>
    <div class="bot-body">
      <!-- /api/ask 单轮检索问答状态与内容 -->
      <template v-if="message.askResult">
        <div class="ask-status-bar">
          <StatusBadge :status="message.askResult.status" :overrides="askOverrides" />
          <span v-if="message.askResult.error_code" class="err-code">
            {{ message.askResult.error_code }}
          </span>
          <span v-if="message.askResult.status === 'retrieval_only'" class="warn-note">
            生成暂不可用，以下仅供核对检索上下文。
          </span>
        </div>

        <div class="wk-markdown bot-markdown" v-html="renderMarkdown(message.content)" />

        <div
          v-if="message.askResult.status === 'clarification' && message.askResult.clarifications.length"
          class="clarify-box"
        >
          <div class="clarify-title">请选择你想深入了解的方向：</div>
          <div class="clarify-list">
            <button
              v-for="(opt, idx) in message.askResult.clarifications"
              :key="idx"
              type="button"
              class="clarify-btn"
              @click="emit('chooseClarification', opt)"
            >
              <span class="clarify-num">{{ idx + 1 }}</span>
              <span>{{ opt }}</span>
            </button>
          </div>
        </div>
      </template>

      <!-- ReAct / RAG 流式正文与澄清方向按钮 -->
      <template v-else>
        <AgentStreamDisplay
          :content="message.content"
          :thinking-trace="message.thinking_trace"
          :tool-calls="message.tool_calls"
          :streaming="streaming"
        />

        <div v-if="message.clarifications?.length" class="clarify-box">
          <div class="clarify-title">请选择你想深入了解的方向：</div>
          <div class="clarify-list">
            <button
              v-for="(opt, idx) in message.clarifications"
              :key="idx"
              type="button"
              class="clarify-btn"
              @click="emit('chooseClarification', opt)"
            >
              <span class="clarify-num">{{ idx + 1 }}</span>
              <span>{{ opt }}</span>
            </button>
          </div>
        </div>
      </template>

      <!-- 引用标签与图谱三元组标签、底部操作栏 -->
      <div v-if="message.citations?.length || message.graph_triples?.length" class="citation-chips">
        <t-tag
          v-for="(c, idx) in message.citations"
          :key="`cit-${idx}`"
          size="small"
          theme="primary"
          variant="light"
          class="citation-chip"
          @click="emit('openReferences')"
        >
          {{ c.filename || c.chunk_id }}<template v-if="c.page"> · P{{ c.page }}</template>
        </t-tag>
        <t-tag
          v-if="message.graph_triples?.length"
          size="small"
          theme="success"
          variant="light"
          class="citation-chip"
          @click="emit('openReferences')"
        >
          图谱关联 {{ message.graph_triples.length }} 条三元组
        </t-tag>
      </div>

      <div v-if="!streaming && message.content" class="bot-actions">
        <t-button size="small" variant="text" @click="copyText">
          <template #icon><t-icon name="copy" /></template>
          复制
        </t-button>
        <t-button v-if="refCount > 0" size="small" variant="text" theme="primary" @click="emit('openReferences')">
          <template #icon><t-icon name="book" /></template>
          查看 {{ refCount }} 条出处依据
        </t-button>
      </div>
    </div>
  </div>
</template>

<style scoped lang="less">
.bot-msg-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.bot-avatar {
  width: 30px;
  height: 30px;
  border-radius: 8px;
  background: var(--td-brand-color);
  color: #fff;
  font-size: 12px;
  font-weight: 700;
  display: grid;
  place-items: center;
  flex-shrink: 0;
  margin-top: 2px;
}
.bot-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ask-status-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.err-code, .warn-note {
  font-size: 12px;
  color: var(--td-text-color-secondary);
}
.clarify-box {
  padding: 12px;
  border-radius: var(--app-radius-lg);
  background: var(--td-bg-color-secondarycontainer);
  border: 1px solid var(--td-component-stroke);
}
.clarify-title {
  font-size: 12.5px;
  font-weight: 600;
  margin-bottom: 8px;
  color: var(--td-text-color-secondary);
}
.clarify-list {
  display: grid;
  gap: 6px;
}
.clarify-btn {
  display: flex;
  align-items: center;
  gap: 10px;
  text-align: left;
  padding: 8px 12px;
  border-radius: var(--app-radius-md);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-container);
  color: var(--td-text-color-primary);
  font-size: 13px;
  cursor: pointer;
  &:hover {
    border-color: var(--td-brand-color);
    background: var(--td-brand-color-light);
  }
}
.clarify-num {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--td-brand-color);
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  display: grid;
  place-items: center;
  flex-shrink: 0;
}
.citation-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.citation-chip {
  cursor: pointer;
}
.bot-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}
</style>
