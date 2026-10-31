<script setup lang="ts">
import { computed } from "vue";

/** 状态徽章：完成/处理中/失败等待语义映射，支持自定义键值 */
const props = withDefaults(
  defineProps<{
    /** 原始状态字符串（后端枚举值） */
    status: string;
    /** 自定义状态表，未命中时回退到默认表 */
    overrides?: Record<string, { label: string; kind: BadgeKind }>;
  }>(),
  { overrides: () => ({}) },
);

type BadgeKind = "success" | "info" | "danger" | "warning" | "muted";

const DEFAULT_META: Record<string, { label: string; kind: BadgeKind }> = {
  completed: { label: "已索引", kind: "success" },
  processing: { label: "处理中", kind: "info" },
  pending: { label: "待处理", kind: "muted" },
  ready: { label: "已就绪", kind: "success" },
  failed: { label: "失败", kind: "danger" },
};

const meta = computed(() => {
  return (
    props.overrides[props.status] ??
    DEFAULT_META[props.status] ?? { label: props.status, kind: "muted" }
  );
});
</script>

<template>
  <span class="status" :class="`st-${meta.kind}`">{{ meta.label }}</span>
</template>

<style scoped>
.status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 0.8125rem;
  font-weight: 600;
}

.status::before {
  content: "";
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.st-success {
  color: var(--success);
  background: color-mix(in srgb, var(--success) 14%, transparent);
}

.st-info {
  color: var(--info);
  background: color-mix(in srgb, var(--info) 14%, transparent);
}

.st-warning {
  color: var(--warning);
  background: color-mix(in srgb, var(--warning) 14%, transparent);
}

.st-danger {
  color: var(--danger);
  background: color-mix(in srgb, var(--danger) 14%, transparent);
}

.st-muted {
  color: var(--text-secondary);
  background: var(--surface-muted);
}
</style>
