<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import { listSourceChunks, listSources, searchLiteral, searchVector } from "@/api/knowledge-base";
import EmptyState from "@/components/EmptyState.vue";
import type { KnowledgeChunkItem, KnowledgeSearchHit, KnowledgeSourceItem } from "@/types/api";
import { ApiError } from "@/utils/request";

const props = defineProps<{ kbId: string; initialSourceId?: string }>();

const sources = ref<KnowledgeSourceItem[]>([]);
const selectedSourceId = ref(props.initialSourceId ?? "");
const chunks = ref<KnowledgeChunkItem[]>([]);
const chunkOffset = ref(0);
const loadingChunks = ref(false);

const literalQuery = ref("");
const literalResults = ref<KnowledgeSearchHit[]>([]);
const literalLoading = ref(false);

const vectorEnabled = ref(false);
const vectorQuery = ref("");
const vectorMode = ref<"hybrid" | "dense" | "sparse">("hybrid");
const vectorResults = ref<KnowledgeSearchHit[]>([]);
const vectorLoading = ref(false);

watch(
  () => props.initialSourceId,
  (val) => {
    if (val) {
      selectedSourceId.value = val;
      void loadChunks(0);
    }
  },
);

async function loadSources() {
  try {
    sources.value = await listSources(props.kbId, 0, 100, false);
    if (!selectedSourceId.value && sources.value.length > 0) {
      selectedSourceId.value = sources.value[0].id;
      await loadChunks(0);
    }
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载来源失败");
  }
}

async function loadChunks(offset = 0) {
  if (!selectedSourceId.value) return;
  loadingChunks.value = true;
  try {
    chunks.value = await listSourceChunks(props.kbId, selectedSourceId.value, offset, 50, true);
    chunkOffset.value = offset;
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载分块失败");
  } finally {
    loadingChunks.value = false;
  }
}

async function runLiteral() {
  if (!literalQuery.value.trim()) return;
  literalLoading.value = true;
  try {
    literalResults.value = await searchLiteral(props.kbId, literalQuery.value.trim());
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "字面检索失败");
  } finally {
    literalLoading.value = false;
  }
}

async function runVector() {
  if (!vectorEnabled.value || !vectorQuery.value.trim()) return;
  vectorLoading.value = true;
  try {
    vectorResults.value = await searchVector(
      props.kbId,
      vectorQuery.value.trim(),
      5,
      true,
      vectorMode.value,
    );
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "向量检索失败");
  } finally {
    vectorLoading.value = false;
  }
}

onMounted(async () => {
  await loadSources();
  if (selectedSourceId.value) void loadChunks(0);
});
</script>

<template>
  <div class="chunks-retrieval-grid">
    <!-- 左栏：来源分块浏览器 -->
    <section class="panel-card">
      <div class="panel-head">
        <h3>来源分块浏览</h3>
        <t-select
          v-model="selectedSourceId"
          placeholder="选择来源文档"
          class="source-select"
          @change="loadChunks(0)"
        >
          <t-option v-for="s in sources" :key="s.id" :value="s.id" :label="s.filename" />
        </t-select>
      </div>

      <t-loading :loading="loadingChunks">
        <EmptyState v-if="!selectedSourceId || chunks.length === 0" icon="view-list" title="暂无分块" />
        <div v-else class="chunk-list">
          <div v-for="c in chunks" :key="c.id" class="chunk-item">
            <div class="chunk-item-head">
              <t-tag size="small" theme="primary" variant="light">#{{ c.sequence }}</t-tag>
              <t-tag v-if="c.chunk_role" size="small" variant="outline">{{ c.chunk_role }}</t-tag>
              <t-tag v-if="c.block_type" size="small" variant="outline">{{ c.block_type }}</t-tag>
              <span v-if="c.page" class="meta-text">P{{ c.page }}</span>
              <span class="meta-text">偏移 {{ c.start_offset }}–{{ c.end_offset }}</span>
            </div>
            <p class="chunk-body">{{ c.content }}</p>
          </div>
        </div>
      </t-loading>

      <div class="pager">
        <t-button size="small" variant="outline" :disabled="chunkOffset === 0" @click="loadChunks(Math.max(0, chunkOffset - 50))">
          上一页
        </t-button>
        <t-button size="small" variant="outline" :disabled="chunks.length < 50" @click="loadChunks(chunkOffset + 50)">
          下一页
        </t-button>
      </div>
    </section>

    <!-- 右栏：向量召回调试 + 字面检索调试 -->
    <section class="panel-stack">
      <div class="panel-card">
        <h3>混合检索调试（Dense + BM25 + Rerank + 父块展开）</h3>
        <t-checkbox v-model="vectorEnabled" class="opt-in">
          我了解混合检索可能调用配置的外部 Embedding 与重排服务
        </t-checkbox>
        <div class="search-row">
          <t-select v-model="vectorMode" style="width: 110px">
            <t-option value="hybrid" label="混合模式" />
            <t-option value="dense" label="仅向量" />
            <t-option value="sparse" label="仅 BM25" />
          </t-select>
          <t-input
            id="vector-query"
            v-model="vectorQuery"
            placeholder="输入语义查询问题…"
            @enter="runVector"
          />
          <t-button theme="primary" :disabled="!vectorEnabled" :loading="vectorLoading" @click="runVector">
            检索测试
          </t-button>
        </div>
        <div v-if="vectorResults.length" class="hit-list">
          <div v-for="hit in vectorResults" :key="hit.chunk_id" class="hit-item">
            <div class="hit-head">
              <strong>{{ hit.filename }} · #{{ hit.sequence }}</strong>
              <div class="score-tags">
                <t-tag size="small" theme="success" variant="light">score {{ hit.score?.toFixed(4) }}</t-tag>
                <t-tag v-if="hit.rrf_score != null" size="small" variant="outline">RRF {{ hit.rrf_score.toFixed(4) }}</t-tag>
                <t-tag v-if="hit.dense_score != null" size="small" variant="outline">向量 {{ hit.dense_score.toFixed(3) }}</t-tag>
                <t-tag v-if="hit.sparse_score != null" size="small" variant="outline">BM25 {{ hit.sparse_score.toFixed(2) }}</t-tag>
              </div>
            </div>
            <p class="chunk-body">{{ hit.content }}</p>
            <details v-if="hit.parent_content" class="parent-box">
              <summary>展开所属父块上下文</summary>
              <p>{{ hit.parent_content }}</p>
            </details>
          </div>
        </div>
      </div>

      <div class="panel-card">
        <h3>字面子串检索（SQL 调试）</h3>
        <div class="search-row">
          <t-input v-model="literalQuery" placeholder="输入精确关键词…" @enter="runLiteral" />
          <t-button variant="outline" :loading="literalLoading" @click="runLiteral">搜索</t-button>
        </div>
        <div v-if="literalResults.length" class="hit-list">
          <div v-for="hit in literalResults" :key="hit.chunk_id" class="hit-item">
            <div class="hit-head">
              <strong>{{ hit.filename }} · #{{ hit.sequence }}</strong>
            </div>
            <p class="chunk-body">{{ hit.content }}</p>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped lang="less">
.chunks-retrieval-grid {
  display: grid;
  grid-template-columns: 1.15fr 0.85fr;
  gap: 16px;
}
.panel-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.panel-card {
  padding: 16px 18px;
  border-radius: var(--app-radius-lg);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-container);
  h3 {
    margin: 0 0 12px;
    font-size: 14.5px;
    font-weight: 600;
  }
}
.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
  h3 { margin: 0; }
}
.source-select { width: 260px; }
.chunk-list, .hit-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 540px;
  overflow-y: auto;
}
.chunk-item, .hit-item {
  padding: 12px;
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
  border: 1px solid var(--td-component-stroke);
}
.chunk-item-head, .hit-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}
.score-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.meta-text {
  font-size: 11.5px;
  color: var(--td-text-color-placeholder);
}
.chunk-body {
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
  color: var(--td-text-color-secondary);
  white-space: pre-wrap;
}
.opt-in {
  margin-bottom: 10px;
  display: block;
}
.search-row {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}
.parent-box {
  margin-top: 8px;
  font-size: 12.5px;
  color: var(--td-text-color-secondary);
  summary { cursor: pointer; color: var(--td-brand-color); font-weight: 500; }
  p { margin: 6px 0 0; white-space: pre-wrap; }
}
.pager {
  margin-top: 12px;
  display: flex;
  justify-content: center;
  gap: 8px;
}
@media (max-width: 960px) {
  .chunks-retrieval-grid { grid-template-columns: 1fr; }
}
</style>
