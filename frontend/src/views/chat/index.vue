<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { MessagePlugin } from "tdesign-vue-next";

import { listChatMessages, updateChatSession } from "@/api/chat";
import { streamChatMessage } from "@/api/chat/streame";
import ChatHeader from "@/components/ChatHeader.vue";
import ChatReferencesDrawer from "@/components/ChatReferencesDrawer.vue";
import EmptyState from "@/components/EmptyState.vue";
import InputField from "@/components/Input-field.vue";
import { useKnowledgeStore } from "@/stores/knowledge";
import { useMenuStore } from "@/stores/menu";
import type { ChatCitation, ChatMessageItem, GraphTriple } from "@/types/api";
import { ApiError } from "@/utils/request";
import BotMsg from "@/views/chat/components/botmsg.vue";
import UserMsg from "@/views/chat/components/usermsg.vue";

const route = useRoute();
const kbStore = useKnowledgeStore();
const menuStore = useMenuStore();

const chatId = computed(() => String(route.params.chatid || ""));
const mode = computed<"rag" | "react">(() =>
  currentSession.value?.agent_mode === "react" ? "react" : "rag",
);

const messages = ref<ChatMessageItem[]>([]);
const input = ref("");
const loadingHistory = ref(false);
const streaming = ref(false);
const errorText = ref("");
const scrollBox = ref<HTMLElement | null>(null);
let streamController: AbortController | null = null;

const drawerOpen = ref(false);
const activeCitations = ref<ChatCitation[]>([]);
const activeGraphTriples = ref<GraphTriple[]>([]);

const currentSession = computed(() =>
  menuStore.sessions.find((s) => s.id === chatId.value) ?? null,
);

const selectedKbIds = ref<string[]>([]);

const linkedKbNames = computed(() =>
  selectedKbIds.value
    .map((id) => kbStore.bases.find((b) => b.id === id)?.name || id)
    .filter(Boolean),
);

const latestRefCount = computed(
  () => activeCitations.value.length + activeGraphTriples.value.length,
);

function scrollToBottom() {
  void nextTick(() => {
    if (scrollBox.value) {
      scrollBox.value.scrollTop = scrollBox.value.scrollHeight;
    }
  });
}

function openReferencesFor(msg: ChatMessageItem) {
  activeCitations.value = msg.citations ?? [];
  activeGraphTriples.value = msg.graph_triples ?? [];
  drawerOpen.value = true;
}

async function runChatTurn(text: string) {
  if (streaming.value) return;
  messages.value.push({ role: "user", content: text });
  const assistantMsg: ChatMessageItem = {
    role: "assistant",
    content: "",
    thinking_trace: "",
    tool_calls: [],
    citations: [],
    graph_triples: [],
  };
  messages.value.push(assistantMsg);
  const idx = messages.value.length - 1;

  streaming.value = true;
  errorText.value = "";
  streamController = new AbortController();
  scrollToBottom();

  try {
    await streamChatMessage(
      chatId.value,
      text,
      {
        onThinking: (delta) => {
          const prev = messages.value[idx].thinking_trace ?? "";
          messages.value[idx].thinking_trace = prev ? `${prev}\n${delta}` : delta;
          scrollToBottom();
        },
        onToolCall: (tc) => {
          messages.value[idx].tool_calls = [...(messages.value[idx].tool_calls ?? []), tc];
          scrollToBottom();
        },
        onToolResult: (tr) => {
          const list = [...(messages.value[idx].tool_calls ?? [])];
          const target =
            (tr.call_id ? list.find((item) => item.call_id === tr.call_id) : undefined) ??
            list.find(
              (item) => item.step === tr.step && item.tool === tr.tool && item.output === undefined,
            );
          if (target) target.output = tr.output;
          messages.value[idx].tool_calls = list;
        },
        onCitation: (cit) => {
          const current = messages.value[idx].citations ?? [];
          if (!current.some((item) => item.chunk_id === cit.chunk_id)) {
            messages.value[idx].citations = [...current, cit];
            activeCitations.value = messages.value[idx].citations ?? [];
          }
        },
        onClarification: (payload) => {
          messages.value[idx].clarifications = payload.options;
          scrollToBottom();
        },
        onToken: (delta) => {
          messages.value[idx].content += delta;
          scrollToBottom();
        },
        onError: (err) => {
          errorText.value = err.message;
        },
        onDone: (done) => {
          messages.value[idx].content = done.answer;
          messages.value[idx].status = done.status;
          messages.value[idx].thinking_trace = done.thinking_trace || null;
          messages.value[idx].tool_calls = done.tool_calls;
          messages.value[idx].citations = done.citations;
          messages.value[idx].graph_triples = done.graph_triples ?? [];
          if (done.clarifications?.length) {
            messages.value[idx].clarifications = done.clarifications;
          }
          activeCitations.value = done.citations;
          activeGraphTriples.value = done.graph_triples ?? [];
          scrollToBottom();
        },
      },
      streamController.signal,
    );
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      MessagePlugin.info("已停止生成");
    } else {
      errorText.value = err instanceof Error ? err.message : "流式对话失败";
    }
  } finally {
    streaming.value = false;
    streamController = null;
  }
}

async function handleSend() {
  const text = input.value.trim();
  if (!text || streaming.value) return;
  input.value = "";
  await runChatTurn(text);
}

function stopStream() {
  streamController?.abort();
}

async function handleKbUpdate(ids: string[]) {
  selectedKbIds.value = ids;
  if (chatId.value) {
    try {
      await updateChatSession(chatId.value, { knowledge_base_ids: ids });
    } catch {
      /* 忽略瞬时错误 */
    }
  }
}

async function hydrateSession() {
  streamController?.abort();
  errorText.value = "";
  activeCitations.value = [];
  activeGraphTriples.value = [];
  drawerOpen.value = false;

  const first = menuStore.consumeFirstSession();

  selectedKbIds.value =
    currentSession.value?.knowledge_base_ids ?? first?.kbIds ?? [];

  if (first?.query) {
    messages.value = [];
    await runChatTurn(first.query);
    return;
  }

  loadingHistory.value = true;
  try {
    messages.value = await listChatMessages(chatId.value);
    const lastBot = [...messages.value].reverse().find((m) => m.role === "assistant");
    if (lastBot?.citations?.length || lastBot?.graph_triples?.length) {
      activeCitations.value = lastBot.citations ?? [];
      activeGraphTriples.value = lastBot.graph_triples ?? [];
    }
    scrollToBottom();
  } catch (err) {
    errorText.value = err instanceof ApiError ? err.message : "加载历史消息失败";
  } finally {
    loadingHistory.value = false;
  }
}

watch(chatId, () => void hydrateSession());

onMounted(async () => {
  await Promise.all([kbStore.loadBases(), menuStore.sessions.length ? Promise.resolve() : menuStore.refreshSessions()]);
  await hydrateSession();
});

onBeforeUnmount(() => {
  streamController?.abort();
});
</script>

<template>
  <div class="chat-shell">
    <div class="chat-main">
      <ChatHeader
        :title="currentSession?.title || '知识库智能对话'"
        :mode="mode"
        :kb-names="linkedKbNames"
        :references-count="latestRefCount"
        :drawer-open="drawerOpen"
        @toggle-references="drawerOpen = !drawerOpen"
      />

      <div ref="scrollBox" class="chat-scroll-box">
        <div class="msg-list">
          <t-loading :loading="loadingHistory">
            <EmptyState
              v-if="messages.length === 0 && !streaming && !errorText"
              icon="chat"
              title="开始知识库问答"
              :description="
                mode === 'react'
                  ? '支持原生 Tool Calling 多步推理、知识图谱探索与相邻切片溯源'
                  : '支持多知识库 RAG + Graph 融合检索与流式引用溯源'
              "
            />

            <div v-for="(msg, i) in messages" :key="msg.id || i" class="msg-item">
              <UserMsg v-if="msg.role === 'user'" :content="msg.content" />
              <BotMsg
                v-else
                :message="msg"
                :streaming="streaming && i === messages.length - 1"
                @open-references="openReferencesFor(msg)"
                @choose-clarification="runChatTurn"
              />
            </div>

            <t-alert v-if="errorText" theme="error" :message="errorText" class="mt-12" />
          </t-loading>
        </div>
      </div>

      <div class="chat-composer-wrap">
        <div class="chat-composer-inner">
          <InputField
            v-model="input"
            :mode="mode"
            :kbs="kbStore.bases"
            :selected-kb-ids="selectedKbIds"
            :loading="streaming"
            :allow-mode-switch="false"
            @update:selectedKbIds="handleKbUpdate"
            @submit="handleSend"
            @stop="stopStream"
          />
        </div>
      </div>
    </div>

    <ChatReferencesDrawer
      :visible="drawerOpen"
      :citations="activeCitations"
      :graph-triples="activeGraphTriples"
      :ask-result="null"
      @close="drawerOpen = false"
    />
  </div>
</template>

<style scoped lang="less">
.chat-shell {
  display: flex;
  width: 100%;
  height: 100dvh;
  overflow: hidden;
  background: var(--td-bg-color-page);
}
.chat-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  height: 100%;
  background: transparent;
}
.chat-scroll-box {
  flex: 1;
  overflow-y: auto;
  padding: 24px 28px 16px;
}
.msg-list {
  width: min(820px, 100%);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 24px;
}
.mt-12 {
  margin-top: 12px;
}
.chat-composer-wrap {
  padding: 10px 28px 20px;
  background: linear-gradient(to bottom, transparent, var(--rh-paper) 34%);
}
.chat-composer-inner {
  width: min(820px, 100%);
  margin: 0 auto;
}
</style>
