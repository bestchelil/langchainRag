<script setup lang="ts">
import { onBeforeUnmount, ref } from "vue";

const props = withDefaults(
  defineProps<{
    edge?: "left" | "right";
    value: number;
    min?: number;
    max?: number;
    label?: string;
  }>(),
  { edge: "right", min: 64, max: 360, label: "调整宽度" },
);

const emit = defineEmits<{
  start: [];
  resize: [width: number];
  end: [];
}>();

const dragging = ref(false);
let startX = 0;
let startWidth = 0;

function onPointerMove(e: PointerEvent) {
  if (!dragging.value) return;
  const delta = props.edge === "right" ? e.clientX - startX : startX - e.clientX;
  const next = Math.max(props.min, Math.min(props.max, startWidth + delta));
  emit("resize", next);
}

function onPointerUp() {
  if (!dragging.value) return;
  dragging.value = false;
  window.removeEventListener("pointermove", onPointerMove);
  window.removeEventListener("pointerup", onPointerUp);
  emit("end");
}

function onPointerDown(e: PointerEvent) {
  dragging.value = true;
  startX = e.clientX;
  startWidth = props.value;
  emit("start");
  window.addEventListener("pointermove", onPointerMove);
  window.addEventListener("pointerup", onPointerUp);
}

onBeforeUnmount(() => {
  window.removeEventListener("pointermove", onPointerMove);
  window.removeEventListener("pointerup", onPointerUp);
});
</script>

<template>
  <div
    class="wk-resize-handle"
    :class="[`is-${edge}`, { 'is-dragging': dragging }]"
    role="separator"
    :aria-label="label"
    @pointerdown.prevent="onPointerDown"
  ></div>
</template>

<style scoped>
.wk-resize-handle {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 6px;
  cursor: col-resize;
  z-index: 5;
  transition: background-color 140ms ease;
}
.wk-resize-handle.is-right {
  right: -3px;
}
.wk-resize-handle.is-left {
  left: -3px;
}
.wk-resize-handle:hover,
.wk-resize-handle.is-dragging {
  background: color-mix(in srgb, var(--td-brand-color) 45%, transparent);
}
</style>
