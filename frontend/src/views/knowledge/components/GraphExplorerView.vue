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
import { getWikiGraph } from "@/api/wiki";
import EmptyState from "@/components/EmptyState.vue";
import type { GraphConfig, GraphEntityNode, GraphRelationEdge, WikiGraphResponse } from "@/types/api";
import { ApiError } from "@/utils/request";

const props = defineProps<{ kbId: string }>();

const graphMode = ref<"entity" | "wiki">("entity");
const loading = ref(false);
const entities = ref<GraphEntityNode[]>([]);
const relations = ref<GraphRelationEdge[]>([]);
const wikiGraph = ref<WikiGraphResponse | null>(null);
const filterQuery = ref("");
const searchQuery = ref("");
const searching = ref(false);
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
  x: number;
  y: number;
}
interface PositionedEdge {
  id: string;
  label: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

const layoutNodes = computed<PositionedNode[]>(() => {
  const rawNodes =
    graphMode.value === "entity"
      ? entities.value.map((e) => ({ id: e.id, label: e.name, type: e.entity_type, desc: e.description }))
      : (wikiGraph.value?.nodes ?? []).map((n) => ({ id: n.id, label: n.title, type: n.page_type, desc: n.slug }));
  const count = rawNodes.length;
  if (!count) return [];
  const cx = 360;
  const cy = 220;
  const rx = Math.min(260, 90 + count * 9);
  const ry = Math.min(170, 70 + count * 6);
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
  const rawEdges =
    graphMode.value === "entity"
      ? relations.value.map((r) => ({
          id: r.id,
          s: r.source_entity_id,
          t: r.target_entity_id,
          label: r.relation_type,
        }))
      : (wikiGraph.value?.edges ?? []).map((e, i) => ({
          id: `${e.source}-${e.target}-${i}`,
          s: e.source,
          t: e.target,
          label: "wiki-link",
        }));

  return rawEdges
    .map((e) => {
      const a = byId.get(e.s);
      const b = byId.get(e.t);
      if (!a || !b) return null;
      return { id: e.id, label: e.label, x1: a.x, y1: a.y, x2: b.x, y2: b.y };
    })
    .filter((x): x is PositionedEdge => x !== null);
});

const activeNode = computed(() => layoutNodes.value.find((n) => n.id === selectedNodeId.value) ?? null);

async function loadGraph() {
  loading.value = true;
  try {
    if (graphMode.value === "entity") {
      const res = await getGraphOverview(props.kbId, filterQuery.value || undefined, 80);
      entities.value = res.entities ?? [];
      relations.value = res.relations ?? [];
    } else {
      wikiGraph.value = await getWikiGraph(props.kbId, { mode: "overview", limit: 80 });
    }
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载图谱失败");
  } finally {
    loading.value = false;
  }
}

async function runGraphSearch() {
  if (!searchQuery.value.trim()) return;
  searching.value = true;
  try {
    const res = await searchGraph(props.kbId, { query: searchQuery.value.trim(), hops: 2 });
    entities.value = res.entities;
    relations.value = res.relations;
    graphMode.value = "entity";
    MessagePlugin.success(`召回 ${res.entities.length} 个实体，${res.relations.length} 条关系`);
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
        <t-radio-group v-model="graphMode" variant="default-filled" @change="loadGraph">
          <t-radio-button value="entity">实体关系图谱 (GraphRAG)</t-radio-button>
          <t-radio-button value="wiki">Wiki 知识网络</t-radio-button>
        </t-radio-group>
        <t-input
          v-model="searchQuery"
          placeholder="多跳图谱检索测试…"
          class="search-box"
          @enter="runGraphSearch"
        />
        <t-button variant="outline" :loading="searching" @click="runGraphSearch">检索</t-button>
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
            <line
              v-for="e in layoutEdges"
              :key="e.id"
              :x1="e.x1"
              :y1="e.y1"
              :x2="e.x2"
              :y2="e.y2"
              class="edge-line"
            />
          </g>
          <g class="nodes">
            <g
              v-for="n in layoutNodes"
              :key="n.id"
              class="node-group"
              :class="{ 'is-selected': selectedNodeId === n.id }"
              @click="selectedNodeId = n.id"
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
          <p>{{ activeNode.desc || "暂无描述" }}</p>
        </aside>
      </div>
    </t-loading>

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
.search-box { width: 220px; }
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
  width: 280px;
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
</style>
