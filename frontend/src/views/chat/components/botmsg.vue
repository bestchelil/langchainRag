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
  generated: { label: "已生成", kind: "success" as const },
  retrieval_only: { label: "仅检索结果", kind: "warning" as const },
  clarification: { label: "需要澄清", kind: "warning" as const },
  failed: { label: "生成失败", kind: "danger" as const },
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
    <div class="bot-avatar" aria-hidden="true">
      <svg viewBox="0 0 24 24" width="15" height="15" fill="none">
        <path d="M5 7.5L12 4l7 3.5-7 3.5L5 7.5Z" stroke="currentColor" stroke-width="2" stroke-linejoin="round" />
        <path d="M5 12l7 3.5 7-3.5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
        <path d="M5 16.5L12 20l7-3.5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </div>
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
  background: var(--rh-ink);
  color: var(--rh-lime);
  display: grid;
  place-items: center;
  flex-shrink: 0;
  margin-top: 2px;
}
:root[theme-mode="dark"] .bot-avatar {
  background: var(--rh-orange);
  color: #111214;
}
.bot-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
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
  background: var(--rh-card);
  border: 1px solid var(--rh-hairline-strong);
}
.clarify-title {
  font-size: 12.5px;
  font-weight: 700;
  margin-bottom: 8px;
  color: var(--rh-ink);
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
  border: 1px solid var(--rh-hairline);
  background: var(--rh-paper);
  color: var(--rh-ink);
  font-family: inherit;
  font-size: 13px;
  cursor: pointer;
  transition: border-color 140ms var(--ease-settle), background-color 140ms var(--ease-settle);
  &:hover {
    border-color: var(--rh-ink);
    background: var(--rh-accent-soft);
    .clarify-num {
      background: var(--rh-orange);
      color: #111214;
    }
  }
}
.clarify-num {
  width: 20px;
  height: 20px;
  background: var(--rh-ink);
  color: var(--rh-lime);
  font-family: var(--app-font-family-mono);
  font-size: 10px;
  font-weight: 700;
  display: grid;
  place-items: center;
  flex-shrink: 0;
  transition: background-color 140ms var(--ease-settle), color 140ms var(--ease-settle);
}
:root[theme-mode="dark"] .clarify-num {
  background: var(--rh-orange);
  color: #111214;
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
