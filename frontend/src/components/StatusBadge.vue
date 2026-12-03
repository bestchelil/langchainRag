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

const meta = computed(
  () => props.overrides[props.status] ?? DEFAULT_META[props.status] ?? { label: props.status, kind: "muted" },
);
</script>

<template>
  <t-tag :theme="THEME_MAP[meta.kind]" variant="light" size="small" shape="round">
    {{ meta.label }}
  </t-tag>
</template>
