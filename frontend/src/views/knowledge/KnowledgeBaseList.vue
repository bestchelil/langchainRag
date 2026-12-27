<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import { deleteKnowledgeBase } from "@/api/knowledge-base";
import EmptyState from "@/components/EmptyState.vue";
import { useAuthStore } from "@/stores/auth";
import { useKnowledgeStore } from "@/stores/knowledge";
import { useUIStore } from "@/stores/ui";
import KnowledgeBaseEditorModal from "@/views/knowledge/KnowledgeBaseEditorModal.vue";

const router = useRouter();
const { t } = useI18n();
const authStore = useAuthStore();
const kbStore = useKnowledgeStore();
const uiStore = useUIStore();

const keyword = ref("");
const clockHM = ref("00:00");
const clockSec = ref("00");
let clockTimer: ReturnType<typeof setInterval> | null = null;

function updateClock() {
  const now = new Date();
  clockHM.value = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
  clockSec.value = String(now.getSeconds()).padStart(2, "0");
}

const filteredBases = computed(() => {
  const q = keyword.value.trim().toLowerCase();
  if (!q) return kbStore.bases;
  return kbStore.bases.filter((b) => `${b.name} ${b.id}`.toLowerCase().includes(q));
});

const meterCells = computed(() => {
  const total = 6;
  const active = Math.min(total, filteredBases.value.length);
  return Array.from({ length: total }, (_, i) => i < active);
});

function openKb(id: string, tab = "documents") {
  void router.push({
    path: `/platform/knowledge-bases/${encodeURIComponent(id)}`,
    query: { tab },
  });
}

function openKbChat(id: string) {
  void router.push(`/platform/knowledge-bases/${encodeURIComponent(id)}/creatChat`);
}

function handleDeleteKb(id: string, name: string) {
  const dlg = DialogPlugin.confirm({
    header: "删除知识库",
    body: `确定删除知识库「${name}」吗？该库下的来源文档、分块、Wiki、图谱和向量数据将被永久清除。`,
    theme: "danger",
    confirmBtn: { content: "删除", theme: "danger" },
    onConfirm: async () => {
      try {
        await deleteKnowledgeBase(id);
        await kbStore.loadBases(true);
        MessagePlugin.success(`已删除「${name}」`);
        dlg.destroy();
      } catch (err) {
        MessagePlugin.error(err instanceof Error ? err.message : "删除失败");
      }
    },
  });
}

onMounted(async () => {
  updateClock();
  clockTimer = setInterval(updateClock, 1000);
  await kbStore.loadBases(true);
});

onBeforeUnmount(() => {
  if (clockTimer !== null) clearInterval(clockTimer);
});
</script>

<template>
  <div class="kb-list-container">
    <!-- 顶部莱茵 OS 档案台标头（品牌标题 + 分段刻度条 + 实时遥测时钟 + 轨道标尺） -->
    <header class="kb-splash">
      <div class="splash-orbital" aria-hidden="true">
        <svg class="orbit-svg is-outer" viewBox="0 0 280 280" fill="none">
          <circle cx="140" cy="140" r="130" stroke="currentColor" stroke-width="0.9" stroke-dasharray="2 7" />
          <circle cx="140" cy="140" r="100" stroke="currentColor" stroke-width="0.7" opacity="0.55" />
        </svg>
        <svg class="orbit-svg is-inner" viewBox="0 0 280 280" fill="none">
          <circle cx="140" cy="140" r="72" stroke="currentColor" stroke-width="1" stroke-dasharray="14 8" />
          <rect x="208" y="136" width="7" height="7" fill="var(--rh-orange)" />
          <rect x="65" y="136" width="7" height="7" fill="var(--rh-accent)" />
        </svg>
      </div>

      <div class="kb-splash-inner">
        <div class="page-header-text">
          <div class="splash-meta">
            <span class="rh-kicker">LANGCHAIN RAG</span>
            <span class="rh-mono splash-path">KNOWLEDGE ARCHIVE / 01</span>
          </div>
          <h1 class="rh-aperture-title">{{ t("knowledge.title") }}<span class="rh-dot" aria-hidden="true"></span></h1>
          <p class="header-subtitle">{{ t("knowledge.subtitle") }}</p>
        </div>

        <div class="splash-telemetry">
          <div class="telemetry-metric">
            <div class="metric-row">
              <span class="metric-label">知识库节点</span>
              <span class="metric-value rh-display tabular-nums">
                <strong>{{ filteredBases.length }}</strong>
                <small>/ {{ kbStore.bases.length }}</small>
              </span>
            </div>
            <div class="rh-seg-meter" aria-hidden="true">
              <i v-for="(on, i) in meterCells" :key="i" :class="{ 'is-on': on }"></i>
            </div>
          </div>

          <div class="telemetry-clock rh-mono" aria-hidden="true">
            <span class="t-hm rh-display">{{ clockHM }}</span>
            <span class="t-sec">{{ clockSec }}</span>
            <span class="t-led" />
          </div>
        </div>
      </div>
    </header>

    <div class="kb-list-content">
      <div class="list-toolbar">
        <div class="toolbar-tabs">
          <span class="toolbar-tab is-active">
            全部知识库
            <small class="rh-mono tabular-nums">{{ filteredBases.length }}</small>
          </span>
          <span class="toolbar-meta rh-mono">
            NODES // {{ String(kbStore.bases.length).padStart(2, "0") }} ACTIVE
          </span>
        </div>

        <div class="toolbar-right">
          <t-input
            v-model="keyword"
            clearable
            placeholder="搜索知识库名称或编号…"
            class="search-input"
            aria-label="搜索知识库"
          >
            <template #prefix-icon><t-icon name="search" /></template>
          </t-input>
          <t-button
            v-if="authStore.canUpload"
            theme="primary"
            @click="uiStore.openCreateKB()"
          >
            <template #icon><t-icon name="folder-add" /></template>
            {{ t("knowledge.create") }}
          </t-button>
        </div>
      </div>

      <div v-if="kbStore.loading && kbStore.bases.length === 0" class="kb-card-wrap">
        <div v-for="n in 3" :key="n" class="kb-skel-row">
          <t-skeleton
            animation="gradient"
            :row-col="[{ width: '36%', height: '20px' }, { width: '72%', height: '13px' }]"
          />
        </div>
      </div>

      <EmptyState
        v-else-if="filteredBases.length === 0"
        icon="folder"
        :title="keyword ? t('common.noResult') : '还没有知识库'"
        :description="keyword ? '换个关键词试试，或清空筛选条件' : '新建知识库后，即可上传制度、手册、合同等多类文档并启用检索问答、知识图谱与自动 Wiki'"
      >
        <t-button v-if="keyword" variant="outline" @click="keyword = ''">清空搜索</t-button>
        <t-button v-else-if="authStore.canUpload" theme="primary" @click="uiStore.openCreateKB()">
          {{ t("knowledge.create") }}
        </t-button>
      </EmptyState>

      <!-- 莱茵档案索引行（纯直角单层发丝线，悬停抽取微动效） -->
      <ul v-else class="kb-directory">
        <li
          v-for="(kb, idx) in filteredBases"
          :key="kb.id"
          class="kb-row"
          :style="{ animationDelay: `${Math.min(idx, 6) * 35}ms` }"
        >
          <button
            type="button"
            class="kb-row-main"
            @click="openKb(kb.id, 'documents')"
          >
            <span class="row-index rh-mono tabular-nums" aria-hidden="true">
              {{ String(idx + 1).padStart(2, "0") }}
            </span>
            <span class="row-meta">
              <span class="row-title" :title="kb.name">{{ kb.name }}</span>
              <span class="row-id rh-mono">{{ kb.id }}</span>
            </span>
          </button>

          <div class="row-actions">
            <div class="quick-links">
              <button type="button" class="quick-link" @click="openKb(kb.id, 'documents')">文档</button>
              <button type="button" class="quick-link" @click="openKb(kb.id, 'chunks')">分块</button>
              <button type="button" class="quick-link" @click="openKb(kb.id, 'graph')">图谱</button>
              <button type="button" class="quick-link" @click="openKb(kb.id, 'wiki')">Wiki</button>
              <t-button size="small" variant="outline" theme="primary" @click="openKbChat(kb.id)">
                对话
              </t-button>
            </div>

            <t-popup trigger="click" placement="bottom-right" overlayClassName="card-more-popup">
              <t-button variant="text" size="small" shape="square" :aria-label="`更多操作 ${kb.name}`">
                <t-icon name="ellipsis" size="16px" />
              </t-button>
              <template #content>
                <div class="popup-menu">
                  <button type="button" class="popup-menu-item" @click="uiStore.openEditKB(kb.id)">
                    <t-icon name="edit" size="15px" />
                    <span>编辑信息</span>
                  </button>
                  <button type="button" class="popup-menu-item" @click="openKb(kb.id, 'settings')">
                    <t-icon name="setting" size="15px" />
                    <span>成员与设置</span>
                  </button>
                  <button
                    v-if="authStore.canDelete"
                    type="button"
                    class="popup-menu-item is-danger"
                    @click="handleDeleteKb(kb.id, kb.name)"
                  >
                    <t-icon name="delete" size="15px" />
                    <span>删除知识库</span>
                  </button>
                </div>
              </template>
            </t-popup>
          </div>
        </li>
      </ul>
    </div>

    <KnowledgeBaseEditorModal @saved="(id) => openKb(id)" />
  </div>
</template>

<style scoped lang="less">
.kb-list-container {
  min-height: 100%;
}

.kb-splash {
  position: relative;
  isolation: isolate;
  overflow: hidden;
  border-bottom: 1px solid var(--rh-hairline-strong);
  background: var(--rh-card);
}

.splash-orbital {
  position: absolute;
  inset: 0;
  z-index: -1;
  pointer-events: none;
  overflow: hidden;
}

.orbit-svg {
  position: absolute;
  right: 26%;
  top: 50%;
  width: 240px;
  height: auto;
  margin-top: -120px;
  color: var(--rh-ink);
  opacity: 0.14;

  &.is-outer {
    animation: rh-orbit-cw 64s linear infinite;
  }
  &.is-inner {
    opacity: 0.24;
    animation: rh-orbit-ccw 44s linear infinite;
  }
}

.kb-splash-inner {
  max-width: 1260px;
  margin: 0 auto;
  padding: 26px 36px 24px;
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 24px;
  flex-wrap: wrap;
}

.page-header-text {
  max-width: min(560px, 100%);
}

.splash-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.splash-path {
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.1em;
  color: var(--rh-mute);
}

.page-header-text h1 {
  margin: 0 0 8px;
  font-family: var(--app-font-display);
  font-size: clamp(28px, 3vw, 44px);
  line-height: 1.05;
  font-weight: 800;
  letter-spacing: -0.04em;
  color: var(--rh-ink);
}

.header-subtitle {
  margin: 0;
  font-size: 13.5px;
  color: var(--rh-ink-soft);
}

.splash-telemetry {
  display: flex;
  align-items: flex-end;
  gap: 32px;
  flex-wrap: wrap;
}

.telemetry-metric {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 120px;
}

.metric-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}

.metric-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--rh-ink-soft);
}

.metric-value {
  display: inline-flex;
  align-items: baseline;
  gap: 3px;
  strong {
    font-size: 24px;
    font-weight: 700;
    line-height: 1;
    color: var(--rh-ink);
  }
  small {
    font-family: var(--app-font-family-mono);
    font-size: 11px;
    color: var(--rh-mute);
  }
}

.telemetry-clock {
  display: flex;
  align-items: baseline;
  gap: 5px;
  color: var(--rh-ink);
}

.t-hm {
  font-size: clamp(30px, 2.8vw, 42px);
  font-weight: 400;
  line-height: 0.95;
  letter-spacing: -0.055em;
}

.t-sec {
  font-size: 12px;
  font-weight: 700;
  color: var(--rh-orange-deep);
}

.t-led {
  width: 8px;
  height: 8px;
  margin-left: 6px;
  background: var(--rh-accent);
  align-self: center;
  animation: rh-led-pulse 2.2s ease-in-out infinite;
}

.kb-list-content {
  max-width: 1260px;
  margin: 0 auto;
  padding: 22px 36px 48px;
}

.list-toolbar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  border-bottom: 1px solid var(--rh-ink);
}

.toolbar-tabs {
  display: flex;
  align-items: center;
  gap: 16px;
}

.toolbar-tab {
  display: inline-flex;
  align-items: baseline;
  gap: 7px;
  padding: 9px 14px;
  font-size: 13.5px;
  font-weight: 700;
  background: var(--rh-ink);
  color: var(--rh-ink-inverse);

  small {
    font-size: 11px;
    color: var(--rh-accent);
  }
}

:root[theme-mode="dark"] .toolbar-tab {
  background: var(--rh-card);
  color: var(--rh-ink);
  border: 1px solid var(--rh-hairline-strong);
  border-bottom: 0;
  box-shadow: inset 0 -2px var(--rh-orange);
}

.toolbar-meta {
  font-size: 10.5px;
  color: var(--rh-mute);
  letter-spacing: 0.08em;
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-bottom: 8px;
  flex-wrap: wrap;
}

.search-input {
  width: 240px;
  max-width: 100%;
}

.kb-card-wrap {
  display: flex;
  flex-direction: column;
}

.kb-skel-row {
  padding: 18px 8px;
  border-bottom: 1px solid var(--rh-hairline);
}

.kb-directory {
  list-style: none;
  margin: 0;
  padding: 0;
}

.kb-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 15px 12px;
  margin-top: 6px;
  background: var(--rh-card);
  border: 1px solid var(--rh-hairline);
  border-bottom-color: var(--rh-hairline-strong);
  animation: rh-row-enter 0.3s var(--ease-settle) both;
  transition: background-color 160ms var(--ease-settle), border-color 160ms var(--ease-settle), box-shadow 160ms var(--ease-settle);

  &:hover {
    border-color: var(--rh-ink);
    box-shadow: var(--td-shadow-1);
    .row-index {
      background: var(--rh-ink);
      color: var(--rh-accent);
    }
    .row-meta {
      transform: translateX(4px);
    }
    .row-title {
      text-decoration: underline;
      text-decoration-color: var(--rh-accent);
      text-decoration-thickness: 2px;
      text-underline-offset: 4px;
    }
  }
}

:root[theme-mode="dark"] .kb-row:hover {
  border-color: var(--rh-orange);
  .row-index {
    background: var(--rh-orange);
    color: #111214;
  }
}

.kb-row-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 16px;
  border: 0;
  padding: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  font-family: inherit;
}

.row-index {
  width: 36px;
  height: 36px;
  background: var(--rh-tab);
  color: var(--rh-mute);
  font-family: var(--app-font-display);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.04em;
  display: grid;
  place-items: center;
  flex-shrink: 0;
  transition: background-color 160ms var(--ease-settle), color 160ms var(--ease-settle);
}

.row-meta {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
  min-width: 0;
  transition: transform 180ms var(--ease-settle);
}

.row-title {
  font-size: 15.5px;
  font-weight: 700;
  letter-spacing: -0.015em;
  color: var(--rh-ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}

.row-id {
  font-size: 11px;
  color: var(--rh-mute);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}

.row-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.quick-links {
  display: flex;
  align-items: center;
  gap: 4px;
}

.quick-link {
  border: 0;
  background: transparent;
  padding: 5px 9px;
  font-family: inherit;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--rh-ink-soft);
  cursor: pointer;
  transition: background-color 140ms var(--ease-settle), color 140ms var(--ease-settle);

  &:hover {
    background: var(--rh-ink);
    color: var(--rh-ink-inverse);
  }
}

@media (max-width: 900px) {
  .splash-orbital {
    display: none;
  }
  .kb-splash-inner,
  .kb-list-content {
    padding-left: 16px;
    padding-right: 16px;
  }
  .kb-row {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
  }
  .row-actions {
    justify-content: space-between;
    padding-top: 8px;
    border-top: 1px dashed var(--rh-hairline);
  }
  .quick-links {
    flex-wrap: wrap;
  }
  .toolbar-meta {
    display: none;
  }
}
</style>
