<script setup lang="ts">
import { computed } from "vue";
import EmptyState from "@/components/EmptyState.vue";
import SourceLocation from "@/components/SourceLocation.vue";
import type { AskResponse, ChatCitation, GraphTriple } from "@/types/api";
import { relationExpansion } from "@/utils/sourceMetadata";

const props = defineProps<{
  visible: boolean;
  citations?: ChatCitation[];
  graphTriples?: GraphTriple[];
  askResult?: AskResponse | null;
}>();

const CHANNEL_LABEL: Record<string, string> = {
  dense: "向量",
  sparse: "BM25",
  graph: "图谱",
  literal: "字面",
  neighbor: "邻接",
};

const emit = defineEmits<{ close: [] }>();

const parentBlocks = computed(() => {
  const blocks = props.askResult?.context_blocks ?? [];
  const normal: typeof blocks = [];
  const related: Array<{
    block: (typeof blocks)[number];
    relation: NonNullable<ReturnType<typeof relationExpansion>>;
  }> = [];
  for (const b of blocks) {
    const rel = relationExpansion(b.source_metadata);
    if (rel) related.push({ block: b, relation: rel });
    else normal.push(b);
  }
  return { normal, related };
});
</script>

<template>
  <aside v-if="visible" class="ref-drawer">
    <div class="ref-head">
      <strong>引用出处与检索上下文</strong>
      <t-button variant="text" size="small" shape="square" @click="emit('close')">
        <t-icon name="close" size="16px" />
      </t-button>
    </div>

    <div class="ref-body">
      <!-- /api/ask 的结构化上下文（父块 / 关系扩展 / 命中子块） -->
      <template v-if="askResult">
        <div class="ref-section">
          <h4>命中父块 ({{ parentBlocks.normal.length }}) · {{ askResult.context_chars }}/{{ askResult.budget_chars }} 字符</h4>
          <div v-for="(blk, i) in parentBlocks.normal" :key="i" class="ref-card">
            <div class="ref-card-head">
              <strong>{{ blk.filename ?? "关联文档" }} · 父块 #{{ blk.parent_seq + 1 }}</strong>
              <t-tag v-if="blk.truncated" size="small" theme="warning" variant="light">已截断</t-tag>
            </div>
            <SourceLocation :location="blk" />
            <p>{{ blk.content }}</p>
          </div>
        </div>

        <div v-if="parentBlocks.related.length" class="ref-section">
          <h4>关系补充上下文 ({{ parentBlocks.related.length }})</h4>
          <div v-for="({ block, relation }, i) in parentBlocks.related" :key="i" class="ref-card">
            <div class="ref-card-head">
              <strong>{{ block.filename ?? "关联文档" }} · 相关子块 #{{ relation.relatedChildSeq + 1 }}</strong>
              <t-tag v-if="relation.edge" size="small" variant="outline">{{ relation.edge.kind }}</t-tag>
            </div>
            <SourceLocation :location="block" />
            <p>{{ block.content }}</p>
          </div>
        </div>

        <div class="ref-section">
          <h4>命中子块 ({{ askResult.sources.length }})</h4>
          <div v-for="(src, i) in askResult.sources" :key="i" class="ref-card">
            <div class="ref-card-head">
              <strong>#{{ src.rank }} {{ src.filename ?? "关联文档" }}</strong>
              <t-tag size="small" theme="primary" variant="light">RRF {{ src.rrf_score.toFixed(4) }}</t-tag>
            </div>
            <div class="score-line">
              <span>父块 #{{ src.parent_seq + 1 }} · 子块 #{{ src.seq + 1 }}</span>
              <span v-if="src.dense_score != null">向量 {{ src.dense_score.toFixed(3) }}</span>
              <span v-if="src.sparse_score != null">BM25 {{ src.sparse_score.toFixed(2) }}</span>
            </div>
            <SourceLocation :location="src" />
            <p>{{ src.content }}</p>
          </div>
        </div>
      </template>

      <!-- RAG / Agent 检索引用 Citations + GraphRAG 三元组双溯源 -->
      <template v-else-if="(citations && citations.length) || (graphTriples && graphTriples.length)">
        <div v-if="graphTriples && graphTriples.length" class="ref-section">
          <h4>知识图谱关联三元组 ({{ graphTriples.length }})</h4>
          <div v-for="(t, i) in graphTriples" :key="t.id || i" class="ref-card graph-triple-card">
            <div class="triple-row">
              <span class="triple-node">{{ t.source }}</span>
              <span class="triple-rel">—[{{ t.relation }}]→</span>
              <span class="triple-node">{{ t.target }}</span>
            </div>
            <div v-if="t.weight != null" class="score-line">
              <span>权重 {{ Number(t.weight).toFixed(2) }}</span>
              <span v-if="t.source_chunk_ids?.length">关联切片 {{ t.source_chunk_ids.length }} 条</span>
            </div>
          </div>
        </div>

        <div v-if="citations && citations.length" class="ref-section">
          <h4>检索引用出处 ({{ citations.length }})</h4>
          <div v-for="(c, i) in citations" :key="i" class="ref-card">
            <div class="ref-card-head">
              <strong>
                <template v-if="c.index">#{{ c.index }} </template>{{ c.filename || c.chunk_id }}
              </strong>
              <t-tag v-if="c.page" size="small" theme="primary" variant="light">第 {{ c.page }} 页</t-tag>
            </div>
            <div v-if="c.retrieval_channels?.length" class="channel-tags">
              <t-tag
                v-for="ch in c.retrieval_channels"
                :key="ch"
                size="small"
                :theme="ch === 'graph' ? 'success' : 'default'"
                variant="light"
              >
                {{ CHANNEL_LABEL[ch] || ch }}
              </t-tag>
            </div>
            <div
              v-if="c.score != null || c.rrf_score != null || c.dense_score != null || c.sparse_score != null || c.graph_score != null"
              class="score-line"
            >
              <span v-if="c.score != null">综合 {{ c.score.toFixed(3) }}</span>
              <span v-if="c.rrf_score != null">RRF {{ c.rrf_score.toFixed(4) }}</span>
              <span v-if="c.dense_score != null">向量 {{ c.dense_score.toFixed(3) }}</span>
              <span v-if="c.sparse_score != null">BM25 {{ c.sparse_score.toFixed(2) }}</span>
              <span v-if="c.graph_score != null">图谱 {{ c.graph_score.toFixed(3) }}</span>
            </div>
            <p v-if="c.content">{{ c.content }}</p>
            <details v-if="c.parent_content && c.parent_content !== c.content" class="parent-box">
              <summary>展开所属父块完整上下文</summary>
              <p>{{ c.parent_content }}</p>
            </details>
            <div class="chunk-id">chunk_id: {{ c.chunk_id }}</div>
          </div>
        </div>
      </template>

      <EmptyState v-else icon="book" title="暂无引用出处" description="点击任意一条助手回答即可在此查看它的来源证据" />
    </div>
  </aside>
</template>

<style scoped lang="less">
.ref-drawer {
  width: min(390px, 90vw);
  flex-shrink: 0;
  height: 100%;
  border-left: 1px solid var(--td-component-border);
  background: var(--td-bg-color-page);
  display: flex;
  flex-direction: column;
}
.ref-head {
  height: var(--app-chat-header-height, 54px);
  padding: 0 14px 0 18px;
  border-bottom: 1px solid var(--td-component-stroke);
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13.5px;
  strong {
    font-weight: 800;
  }
}
.ref-body {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.ref-section h4 {
  margin: 0 0 10px;
  font-size: 12px;
  font-weight: 800;
  color: var(--td-text-color-primary);
  padding-bottom: 6px;
  border-bottom: 1px solid var(--td-component-stroke);
}
.ref-card {
  padding: 10px 0 12px;
  border-bottom: 1px solid var(--td-component-stroke);
  &:last-child {
    border-bottom: 0;
  }
  p {
    margin: 6px 0 0;
    font-size: 12.5px;
    line-height: 1.65;
    color: var(--td-text-color-secondary);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
}
.ref-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
}
.score-line {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 4px;
  font-family: var(--app-font-family-mono);
  font-size: 10.5px;
  color: var(--td-text-color-placeholder);
  font-variant-numeric: tabular-nums;
}
.chunk-id {
  margin-top: 5px;
  font-size: 10.5px;
  font-family: var(--app-font-family-mono);
  color: var(--td-text-color-placeholder);
  word-break: break-all;
}
.parent-box {
  margin-top: 6px;
  font-size: 12px;
  color: var(--td-text-color-secondary);
  summary {
    cursor: pointer;
    color: var(--rh-ink);
    font-weight: 700;
    text-decoration: underline;
    text-decoration-color: var(--rh-accent);
    text-decoration-thickness: 2px;
    text-underline-offset: 3px;
    display: inline-block;
  }
}
.channel-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
}
.graph-triple-card {
  padding: 10px 12px;
  margin-bottom: 6px;
  border: 1px solid var(--rh-hairline);
  background: var(--rh-card);
}
.triple-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
}
.triple-node {
  font-weight: 700;
  color: var(--rh-ink);
}
.triple-rel {
  font-family: var(--app-font-family-mono);
  font-size: 11px;
  color: var(--rh-ink);
  background: var(--rh-accent-soft);
  padding: 1px 5px;
}
</style>
