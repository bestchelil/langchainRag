<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import {
  extractGraphTextRelation,
  fabriGraphTags,
  fabriGraphText,
  getGraphConfig,
  updateGraphConfig,
} from "@/api/knowledge-base";
import type {
  GraphConfig,
  GraphExtractNodeExample,
  GraphExtractRelationExample,
} from "@/types/api";
import { ApiError } from "@/utils/request";

const props = defineProps<{
  visible: boolean;
  kbId: string;
}>();

const emit = defineEmits<{
  "update:visible": [val: boolean];
  saved: [cfg: GraphConfig];
}>();

const loading = ref(false);
const saving = ref(false);
const generatingTags = ref(false);
const generatingText = ref(false);
const extracting = ref(false);

const cfg = ref<GraphConfig | null>(null);
const graphEnabled = ref(false);
const extractionMode = ref<"single_stage" | "two_stage">("single_stage");
const graphHops = ref(2);
const ratioPct = ref(30);
const entityTypes = ref<string[]>([]);
const availableEntityTypes = ref<string[]>([]);
const tags = ref<string[]>(["Author", "Alias"]);
const sampleText = ref("");
const nodes = ref<GraphExtractNodeExample[]>([]);
const relations = ref<GraphExtractRelationExample[]>([]);
const customInstructions = ref("");

const backendLabel = computed(() =>
  cfg.value?.graph_backend === "neo4j" ? "Neo4j + APOC" : "MySQL 邻接表 + 证据索引",
);

const tagOptions = computed(() =>
  Array.from(
    new Set([
      ...tags.value,
      "Content",
      "Culture",
      "Person",
      "Event",
      "Time",
      "Location",
      "Work",
      "Author",
      "Alias",
      "Relation",
      "Attribute",
      "DependsOn",
      "Uses",
      "Supports",
      "Contains",
    ]),
  ).map((v) => ({ label: v, value: v })),
);

async function load() {
  loading.value = true;
  try {
    const data = await getGraphConfig(props.kbId);
    cfg.value = data;
    graphEnabled.value = Boolean(data.graph_enabled);
    extractionMode.value = data.extraction_mode === "two_stage" ? "two_stage" : "single_stage";
    graphHops.value = data.graph_hops ?? 2;
    ratioPct.value = Math.round((data.graph_chunk_ratio ?? 0.3) * 100);
    entityTypes.value = [...(data.entity_types ?? [])];
    availableEntityTypes.value = [...(data.available_entity_types ?? [])];
    tags.value = [...(data.tags ?? ["Author", "Alias"])];
    sampleText.value = data.text ?? "";
    nodes.value = (data.nodes ?? []).map((n) => ({
      name: n.name,
      attributes: [...(n.attributes ?? [])],
    }));
    relations.value = (data.relations ?? []).map((r) => ({ ...r }));
    customInstructions.value = data.custom_instructions ?? "";
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载图谱配置失败");
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.visible,
  (open) => {
    if (open) void load();
  },
);

async function handleGenerateTags() {
  generatingTags.value = true;
  try {
    const res = await fabriGraphTags(props.kbId);
    tags.value = res.tags;
    MessagePlugin.success(`已生成 ${res.tags.length} 个推荐关系标签`);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "生成标签失败");
  } finally {
    generatingTags.value = false;
  }
}

async function handleGenerateText() {
  generatingText.value = true;
  try {
    const res = await fabriGraphText(props.kbId, tags.value);
    sampleText.value = res.text;
    MessagePlugin.success("已生成示例文本");
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "生成示例文本失败");
  } finally {
    generatingText.value = false;
  }
}

async function handleTrialExtract() {
  if (!sampleText.value.trim()) {
    MessagePlugin.warning("请先填写或生成示例文本");
    return;
  }
  if (!tags.value.length) {
    MessagePlugin.warning("请至少保留一个关系标签");
    return;
  }
  extracting.value = true;
  try {
    const res = await extractGraphTextRelation(props.kbId, {
      text: sampleText.value.trim(),
      tags: tags.value,
      custom_instructions: customInstructions.value.trim(),
    });
    nodes.value = res.nodes ?? [];
    relations.value = res.relations ?? [];
    MessagePlugin.success(`试提取完成：${nodes.value.length} 实体 / ${relations.value.length} 关系`);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "试提取失败");
  } finally {
    extracting.value = false;
  }
}

function removeNode(idx: number) {
  const removed = nodes.value[idx];
  nodes.value.splice(idx, 1);
  if (removed) {
    relations.value = relations.value.filter(
      (r) => r.node1 !== removed.name && r.node2 !== removed.name,
    );
  }
}

function removeRelation(idx: number) {
  relations.value.splice(idx, 1);
}

async function handleSave() {
  saving.value = true;
  try {
    const ratio = Math.max(0.05, Math.min(1, ratioPct.value / 100));
    const saved = await updateGraphConfig(props.kbId, {
      graph_enabled: graphEnabled.value,
      extraction_mode: extractionMode.value,
      entity_types: entityTypes.value,
      graph_hops: graphHops.value,
      graph_chunk_ratio: ratio,
      tags: tags.value,
      text: sampleText.value,
      nodes: nodes.value,
      relations: relations.value,
      custom_instructions: customInstructions.value,
    });
    cfg.value = saved;
    MessagePlugin.success(
      `图谱配置已保存（${extractionMode.value === "single_stage" ? "WeKnora 单阶段" : "两阶段"} · 每篇上限 ${Math.round(ratio * 100)}%）`,
    );
    emit("saved", saved);
    emit("update:visible", false);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "保存图谱配置失败");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <t-drawer
    :visible="visible"
    header="知识图谱抽取配置（ExtractConfig）"
    size="580px"
    placement="right"
    :confirm-btn="{ content: '保存配置', loading: saving }"
    @update:visible="(v: boolean) => emit('update:visible', v)"
    @confirm="handleSave"
  >
    <t-loading :loading="loading">
      <div class="cfg-body">
        <div class="backend-banner">
          <span>当前图谱存储后端</span>
          <t-tag :theme="cfg?.graph_backend === 'neo4j' ? 'success' : 'primary'" variant="light" size="small">
            {{ backendLabel }}
          </t-tag>
        </div>

        <t-form label-align="top">
          <t-form-item label="启用知识图谱抽取与检索">
            <t-switch v-model="graphEnabled" />
          </t-form-item>

          <div class="cfg-row-2">
            <t-form-item label="抽取模式">
              <t-radio-group v-model="extractionMode" variant="default-filled" size="small">
                <t-radio-button value="single_stage">WeKnora 单阶段</t-radio-button>
                <t-radio-button value="two_stage">两阶段 (PMI)</t-radio-button>
              </t-radio-group>
            </t-form-item>
            <t-form-item label="多跳扩展深度 (hops)">
              <t-input-number v-model="graphHops" :min="1" :max="3" style="width: 120px" />
            </t-form-item>
          </div>

          <t-form-item label="每篇文档均匀抽样上限比例 (%) — 保留用于测试成本控制">
            <t-input-number
              v-model="ratioPct"
              :min="5"
              :max="100"
              :step="5"
              suffix="%"
              style="width: 164px"
            />
          </t-form-item>

          <template v-if="extractionMode === 'single_stage'">
            <t-form-item label="领域自定义抽取指令（custom_instructions）">
              <t-textarea
                v-model="customInstructions"
                :maxlength="4000"
                :autosize="{ minRows: 2, maxRows: 6 }"
                placeholder="例如：重点抽取芯片型号、GPIO 引脚、外设协议、寄存器及函数 API 之间的依赖与配置关系；忽略代码转义符与目录页。"
              />
            </t-form-item>

            <t-form-item label="关系类型标签（tags，支持自定义输入回车）">
              <div class="inline-row">
                <t-select
                  v-model="tags"
                  multiple
                  creatable
                  filterable
                  clearable
                  :options="tagOptions"
                  placeholder="输入或选择关系类型，如 Supports / Uses / Alias"
                  style="flex: 1"
                />
                <t-button variant="outline" :loading="generatingTags" @click="handleGenerateTags">
                  随机生成标签
                </t-button>
              </div>
            </t-form-item>

            <t-form-item label="Few-shot 示例文本（text）">
              <t-textarea
                v-model="sampleText"
                :maxlength="5000"
                :autosize="{ minRows: 3, maxRows: 7 }"
                placeholder="填写一段代表性文档片段，或点击下方按钮生成并试提取实体/关系示例"
              />
              <div class="wizard-actions">
                <t-button variant="outline" size="small" :loading="generatingText" @click="handleGenerateText">
                  生成示例文本
                </t-button>
                <t-button theme="primary" variant="outline" size="small" :loading="extracting" @click="handleTrialExtract">
                  试提取实体与关系
                </t-button>
              </div>
            </t-form-item>

            <div v-if="nodes.length || relations.length" class="preview-panel">
              <div class="preview-title">
                示例节点 ({{ nodes.length }}) 与关系 ({{ relations.length }})
              </div>
              <div v-if="nodes.length" class="preview-nodes">
                <div v-for="(n, idx) in nodes" :key="`n-${idx}`" class="preview-node-chip">
                  <div>
                    <strong>{{ n.name }}</strong>
                    <div v-if="n.attributes?.length" class="attr-text">
                      {{ n.attributes.join(" · ") }}
                    </div>
                  </div>
                  <t-button size="small" variant="text" theme="danger" @click="removeNode(idx)">删除</t-button>
                </div>
              </div>
              <div v-if="relations.length" class="preview-rels">
                <div v-for="(r, idx) in relations" :key="`r-${idx}`" class="preview-rel-row">
                  <span>{{ r.node1 }} —[<strong>{{ r.type }}</strong>]→ {{ r.node2 }}</span>
                  <t-button size="small" variant="text" theme="danger" @click="removeRelation(idx)">删除</t-button>
                </div>
              </div>
            </div>
          </template>

          <t-form-item v-else label="允许抽取的实体类型（两阶段模式）">
            <t-checkbox-group
              v-model="entityTypes"
              :options="availableEntityTypes"
              class="entity-type-group"
            />
          </t-form-item>
        </t-form>
      </div>
    </t-loading>
  </t-drawer>
</template>

<style scoped lang="less">
.cfg-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.backend-banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 12px;
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
  font-size: 13px;
}
.cfg-row-2 {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
}
.inline-row {
  display: flex;
  gap: 8px;
  width: 100%;
  align-items: center;
}
.wizard-actions {
  display: flex;
  gap: 8px;
  margin-top: 8px;
}
.preview-panel {
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-md);
  padding: 10px 12px;
  background: var(--td-bg-color-secondarycontainer);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.preview-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
}
.preview-nodes,
.preview-rels {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.preview-node-chip,
.preview-rel-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--app-radius-sm);
  background: var(--td-bg-color-container);
  border: 1px solid var(--td-component-stroke);
  font-size: 12.5px;
}
.attr-text {
  font-size: 11.5px;
  color: var(--td-text-color-secondary);
  margin-top: 2px;
}
.entity-type-group {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
