<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import {
  getGraphConfig,
  getGraphOverview,
  rebuildGraph,
  searchGraph,
  updateGraphConfig,
} from "@/api/knowledge-base";
import EmptyState from "@/components/EmptyState.vue";
import type {
  GraphConfig,
  GraphEntityNode,
  GraphRelationEdge,
  GraphSearchResponse,
} from "@/types/api";
import { ApiError } from "@/utils/request";

const props = defineProps<{ kbId: string }>();

const loading = ref(false);
const entities = ref<GraphEntityNode[]>([]);
const relations = ref<GraphRelationEdge[]>([]);
const stats = ref<{ total_entities: number; total_relations: number }>({
  total_entities: 0,
  total_relations: 0,
});
const filterQuery = ref("");
const searchQuery = ref("");
const searching = ref(false);
const isSearchMode = ref(false);
const searchChunks = ref<GraphSearchResponse["source_chunks"]>([]);
const selectedNodeId = ref<string | null>(null);

const configOpen = ref(false);
const graphConfig = ref<GraphConfig | null>(null);
const savingConfig = ref(false);
const rebuilding = ref(false);

interface PositionedNode {
  id: string;
  label: string;
  type: string;
  desc?: string;
  degree: number;
  chunkCount: number;
  x: number;
  y: number;
}
interface PositionedEdge {
  id: string;
  sourceId: string;
  targetId: string;
  sourceName: string;
  targetName: string;
  label: string;
  weight: number;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  mx: number;
  my: number;
}

const layoutNodes = computed<PositionedNode[]>(() => {
  const rawNodes = entities.value.map((e) => ({
    id: e.id,
    label: e.name,
    type: e.entity_type,
    desc: e.description,
    degree: e.degree ?? 0,
    chunkCount: e.source_chunk_count ?? e.source_chunk_ids?.length ?? 0,
  }));
  const count = rawNodes.length;
  if (!count) return [];
  const cx = 360;
  const cy = 220;
  const rx = Math.min(270, 90 + count * 9);
  const ry = Math.min(175, 70 + count * 6);
  return rawNodes.slice(0, 48).map((n, i) => {
    const angle = (i / Math.min(count, 48)) * Math.PI * 2 - Math.PI / 2;
    const ring = i % 2 === 0 ? 1 : 0.65;
    return {
      ...n,
      x: cx + Math.cos(angle) * rx * ring,
      y: cy + Math.sin(angle) * ry * ring,
    };
  });
});

const layoutEdges = computed<PositionedEdge[]>(() => {
  const byId = new Map(layoutNodes.value.map((n) => [n.id, n]));
  return relations.value
    .map((r) => {
      const a = byId.get(r.source_entity_id);
      const b = byId.get(r.target_entity_id);
      if (!a || !b) return null;
      return {
        id: r.id,
        sourceId: r.source_entity_id,
        targetId: r.target_entity_id,
        sourceName: r.source_name || a.label,
        targetName: r.target_name || b.label,
        label: r.relation_type,
        weight: r.weight,
        x1: a.x,
        y1: a.y,
        x2: b.x,
        y2: b.y,
        mx: (a.x + b.x) / 2,
        my: (a.y + b.y) / 2,
      };
    })
    .filter((x): x is PositionedEdge => x !== null);
});

const activeNode = computed(() => layoutNodes.value.find((n) => n.id === selectedNodeId.value) ?? null);

const activeNodeEdges = computed(() => {
  if (!activeNode.value) return [];
  const nid = activeNode.value.id;
  return layoutEdges.value.filter((e) => e.sourceId === nid || e.targetId === nid);
});

async function loadGraph() {
  loading.value = true;
  isSearchMode.value = false;
  searchChunks.value = [];
  selectedNodeId.value = null;
  try {
    const res = await getGraphOverview(props.kbId, filterQuery.value || undefined, 80);
    entities.value = res.entities ?? [];
    relations.value = res.relations ?? [];
    stats.value = res.stats ?? {
      total_entities: entities.value.length,
      total_relations: relations.value.length,
    };
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载图谱失败");
  } finally {
    loading.value = false;
  }
}

async function runGraphSearch() {
  if (!searchQuery.value.trim()) {
    await loadGraph();
    return;
  }
  searching.value = true;
  selectedNodeId.value = null;
  try {
    const res = await searchGraph(props.kbId, { query: searchQuery.value.trim(), hops: 2 });
    entities.value = res.entities ?? [];
    relations.value = res.relations ?? [];
    searchChunks.value = res.source_chunks ?? [];
    isSearchMode.value = true;
    MessagePlugin.success(
      `召回 ${entities.value.length} 个实体，${relations.value.length} 条关系，${searchChunks.value.length} 条关联切片`,
    );
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "图谱检索失败");
  } finally {
    searching.value = false;
  }
}

async function openConfig() {
  configOpen.value = true;
  try {
    graphConfig.value = await getGraphConfig(props.kbId);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载图谱配置失败");
  }
}

async function saveConfig() {
  if (!graphConfig.value) return;
  savingConfig.value = true;
  try {
    await updateGraphConfig(props.kbId, {
      graph_enabled: graphConfig.value.graph_enabled,
      entity_types: graphConfig.value.entity_types,
      graph_hops: graphConfig.value.graph_hops,
    });
    MessagePlugin.success("图谱配置已更新");
    configOpen.value = false;
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "保存图谱配置失败");
  } finally {
    savingConfig.value = false;
  }
}

function handleRebuild() {
  const dlg = DialogPlugin.confirm({
    header: "重建知识图谱",
    body: "将调用大模型对当前知识库全部分块重新抽取实体与关系（会产生模型费用）。确认执行吗？",
    confirmBtn: "确认重建",
    onConfirm: async () => {
      rebuilding.value = true;
      try {
        await rebuildGraph(props.kbId);
        MessagePlugin.success("知识图谱重建完成");
        dlg.destroy();
        await loadGraph();
      } catch (err) {
        MessagePlugin.error(err instanceof ApiError ? err.message : "图谱重建失败");
      } finally {
        rebuilding.value = false;
      }
    },
  });
}

onMounted(() => void loadGraph());
</script>

<template>
  <div class="graph-view">
    <div class="toolbar">
      <div class="toolbar-left">
        <t-tag theme="primary" variant="light">
          实体 {{ stats.total_entities }} · 关系 {{ stats.total_relations }}
        </t-tag>
        <t-input
          v-model="filterQuery"
          placeholder="按实体名过滤…"
          clearable
          class="filter-box"
          @enter="loadGraph"
          @clear="loadGraph"
        />
        <t-input
          v-model="searchQuery"
          placeholder="多跳图谱检索测试…"
          clearable
          class="search-box"
          @enter="runGraphSearch"
          @clear="loadGraph"
        />
        <t-button variant="outline" :loading="searching" @click="runGraphSearch">子图检索</t-button>
        <t-button v-if="isSearchMode" variant="text" @click="loadGraph">返回全览</t-button>
      </div>
      <div class="toolbar-right">
        <t-button variant="outline" @click="openConfig">图谱配置</t-button>
        <t-button variant="outline" :loading="rebuilding" @click="handleRebuild">重建图谱</t-button>
        <t-button variant="outline" :loading="loading" @click="loadGraph">刷新</t-button>
      </div>
    </div>

    <t-loading :loading="loading">
      <EmptyState
        v-if="layoutNodes.length === 0"
        icon="share"
        title="暂无知识图谱数据"
        description="上传并开启图谱抽取，或点击右上角「重建图谱」生成实体关系网络"
      />
      <div v-else class="graph-stage">
        <svg class="graph-canvas" viewBox="0 0 720 440">
          <g class="edges">
            <g
              v-for="e in layoutEdges"
              :key="e.id"
              :class="{
                'edge-highlighted':
                  selectedNodeId && (e.sourceId === selectedNodeId || e.targetId === selectedNodeId),
              }"
            >
              <line
                :x1="e.x1"
                :y1="e.y1"
                :x2="e.x2"
                :y2="e.y2"
                class="edge-line"
              />
              <text
                v-if="layoutEdges.length <= 36 || (selectedNodeId && (e.sourceId === selectedNodeId || e.targetId === selectedNodeId))"
                :x="e.mx"
                :y="e.my - 3"
                text-anchor="middle"
                class="edge-label"
              >
                {{ e.label.slice(0, 10) }}
              </text>
            </g>
          </g>
          <g class="nodes">
            <g
              v-for="n in layoutNodes"
              :key="n.id"
              class="node-group"
              :class="{ 'is-selected': selectedNodeId === n.id }"
              @click="selectedNodeId = selectedNodeId === n.id ? null : n.id"
            >
              <circle :cx="n.x" :cy="n.y" r="14" class="node-circle" />
              <text :x="n.x" :y="n.y + 26" text-anchor="middle" class="node-label">
                {{ n.label.slice(0, 14) }}
              </text>
            </g>
          </g>
        </svg>

        <aside v-if="activeNode" class="node-inspector">
          <div class="inspector-head">
            <strong>{{ activeNode.label }}</strong>
            <t-tag size="small" theme="primary" variant="light">{{ activeNode.type }}</t-tag>
          </div>
          <div class="inspector-meta">
            <span>关联边 {{ activeNode.degree }}</span>
            <span>证据切片 {{ activeNode.chunkCount }}</span>
          </div>
          <p>{{ activeNode.desc || "暂无描述" }}</p>
          <ul v-if="activeNodeEdges.length" class="inspector-edges">
            <li v-for="ed in activeNodeEdges.slice(0, 6)" :key="ed.id">
              {{ ed.sourceName }} —[{{ ed.label }}]→ {{ ed.targetName }}
            </li>
          </ul>
        </aside>
      </div>
    </t-loading>

    <div v-if="isSearchMode && searchChunks.length" class="chunk-evidence-box">
      <div class="chunk-evidence-title">子图关联原文证据切片 ({{ searchChunks.length }})</div>
      <div class="chunk-evidence-grid">
        <div v-for="sc in searchChunks" :key="sc.chunk_id" class="chunk-evidence-card">
          <div class="chunk-evidence-head">
            <strong>{{ sc.filename || "来源文档" }}</strong>
            <t-tag v-if="sc.page" size="small" variant="light">第 {{ sc.page }} 页</t-tag>
          </div>
          <p>{{ sc.content }}</p>
        </div>
      </div>
    </div>

    <t-dialog
      v-model:visible="configOpen"
      header="GraphRAG 配置"
      width="480px"
      :confirm-btn="{ content: '保存', loading: savingConfig }"
      @confirm="saveConfig"
    >
      <t-form v-if="graphConfig" layout="vertical">
        <t-form-item label="启用知识图谱抽取与检索">
          <t-switch v-model="graphConfig.graph_enabled" />
        </t-form-item>
        <t-form-item label="多跳扩展深度 (hops)">
          <t-input-number v-model="graphConfig.graph_hops" :min="1" :max="3" />
        </t-form-item>
        <t-form-item label="允许抽取的实体类型">
          <t-checkbox-group v-model="graphConfig.entity_types" :options="graphConfig.available_entity_types" />
        </t-form-item>
      </t-form>
    </t-dialog>
  </div>
</template>

<style scoped lang="less">
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}
.toolbar-left, .toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.filter-box { width: 160px; }
.search-box { width: 200px; }
.graph-stage {
  position: relative;
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-lg);
  background: var(--td-bg-color-secondarycontainer);
  overflow: hidden;
}
.graph-canvas {
  width: 100%;
  height: 440px;
  display: block;
}
.edge-line {
  stroke: var(--td-component-border);
  stroke-width: 1.2;
}
.edge-label {
  font-size: 9.5px;
  fill: var(--td-text-color-placeholder);
  pointer-events: none;
}
.edge-highlighted {
  .edge-line {
    stroke: var(--td-brand-color);
    stroke-width: 2;
  }
  .edge-label {
    fill: var(--td-brand-color);
    font-weight: 600;
  }
}
.node-group {
  cursor: pointer;
  .node-circle {
    fill: var(--td-bg-color-container);
    stroke: var(--td-brand-color);
    stroke-width: 2;
    transition: fill 0.15s ease;
  }
  .node-label {
    font-size: 11px;
    fill: var(--td-text-color-secondary);
  }
  &.is-selected .node-circle {
    fill: var(--td-brand-color);
  }
}
.node-inspector {
  position: absolute;
  right: 16px;
  bottom: 16px;
  width: 300px;
  padding: 14px;
  border-radius: var(--app-radius-lg);
  background: var(--td-bg-color-container);
  border: 1px solid var(--td-component-stroke);
  box-shadow: var(--td-shadow-2);
  p { margin: 8px 0 0; font-size: 12.5px; color: var(--td-text-color-secondary); }
}
.inspector-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.inspector-meta {
  display: flex;
  gap: 12px;
  margin-top: 6px;
  font-size: 11.5px;
  color: var(--td-text-color-placeholder);
}
.inspector-edges {
  margin: 8px 0 0;
  padding-left: 16px;
  font-size: 11.5px;
  color: var(--td-text-color-secondary);
  li { margin-bottom: 3px; }
}
.chunk-evidence-box {
  margin-top: 14px;
}
.chunk-evidence-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
  margin-bottom: 8px;
}
.chunk-evidence-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 10px;
}
.chunk-evidence-card {
  padding: 10px 12px;
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-container);
  p {
    margin: 6px 0 0;
    font-size: 12.5px;
    line-height: 1.55;
    color: var(--td-text-color-secondary);
    white-space: pre-wrap;
  }
}
.chunk-evidence-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12.5px;
}
</style>
