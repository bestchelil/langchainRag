<script setup lang="ts">
import { computed } from "vue";
import { structuredSource } from "@/shared/sourceMetadata";
import type { SourceLocation } from "@/shared/types/api";

const props = defineProps<{ location: SourceLocation & { source_metadata?: unknown } }>();
const details = computed(() => structuredSource(props.location.source_metadata));

const pageLabel = computed(() => {
  if (details.value?.pages.length) return `第 ${details.value.pages.join("、")} 页`;
  return props.location.page != null && props.location.page > 0
    ? `第 ${props.location.page} 页` : "页码未知";
});

const sectionLabel = computed(() => {
  if (details.value?.titlePath.length) return details.value.titlePath.join(" › ");
  return details.value?.sectionKey ?? "";
});

/** 顶部一行只保留导航必需信息：页码 · 块类型 · 章节。 */
const primary = computed(() =>
  [pageLabel.value, `块类型：${props.location.block_type || "未知"}`, sectionLabel.value].filter(Boolean),
);

/** 其余定位信息（锚点/坐标/行号/策略/关系）折叠进详情，避免铺满一行。 */
const hasExtra = computed(() =>
  Boolean(
    details.value?.atomId ||
    details.value?.strategy ||
    details.value?.lineRange ||
    details.value?.locations.length ||
    details.value?.rows.length ||
    details.value?.relations.length ||
    props.location.anchor_id ||
    props.location.bbox,
  ),
);
</script>

<template>
  <div class="source-location">
    <span class="primary">
      <template v-for="(item, i) in primary" :key="i">
        <span v-if="i > 0" class="sep">·</span>{{ item }}
      </template>
    </span>

    <details v-if="hasExtra" class="extra">
      <summary>来源详情</summary>
      <ul class="facts">
        <li v-if="details?.atomId">原子块：{{ details.atomId }}</li>
        <li v-if="details?.strategy">切分策略：{{ details.strategy }}</li>
        <li v-if="details?.lineRange">代码行：{{ details.lineRange.join("–") }}</li>
        <li v-if="location.anchor_id">锚点：{{ location.anchor_id }}</li>
        <li v-if="location.bbox && !details?.locations.some((item) => item.bbox)">坐标：{{ location.bbox }}</li>
      </ul>
      <ul v-if="details?.locations.length" aria-label="页面坐标">
        <li v-for="(item, i) in details.locations" :key="i">第 {{ item.page }} 页：{{ item.bbox || "无坐标" }}</li>
      </ul>
      <ul v-if="details?.rows.length" aria-label="表格行坐标">
        <li v-for="(row, i) in details.rows" :key="i">
          第 {{ row.page }} 页 · 行索引 {{ row.index }}<template v-if="row.bounds">：{{ row.bounds }}</template>
          <span v-if="row.cells.length">；单元格坐标：{{ row.cells.join("；") }}</span>
        </li>
      </ul>
      <ul v-if="details?.relations.length" aria-label="块间关系">
        <li v-for="(relation, i) in details.relations" :key="i">
          {{ relation.kind }}：{{ relation.source }} → {{ relation.target }}<template v-if="relation.evidence">（{{ relation.evidence }}）</template>
        </li>
      </ul>
      <small>来源信息用于核对；块坐标不代表逐字精确高亮。</small>
    </details>
  </div>
</template>

<style scoped>
.source-location { display: flex; flex-direction: column; gap: 4px; margin-top: 8px; color: var(--text-muted); font-size: .75rem; overflow-wrap: anywhere; }
.source-location .primary { display: flex; flex-wrap: wrap; gap: 6px; }
.source-location .sep { color: var(--text-muted); }
.source-location details.extra { width: fit-content; }
.source-location summary { width: fit-content; color: var(--text-secondary); cursor: pointer; }
.source-location ul { padding-inline-start: 1.5em; margin: 4px 0; }
.source-location small { display: block; color: var(--text-muted); }
</style>
