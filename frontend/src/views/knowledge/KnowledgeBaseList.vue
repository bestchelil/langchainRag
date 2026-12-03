<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import { getChunkStats } from "@/api/chunks";
import { deleteKnowledgeBase } from "@/api/knowledge-base";
import EmptyState from "@/components/EmptyState.vue";
import { useAuthStore } from "@/stores/auth";
import { DEFAULT_LEGACY_KB_ID, useKnowledgeStore } from "@/stores/knowledge";
import { useUIStore } from "@/stores/ui";
import type { MilvusChunkStats } from "@/types/api";
import KnowledgeBaseEditorModal from "@/views/knowledge/KnowledgeBaseEditorModal.vue";

const router = useRouter();
const { t } = useI18n();
const authStore = useAuthStore();
const kbStore = useKnowledgeStore();
const uiStore = useUIStore();

const keyword = ref("");
const legacyStats = ref<MilvusChunkStats | null>(null);

const filteredBases = computed(() => {
  const q = keyword.value.trim().toLowerCase();
  if (!q) return kbStore.bases;
  return kbStore.bases.filter((b) => `${b.name} ${b.id}`.toLowerCase().includes(q));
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
  await kbStore.loadBases(true);
  try {
    legacyStats.value = await getChunkStats();
  } catch {
    /* optional stats */
  }
});
</script>

<template>
  <div class="kb-list-container">
    <div class="kb-list-content">
      <!-- 顶部标题与操作栏（对齐 WeKnora KnowledgeBaseList.vue） -->
      <div class="header">
        <div class="header-title">
          <div class="title-row">
            <h2>
              <span class="title-icon"><t-icon name="folder" size="20px" /></span>
              {{ t("knowledge.title") }}
            </h2>
            <div class="header-actions">
              <t-input
                v-model="keyword"
                clearable
                placeholder="搜索知识库名称…"
                class="search-input"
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
          <p class="header-subtitle">{{ t("knowledge.subtitle") }}</p>
        </div>
      </div>

      <!-- 主链路默认文档库卡片 -->
      <div class="section-header">
        <t-icon name="layers" size="15px" />
        <span>主 RAG 文档库</span>
      </div>
      <div class="kb-card-wrap">
        <div class="kb-card is-legacy" @click="openKb(DEFAULT_LEGACY_KB_ID, 'documents')">
          <div class="card-header">
            <div class="card-avatar is-green"><t-icon name="root-list" size="18px" /></div>
            <div class="card-title-group">
              <h3>{{ t("knowledge.defaultLegacyName") }}</h3>
              <t-tag size="small" theme="success" variant="light">主链路 · Milvus + BM25</t-tag>
            </div>
          </div>
          <p class="card-desc">{{ t("knowledge.defaultLegacyDesc") }}</p>
          <div class="card-bottom">
            <div class="card-stats">
              <span>已索引 {{ legacyStats?.indexed_documents ?? "—" }} 篇</span>
              <span>分块 {{ legacyStats?.total_chunks ?? "—" }}</span>
              <span>维度 {{ legacyStats?.dimension ?? "—" }}</span>
            </div>
            <div class="card-quick-actions" @click.stop>
              <t-button size="small" variant="text" @click="openKb(DEFAULT_LEGACY_KB_ID, 'chunks')">
                分块看板
              </t-button>
              <t-button size="small" variant="text" theme="primary" @click="router.push('/platform/chat/ask')">
                问答检索
              </t-button>
            </div>
          </div>
        </div>
      </div>

      <!-- 隔离知识库列表 -->
      <div class="section-header">
        <t-icon name="book" size="15px" />
        <span>隔离知识库</span>
        <span class="section-count">{{ filteredBases.length }}</span>
      </div>

      <div v-if="kbStore.loading && kbStore.bases.length === 0" class="kb-card-wrap">
        <div v-for="n in 3" :key="n" class="kb-card is-skeleton">
          <t-skeleton animation="gradient" :row-col="[{ width: '60%', height: '20px' }, { width: '100%', height: '14px' }, { width: '80%', height: '14px' }]" />
        </div>
      </div>

      <EmptyState
        v-else-if="filteredBases.length === 0"
        icon="folder"
        :title="keyword ? t('common.noResult') : '暂无隔离知识库'"
        :description="keyword ? '尝试更换搜索关键词' : '点击右上角「新建知识库」创建支持独立文档、Wiki、知识图谱与 ReAct 对话的知识库'"
      >
        <t-button v-if="keyword" variant="outline" @click="keyword = ''">清空搜索</t-button>
        <t-button v-else-if="authStore.canUpload" theme="primary" @click="uiStore.openCreateKB()">
          {{ t("knowledge.create") }}
        </t-button>
      </EmptyState>

      <div v-else class="kb-card-wrap">
        <div
          v-for="kb in filteredBases"
          :key="kb.id"
          class="kb-card"
          @click="openKb(kb.id, 'documents')"
        >
          <div class="card-header">
            <div class="card-avatar"><t-icon name="book" size="18px" /></div>
            <div class="card-title-group">
              <h3 :title="kb.name">{{ kb.name }}</h3>
              <span class="kb-id-text">{{ kb.id }}</span>
            </div>
            <div class="card-more" @click.stop>
              <t-popup trigger="click" placement="bottom-right" overlayClassName="card-more-popup">
                <t-button variant="text" size="small" shape="square" aria-label="更多操作">
                  <t-icon name="ellipsis" size="16px" />
                </t-button>
                <template #content>
                  <div class="popup-menu">
                    <button type="button" class="popup-menu-item" @click="openKbChat(kb.id)">
                      <t-icon name="chat" size="15px" />
                      <span>基于此库对话</span>
                    </button>
                    <button type="button" class="popup-menu-item" @click="uiStore.openEditKB(kb.id)">
                      <t-icon name="edit" size="15px" />
                      <span>编辑信息</span>
                    </button>
                    <button type="button" class="popup-menu-item" @click="openKb(kb.id, 'wiki')">
                      <t-icon name="file-paste" size="15px" />
                      <span>Wiki 知识库</span>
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
          </div>

          <div class="card-bottom">
            <div class="card-quick-actions" @click.stop>
              <t-button size="small" variant="text" @click="openKb(kb.id, 'documents')">文档</t-button>
              <t-button size="small" variant="text" @click="openKb(kb.id, 'wiki')">Wiki</t-button>
              <t-button size="small" variant="text" @click="openKb(kb.id, 'graph')">图谱</t-button>
              <t-button size="small" variant="text" theme="primary" @click="openKbChat(kb.id)">对话</t-button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <KnowledgeBaseEditorModal @saved="(id) => openKb(id)" />
  </div>
</template>

<style scoped lang="less">
.kb-list-container {
  min-height: 100%;
  background: var(--td-bg-color-page);
  padding: 28px 32px;
}
.kb-list-content {
  max-width: 1320px;
  margin: 0 auto;
}
.header {
  margin-bottom: 24px;
}
.title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  h2 {
    margin: 0;
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: 22px;
    font-weight: 700;
    color: var(--td-text-color-primary);
  }
}
.title-icon {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  background: var(--td-brand-color-light);
  color: var(--td-brand-color);
  display: grid;
  place-items: center;
}
.header-subtitle {
  margin: 6px 0 0;
  font-size: 13.5px;
  color: var(--td-text-color-secondary);
}
.header-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.search-input {
  width: 240px;
}

.section-header {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 18px 0 12px;
  font-size: 13px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
}
.section-count {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--td-bg-color-secondarycontainer);
  font-size: 11px;
}

.kb-card-wrap {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 16px;
}
.kb-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 14px;
  padding: 18px 20px;
  border-radius: var(--app-radius-xl);
  background: var(--td-bg-color-container);
  border: 1px solid var(--td-component-stroke);
  cursor: pointer;
  transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.16s ease;

  &:hover:not(.is-skeleton) {
    border-color: var(--td-brand-color);
    box-shadow: var(--td-shadow-1);
    transform: translateY(-1px);
  }
  &.is-legacy {
    border-color: color-mix(in srgb, var(--td-brand-color) 35%, var(--td-component-stroke));
  }
}
.card-header {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.card-avatar {
  width: 38px;
  height: 38px;
  border-radius: 10px;
  background: var(--td-bg-color-secondarycontainer);
  color: var(--td-text-color-secondary);
  display: grid;
  place-items: center;
  flex-shrink: 0;
  &.is-green {
    background: var(--td-brand-color-light);
    color: var(--td-brand-color);
  }
}
.card-title-group {
  flex: 1;
  min-width: 0;
  h3 {
    margin: 0 0 4px;
    font-size: 15px;
    font-weight: 600;
    color: var(--td-text-color-primary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}
.kb-id-text {
  font-family: var(--app-font-family-mono);
  font-size: 11px;
  color: var(--td-text-color-placeholder);
}
.card-desc {
  margin: 0;
  font-size: 12.5px;
  color: var(--td-text-color-secondary);
  line-height: 1.55;
}
.card-bottom {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--td-component-stroke);
  flex-wrap: wrap;
}
.card-stats {
  display: flex;
  gap: 10px;
  font-size: 12px;
  color: var(--td-text-color-placeholder);
}
.card-quick-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  margin-left: auto;
}
</style>
