<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import { getChunkStats, listChunks } from "@/api/chunks";
import EmptyState from "@/components/EmptyState.vue";
import type { MilvusChunkOut, MilvusChunkStats } from "@/types/api";
import { ApiError } from "@/utils/request";

const chunks = ref<MilvusChunkOut[]>([]);
const stats = ref<MilvusChunkStats | null>(null);
const page = ref(0);
const query = ref("");
const loading = ref(false);
const error = ref("");
const expanded = ref<string | null>(null);
const PAGE_SIZE = 20;

const filtered = computed(() => {
  const kw = query.value.trim().toLowerCase();
  return kw
    ? chunks.value.filter((item) => `${item.content} ${item.filename} ${item.topic}`.toLowerCase().includes(kw))
    : chunks.value;
});

async function load(reset = false) {
  if (loading.value) return;
  loading.value = true;
  error.value = "";
  const nextPage = reset ? 0 : page.value + 1;
  try {
    const [items, summary] = await Promise.all([listChunks(PAGE_SIZE, nextPage * PAGE_SIZE), getChunkStats()]);
    chunks.value = reset ? items : [...chunks.value, ...items];
    page.value = nextPage;
    stats.value = summary;
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : "读取分块失败";
  } finally {
    loading.value = false;
  }
}

onMounted(() => void load(true));
</script>

<template>
  <div class="chunks-panel">
    <div class="stats-grid">
      <div class="stat-card">
        <span>Milvus 有效分块总数</span>
        <strong>{{ stats?.total_chunks ?? "—" }}</strong>
      </div>
      <div class="stat-card">
        <span>已就绪索引文档</span>
        <strong>{{ stats?.indexed_documents ?? "—" }}</strong>
      </div>
      <div class="stat-card">
        <span>向量维度 / 集合</span>
        <strong>{{ stats?.dimension ?? "—" }}</strong>
        <small>{{ stats?.collection ?? "" }}</small>
      </div>
    </div>

    <div class="toolbar">
      <t-input v-model="query" clearable placeholder="搜索分块内容、文件名或主题…" class="search-box">
        <template #prefix-icon><t-icon name="search" /></template>
      </t-input>
      <t-button variant="outline" :loading="loading" @click="load(true)">
        <template #icon><t-icon name="refresh" /></template>
        刷新数据
      </t-button>
    </div>

    <t-alert v-if="error" theme="error" :message="error" />

    <EmptyState
      v-else-if="!loading && filtered.length === 0"
      icon="view-module"
      title="暂无分块数据"
      :description="query ? '没有找到匹配分块' : '上传并完成文档处理后，语义分块将显示在这里'"
    />

    <div v-else class="chunk-list">
      <article v-for="chunk in filtered" :key="chunk.id" class="chunk-card">
        <header>
          <div class="chunk-meta">
            <t-tag size="small" theme="primary" variant="light">#{{ chunk.seq + 1 }}</t-tag>
            <strong>{{ chunk.filename ?? "关联文档已删除" }}</strong>
            <t-tag v-if="chunk.topic" size="small" variant="outline">{{ chunk.topic }}</t-tag>
          </div>
          <t-button variant="text" size="small" @click="expanded = expanded === chunk.id ? null : chunk.id">
            {{ expanded === chunk.id ? "收起" : "展开全文" }}
          </t-button>
        </header>
        <p :class="{ clamped: expanded !== chunk.id }">{{ chunk.content }}</p>
        <footer>文档 ID：<code>{{ chunk.document_id }}</code></footer>
      </article>
    </div>

    <div v-if="chunks.length >= (page + 1) * PAGE_SIZE" class="pager">
      <t-button variant="outline" :loading="loading" @click="load(false)">加载更多</t-button>
    </div>
  </div>
</template>

<style scoped lang="less">
.stats-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin-bottom: 16px;
}
.stat-card {
  padding: 16px 18px;
  border-radius: var(--app-radius-lg);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-container);
  display: flex;
  flex-direction: column;
  gap: 4px;
  span { font-size: 12px; color: var(--td-text-color-secondary); }
  strong { font-size: 24px; font-weight: 700; color: var(--td-text-color-primary); }
  small { font-size: 11px; color: var(--td-text-color-placeholder); font-family: var(--app-font-family-mono); }
}
.toolbar {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}
.search-box {
  width: 320px;
}
.chunk-list {
  display: grid;
  gap: 10px;
}
.chunk-card {
  padding: 14px 18px;
  border-radius: var(--app-radius-lg);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-container);
  header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }
  .chunk-meta {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  p {
    margin: 10px 0;
    color: var(--td-text-color-secondary);
    line-height: 1.65;
    white-space: pre-wrap;
  }
  .clamped {
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    overflow: hidden;
  }
  footer {
    font-size: 11.5px;
    color: var(--td-text-color-placeholder);
  }
}
.pager {
  margin-top: 16px;
  display: flex;
  justify-content: center;
}
</style>
