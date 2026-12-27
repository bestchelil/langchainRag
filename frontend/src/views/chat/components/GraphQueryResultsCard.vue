<script setup lang="ts">
import { ref } from "vue";

interface GraphConfigBrief {
  nodes?: string[];
  relations?: string[];
}

interface GraphResultRow {
  result_index: number;
  chunk_id: string;
  knowledge_title?: string;
  page?: number | null;
  score: number;
  relevance_level?: string;
  content: string;
}

interface GraphTripleRow {
  source?: string;
  relation?: string;
  target?: string;
  weight?: number;
}

defineProps<{
  data: {
    graph_config?: GraphConfigBrief;
    entity_count?: number;
    triple_count?: number;
    count?: number;
    triples?: GraphTripleRow[];
    results?: GraphResultRow[];
  };
}>();

const expandedIds = ref<string[]>([]);

function toggle(chunkId: string) {
  const idx = expandedIds.value.indexOf(chunkId);
  if (idx >= 0) expandedIds.value.splice(idx, 1);
  else expandedIds.value.push(chunkId);
}

function relevanceLabel(level?: string): string {
  switch (level) {
    case "High Relevance":
      return "高相关";
    case "Medium Relevance":
      return "中相关";
    case "Low Relevance":
      return "低相关";
    default:
      return "图谱关联";
  }
}
</script>

<template>
  <div class="graph-query-results">
    <div v-if="data.graph_config && (data.graph_config.nodes?.length || data.graph_config.relations?.length)" class="stats-card">
      <div class="stats-title">图谱检索配置</div>
      <div v-if="data.graph_config.nodes?.length" class="info-field">
        <span class="field-label">实体类型：</span>
        <span class="field-value">{{ data.graph_config.nodes.join(", ") }}</span>
      </div>
      <div v-if="data.graph_config.relations?.length" class="info-field">
        <span class="field-label">关系标签：</span>
        <span class="field-value">{{ data.graph_config.relations.join(", ") }}</span>
      </div>
    </div>

    <div v-if="data.triples?.length" class="triples-card">
      <div class="results-header">
        命中实体 {{ data.entity_count ?? 0 }} · 关系三元组 {{ data.triple_count ?? data.triples.length }}
      </div>
      <div class="triple-chips">
        <span v-for="(t, i) in data.triples" :key="i" class="triple-pill">
          {{ t.source }} —[{{ t.relation }}]→ {{ t.target }}
        </span>
      </div>
    </div>

    <div v-if="data.results?.length" class="results-list">
      <div class="results-header">图谱回捞证据切片 ({{ data.count ?? data.results.length }})</div>
      <div v-for="r in data.results" :key="r.chunk_id" class="result-card">
        <div class="result-header" @click="toggle(r.chunk_id)">
          <div class="result-title">
            <span class="result-index">#{{ r.result_index }}</span>
            <t-tag size="small" theme="success" variant="light">{{ relevanceLabel(r.relevance_level) }}</t-tag>
            <span class="knowledge-title">{{ r.knowledge_title || "来源文档" }}</span>
            <t-tag v-if="r.page" size="small" variant="outline">P{{ r.page }}</t-tag>
          </div>
          <div class="result-meta">
            <span class="score">{{ Math.round((r.score || 0) * 100) }}%</span>
            <span class="expand-icon" :class="{ expanded: expandedIds.includes(r.chunk_id) }">▶</span>
          </div>
        </div>
        <div v-if="expandedIds.includes(r.chunk_id)" class="result-content">
          {{ r.content }}
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped lang="less">
.graph-query-results {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 6px;
}
.stats-card,
.triples-card {
  padding: 8px 10px;
  border-radius: var(--app-radius-sm);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
  font-size: 12px;
}
.stats-title,
.results-header {
  font-weight: 600;
  color: var(--td-text-color-primary);
  margin-bottom: 4px;
  font-size: 12px;
}
.info-field {
  color: var(--td-text-color-secondary);
  line-height: 1.5;
}
.field-label {
  color: var(--td-text-color-placeholder);
}
.triple-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.triple-pill {
  font-size: 11px;
  font-family: var(--app-font-family-mono);
  padding: 2px 7px;
  background: var(--rh-accent-soft);
  border: 1px solid var(--rh-hairline-strong);
  color: var(--rh-ink);
}
.results-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.result-card {
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-container);
}
.result-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  cursor: pointer;
}
.result-title {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex-wrap: wrap;
}
.result-index {
  font-weight: 600;
  color: var(--td-brand-color);
  font-size: 12px;
}
.knowledge-title {
  font-size: 12px;
  color: var(--td-text-color-primary);
}
.result-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--td-text-color-secondary);
}
.expand-icon {
  display: inline-block;
  font-size: 10px;
  transition: transform 0.15s;
  &.expanded {
    transform: rotate(90deg);
  }
}
.result-content {
  padding: 8px 10px;
  border-top: 1px solid var(--td-component-stroke);
  font-size: 12px;
  line-height: 1.55;
  color: var(--td-text-color-secondary);
  white-space: pre-wrap;
}
</style>
