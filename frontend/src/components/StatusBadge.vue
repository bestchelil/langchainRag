<script setup lang="ts">
import { computed } from "vue";

type BadgeKind = "success" | "info" | "danger" | "warning" | "muted";

const props = withDefaults(
  defineProps<{
    status: string;
    overrides?: Record<string, { label: string; kind: BadgeKind }>;
  }>(),
  { overrides: () => ({}) },
);

const DEFAULT_META: Record<string, { label: string; kind: BadgeKind }> = {
  completed: { label: "已索引", kind: "success" },
  ready: { label: "已就绪", kind: "success" },
  published: { label: "已发布", kind: "success" },
  processing: { label: "处理中", kind: "info" },
  parsing: { label: "解析中", kind: "info" },
  chunked: { label: "已切分", kind: "info" },
  indexing: { label: "向量化中", kind: "info" },
  building: { label: "图谱构建中", kind: "info" },
  deleting: { label: "删除中", kind: "warning" },
  pending: { label: "待处理", kind: "muted" },
  pending_review: { label: "待审核", kind: "warning" },
  draft: { label: "草稿", kind: "muted" },
  failed: { label: "失败", kind: "danger" },
  success: { label: "成功", kind: "success" },
};

const THEME_MAP: Record<BadgeKind, "success" | "primary" | "danger" | "warning" | "default"> = {
  success: "success",
  info: "primary",
  danger: "danger",
  warning: "warning",
  muted: "default",
};

const ACTIVE_STATUSES = new Set([
  "pending",
  "processing",
  "parsing",
  "indexing",
  "building",
  "deleting",
]);

const meta = computed(
  () => props.overrides[props.status] ?? DEFAULT_META[props.status] ?? { label: props.status, kind: "muted" },
);
const isActive = computed(() => ACTIVE_STATUSES.has(props.status));
</script>

<template>
  <t-tag :theme="THEME_MAP[meta.kind]" variant="light" size="small" class="wk-status-tag">
    <span v-if="isActive" class="status-dot" aria-hidden="true" />
    {{ meta.label }}
  </t-tag>
</template>

<style scoped lang="less">
.wk-status-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-weight: 700;
}
.status-dot {
  width: 5px;
  height: 5px;
  background: currentColor;
  animation: rh-led-pulse 1.15s ease-in-out infinite;
}
@keyframes wk-status-pulse {
  0%,
  100% {
    opacity: 0.35;
    transform: scale(0.85);
  }
  50% {
    opacity: 1;
    transform: scale(1.1);
  }
}
</style>
