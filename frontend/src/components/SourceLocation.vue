<script setup lang="ts">
import { computed } from "vue";
import { structuredSource } from "@/utils/sourceMetadata";
import type { SourceLocation } from "@/types/api";

const props = defineProps<{ location: SourceLocation & { source_metadata?: Record<string, unknown> | null } }>();

const blockTypeMap: Record<string, string> = {
  text: "正文",
  table: "表格",
  figure: "图表",
  image: "图片",
  heading: "标题",
  list: "列表",
};

const v2 = computed(() => structuredSource(props.location.source_metadata));

const summaryParts = computed(() => {
  const items: string[] = [];
  if (v2.value) {
    if (v2.value.pages.length) {
      items.push(
        v2.value.pages.length === 1
          ? `第 ${v2.value.pages[0]} 页`
          : `第 ${v2.value.pages.join("、")} 页`,
      );
    }
    if (v2.value.titlePath.length) items.push(v2.value.titlePath.join(" › "));
  } else if (props.location.page) {
    items.push(`第 ${props.location.page} 页`);
  }
  if (props.location.block_type) {
    items.push(blockTypeMap[props.location.block_type] ?? props.location.block_type);
  }
  if (props.location.anchor_id) items.push(`#${props.location.anchor_id}`);
  return items;
});
</script>

<template>
  <div v-if="summaryParts.length || v2?.locations.length || v2?.rows.length" class="wk-source-loc">
    <span v-for="(item, i) in summaryParts" :key="i" class="wk-source-loc__pill">{{ item }}</span>
    <span v-if="v2?.locations.length" class="wk-source-loc__coords">
      坐标：{{ v2.locations.map((l) => `P${l.page}${l.bbox ? `(${l.bbox})` : ""}`).join(" · ") }}
    </span>
  </div>
</template>

<style scoped>
.wk-source-loc {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
}
.wk-source-loc__pill {
  padding: 1px 7px;
  border-radius: var(--app-radius-xs);
  background: var(--td-bg-color-secondarycontainer);
  color: var(--td-text-color-secondary);
  font-size: 11px;
}
.wk-source-loc__coords {
  font-size: 11px;
  color: var(--td-text-color-placeholder);
  font-family: var(--app-font-family-mono);
}
</style>
