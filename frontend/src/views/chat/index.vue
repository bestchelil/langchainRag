<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { MessagePlugin } from "tdesign-vue-next";

import { askQuestion } from "@/api/ask";
import { listChatMessages, updateChatSession } from "@/api/chat";
import { streamChatMessage } from "@/api/chat/streame";
import ChatHeader from "@/components/ChatHeader.vue";
import ChatReferencesDrawer from "@/components/ChatReferencesDrawer.vue";
import EmptyState from "@/components/EmptyState.vue";
import InputField from "@/components/Input-field.vue";
import { useKnowledgeStore } from "@/stores/knowledge";
import { useMenuStore } from "@/stores/menu";
import { useSettingsStore } from "@/stores/settings";
import type { AskResponse, ChatCitation, ChatMessageItem } from "@/types/api";
import { ApiError } from "@/utils/request";
import BotMsg from "@/views/chat/components/botmsg.vue";
import UserMsg from "@/views/chat/components/usermsg.vue";

const route = useRoute();
const kbStore = useKnowledgeStore();
const menuStore = useMenuStore();
const settingsStore = useSettingsStore();

const chatId = computed(() => String(route.params.chatid || ""));
const isAskMode = computed(() => chatId.value === "ask");
const mode = computed<"react" | "ask">(() => (isAskMode.value ? "ask" : "react"));

const messages = ref<ChatMessageItem[]>([]);
const input = ref("");
const loadingHistory = ref(false);
const streaming = ref(false);
const errorText = ref("");
const scrollBox = ref<HTMLElement | null>(null);
let streamController: AbortController | null = null;
let lastAskQuestion = "";

// 引用抽屉状态
const drawerOpen = ref(false);
const activeCitations = ref<ChatCitation[]>([]);
const activeAskResult = ref<AskResponse | null>(null);

const currentSession = computed(() =>
  menuStore.sessions.find((s) => s.id === chatId.value) ?? null,
);

const selectedKbIds = ref<string[]>([]);

const linkedKbNames = computed(() =>
  selectedKbIds.value
    .map((id) => kbStore.bases.find((b) => b.id === id)?.name || id)
    .filter(Boolean),
);

const latestRefCount = computed(() => {
  if (activeAskResult.value) {
    return (activeAskResult.value.sources?.length ?? 0) + (activeAskResult.value.context_blocks?.length ?? 0);
  }
  return activeCitations.value.length;
});

function scrollToBottom() {
  void nextTick(() => {
    if (scrollBox.value) {
      scrollBox.value.scrollTop = scrollBox.value.scrollHeight;
    }
  });
}

function openReferencesFor(msg: ChatMessageItem) {
  if (msg.askResult) {
    activeAskResult.value = msg.askResult;
    activeCitations.value = [];
  } else {
    activeAskResult.value = null;
    activeCitations.value = msg.citations ?? [];
  }
  drawerOpen.value = true;
}

async function runAskTurn(question: string, isRetry = false) {
  if (streaming.value) return;
  if (Array.from(question).length > 2000) {
    errorText.value = "问题不能超过 2000 个字符";
    return;
  }
  lastAskQuestion = question;
  if (!isRetry) {
    messages.value.push({ role: "user", content: question });
  }
  streaming.value = true;
  errorText.value = "";
  scrollToBottom();
  try {
    const res = await askQuestion({ question, top_k: settingsStore.askTopK });
    const rawAnswer =
      typeof res.answer === "string" && res.answer.trim()
        ? res.answer
        : "（响应中缺少 answer 字段或为空）";
    const answer =
      res.status === "clarification" && res.clarifications?.length
        ? rawAnswer.split("\n")[0]
        : rawAnswer;
    const botMsg: ChatMessageItem = {
      role: "assistant",
      content: answer,
      askResult: res,
    };
    messages.value.push(botMsg);
    activeAskResult.value = res;
    activeCitations.value = [];
    scrollToBottom();
  } catch (err) {
    errorText.value = err instanceof ApiError ? err.message : "问答失败，请稍后重试";
  } finally {
    streaming.value = false;
  }
}

async function runReactTurn(text: string) {
  if (streaming.value) return;
  messages.value.push({ role: "user", content: text });
  const assistantMsg: ChatMessageItem = {
    role: "assistant",
    content: "",
    thinking_trace: "",
    tool_calls: [],
    citations: [],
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
          const target = list.find((item) => item.step === tr.step && item.tool === tr.tool);
          if (target) target.output = tr.output;
          messages.value[idx].tool_calls = list;
        },
        onCitation: (cit) => {
          messages.value[idx].citations = [...(messages.value[idx].citations ?? []), cit];
          activeCitations.value = messages.value[idx].citations ?? [];
        },
        onToken: (delta) => {
          messages.value[idx].content += delta;
          scrollToBottom();
        },
        onDone: (done) => {
          messages.value[idx].content = done.answer;
          messages.value[idx].thinking_trace = done.thinking_trace || null;
          messages.value[idx].tool_calls = done.tool_calls;
          messages.value[idx].citations = done.citations;
          activeCitations.value = done.citations;
          activeAskResult.value = null;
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
  if (isAskMode.value) {
    await runAskTurn(text);
  } else {
    await runReactTurn(text);
  }
}

function stopStream() {
  streamController?.abort();
}

async function handleKbUpdate(ids: string[]) {
  selectedKbIds.value = ids;
  if (!isAskMode.value && chatId.value) {
    try {
      await updateChatSession(chatId.value, { knowledge_base_ids: ids });
    } catch {
      /* ignore transient */
    }
  }
}

function clearAsk() {
  messages.value = [];
  errorText.value = "";
  activeAskResult.value = null;
  drawerOpen.value = false;
}

async function hydrateSession() {
  streamController?.abort();
  errorText.value = "";
  activeCitations.value = [];
  activeAskResult.value = null;
  drawerOpen.value = false;

  const first = menuStore.consumeFirstSession();

  if (isAskMode.value) {
    messages.value = [];
    selectedKbIds.value = [];
    if (first?.query) {
      await runAskTurn(first.query);
    }
    return;
  }

  selectedKbIds.value =
    currentSession.value?.knowledge_base_ids ?? first?.kbIds ?? [];

  if (first?.query) {
    messages.value = [];
    await runReactTurn(first.query);
    return;
  }

  loadingHistory.value = true;
  try {
    messages.value = await listChatMessages(chatId.value);
    const lastBot = [...messages.value].reverse().find((m) => m.role === "assistant");
    if (lastBot?.citations?.length) {
      activeCitations.value = lastBot.citations;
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
        :title="isAskMode ? '快速检索问答 (/api/ask)' : (currentSession?.title || 'ReAct 智能对话')"
        :mode="mode"
        :kb-names="linkedKbNames"
        :references-count="latestRefCount"
        :drawer-open="drawerOpen"
        @toggle-references="drawerOpen = !drawerOpen"
        @clear-ask="clearAsk"
      />

      <div ref="scrollBox" class="chat-scroll-box">
        <div class="msg-list">
          <t-loading :loading="loadingHistory">
            <EmptyState
              v-if="messages.length === 0 && !streaming && !errorText"
              icon="chat"
              :title="isAskMode ? '双路召回检索问答' : '开始 ReAct 推理对话'"
              :description="isAskMode ? '向量 + BM25 融合召回 → 父块展开 → LLM 生成带出处回答（支持澄清门控）' : '支持多步思考链 (Thinking)、知识库与图谱工具调用，以及流式引用标注'"
            />

            <div v-for="(msg, i) in messages" :key="msg.id || i" class="msg-item">
              <UserMsg v-if="msg.role === 'user'" :content="msg.content" />
              <BotMsg
                v-else
                :message="msg"
                :streaming="streaming && i === messages.length - 1"
                @open-references="openReferencesFor(msg)"
                @choose-clarification="(opt) => runAskTurn(opt)"
              />
            </div>

            <t-alert v-if="errorText" theme="error" :message="errorText" class="mt-12">
              <template v-if="isAskMode && lastAskQuestion" #operation>
                <t-button size="small" variant="text" @click="runAskTurn(lastAskQuestion, true)">重试</t-button>
              </template>
            </t-alert>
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
      :ask-result="activeAskResult"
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
  background: var(--td-bg-color-container);
}
.chat-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  height: 100%;
}
.chat-scroll-box {
  flex: 1;
  overflow-y: auto;
  padding: 20px 24px;
}
.msg-list {
  width: min(840px, 100%);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 20px;
}
.mt-12 {
  margin-top: 12px;
}
.chat-composer-wrap {
  padding: 10px 24px 18px;
  background: var(--td-bg-color-container);
}
.chat-composer-inner {
  width: min(840px, 100%);
  margin: 0 auto;
}
</style>
