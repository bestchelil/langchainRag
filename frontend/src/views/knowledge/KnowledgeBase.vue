<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";

import { getKnowledgeBaseDetail } from "@/api/knowledge-base";
import { DEFAULT_LEGACY_KB_ID, useKnowledgeStore } from "@/stores/knowledge";
import type { KnowledgeBaseDetail } from "@/types/api";
import ChunkRetrievalView from "@/views/knowledge/components/ChunkRetrievalView.vue";
import DocumentListView from "@/views/knowledge/components/DocumentListView.vue";
import GraphExplorerView from "@/views/knowledge/components/GraphExplorerView.vue";
import LegacyChunksPanel from "@/views/knowledge/components/LegacyChunksPanel.vue";
import LegacyDocumentsPanel from "@/views/knowledge/components/LegacyDocumentsPanel.vue";
import DataSourceSettings from "@/views/knowledge/settings/DataSourceSettings.vue";
import KBShareSettings from "@/views/knowledge/settings/KBShareSettings.vue";
import WikiBrowser from "@/views/knowledge/wiki/WikiBrowser.vue";

const route = useRoute();
const router = useRouter();
const { t } = useI18n();
const kbStore = useKnowledgeStore();

const kbId = computed(() => String(route.params.kbId || DEFAULT_LEGACY_KB_ID));
const isLegacy = computed(() => kbId.value === DEFAULT_LEGACY_KB_ID);

const activeTab = ref<string>(String(route.query.tab || "documents"));
const inspectSourceId = ref<string>("");
const kbDetail = ref<KnowledgeBaseDetail | null>(null);

const kbTitle = computed(() => {
  if (isLegacy.value) return t("knowledge.defaultLegacyName");
  return kbDetail.value?.name || kbStore.bases.find((b) => b.id === kbId.value)?.name || kbId.value;
});

function switchTab(tab: string) {
  activeTab.value = tab;
  void router.replace({ query: { ...route.query, tab } });
}

function handleSwitchKb(nextId: string) {
  void router.push({ path: `/platform/knowledge-bases/${encodeURIComponent(nextId)}`, query: { tab: "documents" } });
}

function handleInspectSource(sourceId: string) {
  inspectSourceId.value = sourceId;
  switchTab("chunks");
}

async function loadKbDetail() {
  if (isLegacy.value) {
    kbDetail.value = null;
    return;
  }
  try {
    kbDetail.value = await getKnowledgeBaseDetail(kbId.value);
  } catch {
    kbDetail.value = null;
  }
}

watch(
  () => route.query.tab,
  (tab) => {
    if (typeof tab === "string" && tab) activeTab.value = tab;
  },
);

watch(kbId, () => {
  inspectSourceId.value = "";
  void loadKbDetail();
});

onMounted(() => {
  void kbStore.loadBases();
  void loadKbDetail();
});
</script>

<template>
  <div class="kb-detail-page">
    <!-- 顶部面包屑与切换（对齐 WeKnora KnowledgeBase.vue） -->
    <header class="kb-header">
      <div class="kb-header-left">
        <t-button variant="text" size="small" @click="router.push('/platform/knowledge-bases')">
          <template #icon><t-icon name="chevron-left" /></template>
          {{ t("knowledge.title") }}
        </t-button>
        <span class="sep">/</span>
        <t-select
          :value="kbId"
          size="small"
          class="kb-switcher"
          @change="(v: string) => handleSwitchKb(v)"
        >
          <t-option :value="DEFAULT_LEGACY_KB_ID" :label="t('knowledge.defaultLegacyName')" />
          <t-option v-for="b in kbStore.bases" :key="b.id" :value="b.id" :label="b.name" />
        </t-select>
      </div>

      <div class="kb-header-actions">
        <t-button
          theme="primary"
          size="small"
          @click="isLegacy ? router.push('/platform/chat/ask') : router.push(`/platform/knowledge-bases/${encodeURIComponent(kbId)}/creatChat`)"
        >
          <template #icon><t-icon name="chat" /></template>
          {{ isLegacy ? "进入问答检索" : "基于此库发起对话" }}
        </t-button>
      </div>
    </header>

    <div class="kb-title-strip">
      <h1>{{ kbTitle }}</h1>
      <p v-if="isLegacy">{{ t("knowledge.defaultLegacyDesc") }}</p>
      <p v-else-if="kbDetail?.description">{{ kbDetail.description }}</p>
    </div>

    <!-- 选项卡 -->
    <div class="kb-tabs-wrap">
      <t-tabs v-if="isLegacy" :value="activeTab" @change="(v: string | number) => switchTab(String(v))">
        <t-tab-panel value="documents" label="文档管理">
          <div class="tab-body"><LegacyDocumentsPanel /></div>
        </t-tab-panel>
        <t-tab-panel value="chunks" label="分块看板">
          <div class="tab-body"><LegacyChunksPanel /></div>
        </t-tab-panel>
      </t-tabs>

      <t-tabs v-else :value="activeTab" @change="(v: string | number) => switchTab(String(v))">
        <t-tab-panel value="documents" :label="t('knowledge.tabs.documents')">
          <div class="tab-body">
            <DocumentListView
              :key="kbId"
              :kb-id="kbId"
              @inspect-source="handleInspectSource"
              @wiki-updated="switchTab('wiki')"
            />
          </div>
        </t-tab-panel>
        <t-tab-panel value="chunks" :label="t('knowledge.tabs.chunks')">
          <div class="tab-body">
            <ChunkRetrievalView :key="kbId" :kb-id="kbId" :initial-source-id="inspectSourceId" />
          </div>
        </t-tab-panel>
        <t-tab-panel value="wiki" :label="t('knowledge.tabs.wiki')">
          <div class="tab-body"><WikiBrowser :key="kbId" :kb-id="kbId" /></div>
        </t-tab-panel>
        <t-tab-panel value="graph" :label="t('knowledge.tabs.graph')">
          <div class="tab-body"><GraphExplorerView :key="kbId" :kb-id="kbId" /></div>
        </t-tab-panel>
        <t-tab-panel value="connectors" :label="t('knowledge.tabs.connectors')">
          <div class="tab-body"><DataSourceSettings :key="kbId" :kb-id="kbId" /></div>
        </t-tab-panel>
        <t-tab-panel value="settings" :label="t('knowledge.tabs.settings')">
          <div class="tab-body">
            <KBShareSettings :key="kbId" :kb-id="kbId" @updated="() => { kbStore.loadBases(true); loadKbDetail(); }" />
          </div>
        </t-tab-panel>
      </t-tabs>
    </div>
  </div>
</template>

<style scoped lang="less">
.kb-detail-page {
  min-height: 100%;
  background: var(--td-bg-color-page);
  padding: 18px 28px 32px;
}
.kb-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.kb-header-left {
  display: flex;
  align-items: center;
  gap: 6px;
}
.sep { color: var(--td-text-color-placeholder); }
.kb-switcher { width: 240px; }
.kb-title-strip {
  margin-bottom: 14px;
  h1 { margin: 0; font-size: 20px; font-weight: 700; }
  p { margin: 4px 0 0; font-size: 13px; color: var(--td-text-color-secondary); }
}
.kb-tabs-wrap {
  background: var(--td-bg-color-container);
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-xl);
  padding: 6px 18px 20px;
}
.tab-body {
  padding-top: 16px;
}
</style>
