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
const mode = ref<"rag" | "react">(settingsStore.chatMode);
const selectedKbIds = ref<string[]>([...settingsStore.selectedKnowledgeBases]);
const creating = ref(false);

const samplePrompts = [
  "总结当前知识库中核心流程、关键限制条件与异常处理规则。",
  "对比不同文档之间关于同一个主题或条款的差异，并标注出处页码。",
  "列出与某个关键概念直接相关的实体关系和原文依据。",
];

const routeKbId = computed(() =>
  typeof route.params.kbId === "string" && route.params.kbId ? route.params.kbId : "",
);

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

  creating.value = true;
  try {
    const title = text.length > 24 ? `${text.slice(0, 24)}…` : text;
    const session = await createChatSession({
      title,
      knowledge_base_ids: selectedKbIds.value,
      agent_mode: mode.value,
    });
    menuStore.prependSession(session);
    menuStore.startFirstSession({
      query: text,
      mode: mode.value,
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
  } else if (selectedKbIds.value.length === 0 && kbStore.bases.length > 0) {
    selectedKbIds.value = [kbStore.bases[0].id];
  }
});
</script>

<template>
  <div class="creat-chat-page">
    <div class="orbit-backdrop" aria-hidden="true">
      <svg class="bg-orbit is-cw" viewBox="0 0 420 420" fill="none">
        <circle cx="210" cy="210" r="198" stroke="currentColor" stroke-width="0.9" stroke-dasharray="3 8" />
        <circle cx="210" cy="210" r="144" stroke="currentColor" stroke-width="0.8" stroke-dasharray="16 10" />
        <rect x="351" y="207" width="6" height="6" fill="var(--rh-orange)" />
      </svg>
    </div>

    <div class="creat-chat-center">
      <header class="hero">
        <div class="hero-meta">
          <span class="rh-kicker">QUERY TERMINAL</span>
          <span class="rh-mono hero-path">SESSION / NEW</span>
        </div>
        <h1 class="rh-aperture-title">{{ t("chat.newChatTitle") }}</h1>
        <p>{{ t("chat.newChatSubtitle") }}</p>
      </header>

      <InputField
        v-model="query"
        v-model:mode="mode"
        v-model:selectedKbIds="selectedKbIds"
        :kbs="kbStore.bases"
        :loading="creating"
        :allow-mode-switch="true"
        @submit="startChat"
      />

      <div class="samples">
        <div class="samples-label">常用提问方向</div>
        <ul class="samples-list">
          <li
            v-for="(s, idx) in samplePrompts"
            :key="s"
            class="sample-li"
            :style="{ animationDelay: `${idx * 45}ms` }"
          >
            <button type="button" class="sample-row" @click="query = s">
              <span class="sample-idx rh-mono tabular-nums">{{ String(idx + 1).padStart(2, "0") }}</span>
              <span class="sample-text">{{ s }}</span>
              <t-icon name="chevron-right" size="15px" class="sample-arrow" />
            </button>
          </li>
        </ul>
      </div>
    </div>
  </div>
</template>

<style scoped lang="less">
.creat-chat-page {
  position: relative;
  isolation: isolate;
  overflow: hidden;
  min-height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 40px 28px;
}
.orbit-backdrop {
  position: absolute;
  inset: 0;
  z-index: -1;
  pointer-events: none;
  overflow: hidden;
}
.bg-orbit {
  position: absolute;
  right: -120px;
  top: 10%;
  width: clamp(260px, 28vw, 400px);
  height: auto;
  color: var(--rh-ink);
  opacity: 0.14;
  animation: rh-orbit-cw 64s linear infinite;
}
.creat-chat-center {
  width: min(760px, 100%);
  display: flex;
  flex-direction: column;
  gap: 24px;
}
.hero {
  text-align: left;
}
.hero-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
.hero-path {
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.1em;
  color: var(--rh-mute);
}
.hero h1 {
  margin: 0 0 8px;
  font-family: var(--app-font-display);
  font-size: clamp(26px, 3vw, 38px);
  font-weight: 800;
  letter-spacing: -0.035em;
  color: var(--rh-ink);
}
.hero p {
  margin: 0;
  font-size: 14px;
  line-height: 1.6;
  color: var(--rh-ink-soft);
}
.samples-label {
  font-size: 12px;
  font-weight: 700;
  color: var(--rh-ink-soft);
  margin-bottom: 8px;
}
.samples-list {
  list-style: none;
  margin: 0;
  padding: 0;
  border-top: 1px solid var(--rh-ink);
}
.sample-li {
  border-bottom: 1px solid var(--rh-hairline);
  background: var(--rh-card);
  animation: rh-row-enter 0.3s var(--ease-settle) both;
}
.sample-row {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 13px 12px;
  border: 0;
  background: transparent;
  color: var(--rh-ink-soft);
  font-family: inherit;
  font-size: 13.5px;
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
  transition: background-color 150ms var(--ease-settle), color 150ms var(--ease-settle);

  &:hover {
    background: var(--td-bg-color-container-hover);
    color: var(--rh-ink);
    .sample-idx {
      background: var(--rh-ink);
      color: var(--rh-accent);
    }
    .sample-text {
      transform: translateX(3px);
    }
    .sample-arrow {
      color: var(--rh-ink);
      transform: translateX(3px);
    }
  }
}
:root[theme-mode="dark"] .sample-row:hover .sample-idx {
  background: var(--rh-orange);
  color: #111214;
}
.sample-idx {
  width: 26px;
  height: 24px;
  background: var(--rh-tab);
  color: var(--rh-mute);
  font-size: 10.5px;
  font-weight: 700;
  display: grid;
  place-items: center;
  flex-shrink: 0;
  transition: background-color 150ms var(--ease-settle), color 150ms var(--ease-settle);
}
.sample-text {
  flex: 1;
  min-width: 0;
  transition: transform 160ms var(--ease-settle);
}
.sample-arrow {
  color: var(--rh-mute);
  flex-shrink: 0;
  transition: transform 160ms var(--ease-settle), color 150ms var(--ease-settle);
}
</style>
