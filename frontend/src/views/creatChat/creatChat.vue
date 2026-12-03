<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import { MessagePlugin } from "tdesign-vue-next";

import { createChatSession } from "@/api/chat";
import InputField from "@/components/Input-field.vue";
import { useKnowledgeStore } from "@/stores/knowledge";
import { useMenuStore } from "@/stores/menu";
import { useSettingsStore } from "@/stores/settings";
import { ApiError } from "@/utils/request";

const route = useRoute();
const router = useRouter();
const { t } = useI18n();
const kbStore = useKnowledgeStore();
const menuStore = useMenuStore();
const settingsStore = useSettingsStore();

const query = ref("");
const mode = ref<"react" | "ask">(settingsStore.chatMode);
const selectedKbIds = ref<string[]>([...settingsStore.selectedKnowledgeBases]);
const creating = ref(false);

const samplePrompts = [
  "粤港澳大湾区数据特区到 2027 年底要打造多少个数据跨境重点场景？",
  "ESP32-S3 的 GPIO48 与外设引脚是如何分配的？",
  "请对比知识库中各个模块的配置要求与异常兜底策略。",
];

const routeKbId = computed(() =>
  typeof route.params.kbId === "string" && route.params.kbId ? route.params.kbId : "",
);

watch(mode, (val) => {
  settingsStore.chatMode = val;
});
watch(
  selectedKbIds,
  (val) => {
    settingsStore.selectedKnowledgeBases = [...val];
  },
  { deep: true },
);

async function startChat() {
  const text = query.value.trim();
  if (!text || creating.value) return;

  if (mode.value === "ask") {
    menuStore.startFirstSession({ query: text, mode: "ask", kbIds: [] });
    void router.push("/platform/chat/ask");
    return;
  }

  creating.value = true;
  try {
    const title = text.length > 24 ? `${text.slice(0, 24)}…` : text;
    const session = await createChatSession({
      title,
      knowledge_base_ids: selectedKbIds.value,
      agent_mode: "react",
    });
    menuStore.prependSession(session);
    menuStore.startFirstSession({
      query: text,
      mode: "react",
      kbIds: selectedKbIds.value,
    });
    void router.push(`/platform/chat/${encodeURIComponent(session.id)}`);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "创建对话失败");
  } finally {
    creating.value = false;
  }
}

onMounted(async () => {
  await kbStore.loadBases();
  if (routeKbId.value) {
    selectedKbIds.value = [routeKbId.value];
    mode.value = "react";
  } else if (selectedKbIds.value.length === 0 && kbStore.bases.length > 0) {
    selectedKbIds.value = [kbStore.bases[0].id];
  }
});
</script>

<template>
  <div class="creat-chat-page">
    <div class="creat-chat-center">
      <div class="hero">
        <div class="hero-badge">WeKnora RAG + ReAct Agent</div>
        <h1>{{ t("chat.newChatTitle") }}</h1>
        <p>{{ t("chat.newChatSubtitle") }}</p>
      </div>

      <InputField
        v-model="query"
        v-model:mode="mode"
        v-model:selectedKbIds="selectedKbIds"
        :kbs="kbStore.bases"
        :loading="creating"
        @submit="startChat"
      />

      <div class="samples">
        <div class="samples-label">试试示例提问</div>
        <div class="samples-grid">
          <button
            v-for="s in samplePrompts"
            :key="s"
            type="button"
            class="sample-card"
            @click="query = s"
          >
            {{ s }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped lang="less">
.creat-chat-page {
  min-height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px 24px;
  background: var(--td-bg-color-container);
}
.creat-chat-center {
  width: min(780px, 100%);
  display: flex;
  flex-direction: column;
  gap: 24px;
}
.hero {
  text-align: center;
  h1 {
    margin: 10px 0 8px;
    font-size: 26px;
    font-weight: 700;
    color: var(--td-text-color-primary);
  }
  p {
    margin: 0;
    font-size: 13.5px;
    color: var(--td-text-color-secondary);
  }
}
.hero-badge {
  display: inline-block;
  padding: 3px 12px;
  border-radius: 999px;
  background: var(--td-brand-color-light);
  color: var(--td-brand-color);
  font-size: 12px;
  font-weight: 600;
}
.samples-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--td-text-color-placeholder);
  margin-bottom: 10px;
}
.samples-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}
.sample-card {
  text-align: left;
  padding: 12px 14px;
  border-radius: var(--app-radius-lg);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
  color: var(--td-text-color-secondary);
  font-size: 12.5px;
  line-height: 1.5;
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease;
  &:hover {
    border-color: var(--td-brand-color);
    color: var(--td-text-color-primary);
  }
}
</style>
