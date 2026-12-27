<script setup lang="ts">
withDefaults(
  defineProps<{
    icon?: string;
    title: string;
    description?: string;
  }>(),
  { icon: "file", description: "" },
);
</script>

<template>
  <div class="wk-empty">
    <div class="wk-empty__icon" aria-hidden="true">
      <t-icon :name="icon" size="28px" />
    </div>
    <h3 class="wk-empty__title">{{ title }}</h3>
    <p v-if="description" class="wk-empty__desc">{{ description }}</p>
    <div v-if="$slots.default" class="wk-empty__actions">
      <slot />
    </div>
  </div>
</template>

<style scoped lang="less">
.wk-empty {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 52px 24px;
  text-align: center;
  gap: 8px;
  background-image:
    linear-gradient(var(--td-component-border), var(--td-component-border)),
    linear-gradient(var(--td-component-border), var(--td-component-border)),
    linear-gradient(var(--td-component-border), var(--td-component-border)),
    linear-gradient(var(--td-component-border), var(--td-component-border));
  background-size: 12px 1px, 1px 12px, 12px 1px, 1px 12px;
  background-position: top 12px left 12px, top 12px left 12px, bottom 12px right 12px, bottom 12px right 12px;
  background-repeat: no-repeat;
}
.wk-empty__icon {
  width: 50px;
  height: 50px;
  background: var(--rh-ink);
  color: var(--rh-lime);
  display: grid;
  place-items: center;
  margin-bottom: 8px;
}
:root[theme-mode="dark"] .wk-empty__icon {
  background: var(--rh-orange);
  color: #111214;
}
.wk-empty__title {
  margin: 0;
  font-size: var(--app-text-xl);
  font-weight: 800;
  letter-spacing: -0.02em;
  color: var(--td-text-color-primary);
}
.wk-empty__desc {
  margin: 0;
  max-width: 440px;
  font-size: var(--app-text-md);
  line-height: 1.6;
  color: var(--td-text-color-secondary);
}
.wk-empty__actions {
  margin-top: 14px;
  display: flex;
  gap: 8px;
}
</style>
