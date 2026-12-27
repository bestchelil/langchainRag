<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";

import { getKnowledgeBaseDetail } from "@/api/knowledge-base";
import KbJobsBar from "@/components/KbJobsBar.vue";
import { useKbJobsStore } from "@/stores/kbJobs";
import { useKnowledgeStore } from "@/stores/knowledge";
import type { KnowledgeBaseDetail } from "@/types/api";
import ChunkRetrievalView from "@/views/knowledge/components/ChunkRetrievalView.vue";
import DocumentListView from "@/views/knowledge/components/DocumentListView.vue";
import GraphExplorerView from "@/views/knowledge/components/GraphExplorerView.vue";
import ConnectorManagerView from "@/views/knowledge/connectors/ConnectorManagerView.vue";
import KBShareSettings from "@/views/knowledge/settings/KBShareSettings.vue";
import WikiBrowser from "@/views/knowledge/wiki/WikiBrowser.vue";

const route = useRoute();
const router = useRouter();
const { t } = useI18n();
const kbStore = useKnowledgeStore();
const kbJobsStore = useKbJobsStore();

const kbId = computed(() => String(route.params.kbId || ""));
const activeTab = ref<string>(String(route.query.tab || "documents"));
const inspectSourceId = ref<string>("");
const kbDetail = ref<KnowledgeBaseDetail | null>(null);

const kbTitle = computed(() => {
  return kbDetail.value?.name || kbStore.bases.find((b) => b.id === kbId.value)?.name || kbId.value;
});

function switchTab(tab: string) {
  activeTab.value = tab;
  void router.replace({ query: { ...route.query, tab } });
}

function handleSwitchKb(nextId: string) {
  void router.push({
    path: `/platform/knowledge-bases/${encodeURIComponent(nextId)}`,
    query: { tab: activeTab.value },
  });
}

function handleInspectSource(sourceId: string) {
  inspectSourceId.value = sourceId;
  switchTab("chunks");
}

async function loadKbDetail() {
  if (!kbId.value) {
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

watch(kbId, (nextKbId) => {
  inspectSourceId.value = "";
  void loadKbDetail();
  kbJobsStore.start(nextKbId);
});

onMounted(() => {
  void kbStore.loadBases();
  void loadKbDetail();
  if (kbId.value) kbJobsStore.start(kbId.value);
});

onBeforeUnmount(() => {
  kbJobsStore.stop();
});
</script>

<template>
  <div class="kb-detail-page">
    <div class="kb-detail-inner">
      <header class="kb-header">
        <div class="kb-header-left">
          <t-button variant="text" size="small" @click="router.push('/platform/knowledge-bases')">
            <template #icon><t-icon name="chevron-left" /></template>
            {{ t("knowledge.title") }}
          </t-button>
          <span class="sep" aria-hidden="true">/</span>
          <t-select
            :value="kbId"
            size="small"
            class="kb-switcher"
            aria-label="切换知识库"
            @change="(v: string) => handleSwitchKb(v)"
          >
            <t-option v-for="b in kbStore.bases" :key="b.id" :value="b.id" :label="b.name" />
          </t-select>
        </div>

        <div class="kb-header-actions">
          <t-button
            theme="primary"
            size="small"
            @click="router.push(`/platform/knowledge-bases/${encodeURIComponent(kbId)}/creatChat`)"
          >
            <template #icon><t-icon name="chat" /></template>
            发起对话
          </t-button>
        </div>
      </header>

      <div class="kb-title-strip">
        <span class="kb-title-icon" aria-hidden="true">
          <t-icon name="book" size="17px" />
        </span>
        <div class="kb-title-text">
          <h1 class="rh-aperture-title">{{ kbTitle }}<span class="rh-dot" aria-hidden="true"></span></h1>
          <p v-if="kbDetail?.description">{{ kbDetail.description }}</p>
        </div>
      </div>

      <KbJobsBar />

      <div class="kb-tabs-wrap">
        <t-tabs :value="activeTab" @change="(v: string | number) => switchTab(String(v))">
          <t-tab-panel value="documents" :label="t('knowledge.tabs.documents')">
            <div class="tab-body">
              <DocumentListView
                :key="kbId"
                :kb-id="kbId"
                @inspect-source="handleInspectSource"
              />
            </div>
          </t-tab-panel>
          <t-tab-panel value="chunks" :label="t('knowledge.tabs.chunks')">
            <div class="tab-body">
              <ChunkRetrievalView :key="kbId" :kb-id="kbId" :initial-source-id="inspectSourceId" />
            </div>
          </t-tab-panel>
          <t-tab-panel value="graph" :label="t('knowledge.tabs.graph')">
            <div class="tab-body"><GraphExplorerView :key="kbId" :kb-id="kbId" /></div>
          </t-tab-panel>
          <t-tab-panel value="wiki" :label="t('knowledge.tabs.wiki')">
            <div class="tab-body"><WikiBrowser :key="kbId" :kb-id="kbId" /></div>
          </t-tab-panel>
          <t-tab-panel value="connectors" :label="t('knowledge.tabs.connectors')">
            <div class="tab-body"><ConnectorManagerView :key="kbId" :kb-id="kbId" /></div>
          </t-tab-panel>
          <t-tab-panel value="settings" :label="t('knowledge.tabs.settings')">
            <div class="tab-body">
              <KBShareSettings
                :key="kbId"
                :kb-id="kbId"
                @updated="() => { kbStore.loadBases(true); loadKbDetail(); }"
              />
            </div>
          </t-tab-panel>
        </t-tabs>
      </div>
    </div>
  </div>
</template>

<style scoped lang="less">
.kb-detail-page {
  min-height: 100%;
  padding: 16px 32px 44px;
}
.kb-detail-inner {
  max-width: 1320px;
  margin: 0 auto;
}
.kb-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 12px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--rh-hairline-strong);
  flex-wrap: wrap;
}
.kb-header-left {
  display: flex;
  align-items: center;
  gap: 6px;
}
.sep {
  color: var(--rh-mute);
  font-family: var(--app-font-family-mono);
}
.kb-switcher {
  width: 240px;
  max-width: 100%;
}
.kb-title-strip {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 16px;
}
.kb-title-icon {
  width: 34px;
  height: 34px;
  background: var(--rh-ink);
  color: var(--rh-lime);
  display: grid;
  place-items: center;
  flex-shrink: 0;
  margin-top: 2px;
}
:root[theme-mode="dark"] .kb-title-icon {
  background: var(--rh-orange);
  color: #111214;
}
.kb-title-text {
  min-width: 0;
  h1 {
    margin: 0;
    font-family: var(--app-font-display);
    font-size: 26px;
    font-weight: 800;
    letter-spacing: -0.03em;
    color: var(--rh-ink);
  }
  p {
    margin: 4px 0 0;
    font-size: 13.5px;
    color: var(--rh-ink-soft);
    max-width: 72ch;
  }
}
.kb-tabs-wrap {
  background: transparent;
}
.tab-body {
  padding-top: 18px;
}
@media (max-width: 640px) {
  .kb-detail-page {
    padding: 14px 12px 24px;
  }
}
</style>
