<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import { getChunkStats, listChunks } from "@/modules/chunks/api";
import { ApiError } from "@/shared/http/client";
import type { MilvusChunkOut, MilvusChunkStats } from "@/shared/types/api";

const chunks = ref<MilvusChunkOut[]>([]);
const stats = ref<MilvusChunkStats | null>(null);
const page = ref(0);
const query = ref("");
const loading = ref(false);
const error = ref("");
const expanded = ref<string | null>(null);
const PAGE_SIZE = 20;
const filtered = computed(() => {
  const keyword = query.value.trim().toLowerCase();
  return keyword ? chunks.value.filter((item) => `${item.content} ${item.filename} ${item.topic}`.toLowerCase().includes(keyword)) : chunks.value;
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
  } catch (err) { error.value = err instanceof ApiError ? err.message : "读取分块失败，请稍后重试"; }
  finally { loading.value = false; }
}
function more() { void load(); }
onMounted(() => void load(true));
</script>

<template>
  <section aria-labelledby="chunks-title">
    <div class="head"><div><h1 id="chunks-title">分块看板</h1><p>浏览已写入 Milvus 的语义分块，检查知识库内容质量。</p></div><button class="btn btn-ghost" type="button" :disabled="loading" @click="load(true)">刷新数据</button></div>
    <div class="stats">
      <article class="card"><span>分块总数</span><strong>{{ stats?.total_chunks ?? "—" }}</strong><small>向量集合中的有效分块</small></article>
      <article class="card"><span>已索引文档</span><strong>{{ stats?.indexed_documents ?? "—" }}</strong><small>状态为已就绪的文档</small></article>
      <article class="card"><span>向量维度</span><strong>{{ stats?.dimension ?? "—" }}</strong><small>{{ stats?.collection ?? "等待读取集合信息" }}</small></article>
    </div>
    <div class="toolbar"><label for="chunk-search">筛选当前页</label><input id="chunk-search" v-model="query" class="field-input" type="search" placeholder="搜索分块内容、文件名或主题" /></div>
    <div v-if="error" class="card error" role="alert"><p>{{ error }}</p><button class="btn btn-ghost" @click="load(true)">重新加载</button></div>
    <div v-else-if="!loading && filtered.length === 0" class="card empty"><h2>暂无分块数据</h2><p>{{ query ? "没有找到匹配内容，请尝试其他关键词。" : "上传并完成文档入库后，语义分块会显示在这里。" }}</p></div>
    <div v-else class="chunk-list">
      <article v-for="chunk in filtered" :key="chunk.id" class="card chunk-card">
        <header><div><span class="seq"># {{ chunk.seq + 1 }}</span><strong>{{ chunk.filename ?? "关联文档已删除" }}</strong><span class="topic">{{ chunk.topic ?? "未分类" }}</span></div><button type="button" class="expand" :aria-expanded="expanded === chunk.id" @click="expanded = expanded === chunk.id ? null : chunk.id">{{ expanded === chunk.id ? "收起" : "展开全文" }}</button></header>
        <p :class="{ clamped: expanded !== chunk.id }">{{ chunk.content }}</p><footer>文档 ID：{{ chunk.document_id }}</footer>
      </article>
    </div>
    <div class="pager"><button v-if="chunks.length >= (page + 1) * PAGE_SIZE" class="btn btn-ghost" :disabled="loading" @click="more">{{ loading ? "加载中…" : "加载更多" }}</button></div>
  </section>
</template>

<style scoped>
.head { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 28px; }.head h1 { font-size: 1.5rem; }.head p { margin-top: 6px; color: var(--text-secondary); font-size: .875rem; }
.stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }.stats article { display: flex; flex-direction: column; padding: 24px; }.stats span { color: var(--text-secondary); font-size: .875rem; }.stats strong { margin: 8px 0; font-size: 2rem; font-variant-numeric: tabular-nums; }.stats small { color: var(--text-muted); }
.toolbar { display: flex; align-items: center; gap: 16px; margin: 28px 0 20px; }.toolbar label { white-space: nowrap; font-size: .875rem; color: var(--text-secondary); }.toolbar input { max-width: 480px; }
.chunk-list { display: grid; gap: 16px; }.chunk-card { padding: 20px 24px; }.chunk-card header, .chunk-card header > div { display: flex; align-items: center; gap: 12px; }.chunk-card header { justify-content: space-between; }.chunk-card strong { font-size: .9375rem; }.seq { color: var(--primary); font-weight: 700; font-variant-numeric: tabular-nums; }.topic { padding: 2px 8px; border-radius: 4px; background: var(--surface-muted); color: var(--text-secondary); font-size: .75rem; }.chunk-card p { margin: 16px 0; color: var(--text-secondary); line-height: 1.8; white-space: pre-wrap; }.clamped { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }.expand { min-height: 44px; border: 0; background: transparent; color: var(--primary); white-space: nowrap; }.chunk-card footer { color: var(--text-muted); font-size: .75rem; overflow-wrap: anywhere; }.error, .empty { padding: 48px 24px; text-align: center; }.error { color: var(--danger); }.error .btn { margin-top: 16px; }.empty p { margin-top: 8px; color: var(--text-secondary); }.pager { margin-top: 24px; text-align: center; }
@media (max-width: 640px) { .head { align-items: flex-start; }.head p { max-width: 240px; }.stats { grid-template-columns: 1fr; gap: 12px; }.stats article { padding: 16px 20px; }.stats strong { font-size: 1.5rem; }.toolbar { align-items: stretch; flex-direction: column; gap: 8px; }.toolbar input { max-width: none; }.chunk-card { padding: 16px; }.chunk-card header > div { flex-wrap: wrap; gap: 8px; } }
</style>
