<script setup lang="ts">
import { onMounted, ref } from "vue";
import {
  createChatSession,
  listChatMessages,
  listChatSessions,
  listKnowledgeBases,
  streamChatMessage,
  type ChatMessage,
  type ChatSession,
} from "@/modules/chat/api";

function formatErr(err: unknown): string {
  return err instanceof Error ? err.message : "请求失败";
}

const kbs = ref<{ id: string; name: string }[]>([]);
const selectedKbIds = ref<string[]>([]);
const sessions = ref<ChatSession[]>([]);
const activeSessionId = ref("");
const messages = ref<ChatMessage[]>([]);
const input = ref("");
const streaming = ref(false);
const errorText = ref("");

async function loadInitial() {
  try {
    const [kbList, sessList] = await Promise.all([listKnowledgeBases(), listChatSessions()]);
    kbs.value = kbList;
    sessions.value = sessList;
    if (kbList.length > 0 && selectedKbIds.value.length === 0) {
      selectedKbIds.value = [kbList[0].id];
    }
    if (sessList.length > 0) {
      await selectSession(sessList[0].id);
    }
  } catch (err) {
    errorText.value = formatErr(err);
  }
}

async function selectSession(sessionId: string) {
  activeSessionId.value = sessionId;
  errorText.value = "";
  try {
    messages.value = await listChatMessages(sessionId);
  } catch (err) {
    errorText.value = formatErr(err);
  }
}

async function handleCreateSession() {
  errorText.value = "";
  try {
    const created = await createChatSession("ReAct 智能对话", selectedKbIds.value);
    sessions.value = [created, ...sessions.value];
    activeSessionId.value = created.id;
    messages.value = [];
  } catch (err) {
    errorText.value = formatErr(err);
  }
}

async function handleSend() {
  const text = input.value.trim();
  if (!text || streaming.value) return;
  if (!activeSessionId.value) {
    await handleCreateSession();
    if (!activeSessionId.value) return;
  }

  input.value = "";
  errorText.value = "";
  messages.value.push({ role: "user", content: text });
  const assistantMsg: ChatMessage = {
    role: "assistant",
    content: "",
    thinking_trace: "",
    tool_calls: [],
    citations: [],
  };
  messages.value.push(assistantMsg);
  const idx = messages.value.length - 1;
  streaming.value = true;

  try {
    await streamChatMessage(activeSessionId.value, text, {
      onThinking: (delta) => {
        const prev = messages.value[idx].thinking_trace ?? "";
        messages.value[idx].thinking_trace = prev ? `${prev}\n${delta}` : delta;
      },
      onToolCall: (tc) => {
        messages.value[idx].tool_calls = [...(messages.value[idx].tool_calls ?? []), tc];
      },
      onCitation: (cit) => {
        messages.value[idx].citations = [...(messages.value[idx].citations ?? []), cit];
      },
      onToken: (delta) => {
        messages.value[idx].content += delta;
      },
      onDone: (done) => {
        messages.value[idx].content = done.answer;
        messages.value[idx].thinking_trace = done.thinking_trace || null;
        messages.value[idx].tool_calls = done.tool_calls;
        messages.value[idx].citations = done.citations;
      },
    });
  } catch (err) {
    errorText.value = formatErr(err);
  } finally {
    streaming.value = false;
  }
}

onMounted(() => {
  void loadInitial();
});
</script>

<template>
  <div class="chat-layout">
    <aside class="chat-sidebar">
      <div class="sidebar-section">
        <h3>关联知识库</h3>
        <div v-if="kbs.length === 0" class="muted">暂无可用知识库</div>
        <label v-for="kb in kbs" :key="kb.id" class="kb-check">
          <input v-model="selectedKbIds" type="checkbox" :value="kb.id" />
          <span>{{ kb.name }}</span>
        </label>
        <button class="btn-primary" type="button" @click="handleCreateSession">+ 新建 ReAct 对话</button>
      </div>
      <div class="sidebar-section">
        <h3>历史会话</h3>
        <button
          v-for="s in sessions"
          :key="s.id"
          type="button"
          class="session-item"
          :class="{ active: s.id === activeSessionId }"
          @click="selectSession(s.id)"
        >
          {{ s.title }}
        </button>
      </div>
    </aside>

    <section class="chat-main">
      <div v-if="errorText" class="error-banner">{{ errorText }}</div>
      <div class="messages-box">
        <div v-if="messages.length === 0" class="empty-hint">选择知识库并输入问题，支持 Thinking 推理与工具调用追踪。</div>
        <article v-for="(msg, i) in messages" :key="i" class="msg-card" :class="msg.role">
          <div class="msg-role">{{ msg.role === "user" ? "提问" : "Agent 回答" }}</div>
          <details v-if="msg.thinking_trace" class="thinking-box" open>
            <summary>推理过程 (Thinking)</summary>
            <pre>{{ msg.thinking_trace }}</pre>
          </details>
          <div v-if="msg.tool_calls && msg.tool_calls.length > 0" class="tool-pills">
            <span v-for="(tc, ti) in msg.tool_calls" :key="ti" class="tool-pill">
              Step {{ tc.step }} · {{ tc.tool }}
            </span>
          </div>
          <div class="msg-content">{{ msg.content }}</div>
          <div v-if="msg.citations && msg.citations.length > 0" class="citations-box">
            <span v-for="(c, ci) in msg.citations" :key="ci" class="citation-chip">
              {{ c.filename || c.chunk_id }}<template v-if="c.page"> · 第{{ c.page }}页</template>
            </span>
          </div>
        </article>
      </div>
      <form class="chat-input-bar" @submit.prevent="handleSend">
        <input v-model="input" type="text" placeholder="输入多跳问题或知识库检索指令..." :disabled="streaming" />
        <button class="btn-primary" type="submit" :disabled="streaming || !input.trim()">
          {{ streaming ? "推理中..." : "发送" }}
        </button>
      </form>
    </section>
  </div>
</template>

<style scoped>
.chat-layout { display: grid; grid-template-columns: 260px 1fr; gap: 16px; height: calc(100vh - 120px); }
.chat-sidebar { border: 1px solid var(--border, #e2e8f0); border-radius: 8px; padding: 12px; overflow-y: auto; display: flex; flex-direction: column; gap: 16px; }
.sidebar-section h3 { margin: 0 0 8px; font-size: 13px; color: #64748b; }
.kb-check { display: flex; align-items: center; gap: 6px; font-size: 13px; margin-bottom: 6px; }
.session-item { display: block; width: 100%; text-align: left; padding: 8px; border: none; background: transparent; border-radius: 6px; cursor: pointer; font-size: 13px; }
.session-item.active { background: #e0f2fe; color: #0369a1; font-weight: 600; }
.chat-main { display: flex; flex-direction: column; border: 1px solid var(--border, #e2e8f0); border-radius: 8px; padding: 12px; overflow: hidden; }
.messages-box { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 12px; padding-bottom: 12px; }
.msg-card { padding: 10px 12px; border-radius: 8px; background: #f8fafc; }
.msg-card.user { background: #eff6ff; }
.msg-role { font-size: 12px; font-weight: 600; color: #475569; margin-bottom: 6px; }
.thinking-box { background: #fefce8; border: 1px solid #fef08a; border-radius: 6px; padding: 6px 10px; margin-bottom: 8px; font-size: 12px; }
.thinking-box pre { margin: 6px 0 0; white-space: pre-wrap; font-family: inherit; }
.tool-pills { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.tool-pill { background: #e2e8f0; color: #334155; font-size: 11px; padding: 2px 8px; border-radius: 999px; }
.msg-content { white-space: pre-wrap; line-height: 1.6; font-size: 14px; }
.citations-box { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.citation-chip { background: #dcfce7; color: #166534; font-size: 11px; padding: 2px 8px; border-radius: 4px; }
.chat-input-bar { display: flex; gap: 8px; padding-top: 10px; border-top: 1px solid #e2e8f0; }
.chat-input-bar input { flex: 1; padding: 8px 12px; border: 1px solid #cbd5e1; border-radius: 6px; }
.btn-primary { padding: 8px 14px; background: #0284c7; color: #fff; border: none; border-radius: 6px; cursor: pointer; }
.error-banner { background: #fee2e2; color: #991b1b; padding: 8px 12px; border-radius: 6px; margin-bottom: 8px; font-size: 13px; }
.muted, .empty-hint { color: #94a3b8; font-size: 13px; }
</style>
