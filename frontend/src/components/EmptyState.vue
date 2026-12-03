<script setup lang="ts">
withDefaults(
  defineProps<{
    icon?: string;
    title: string;
    description?: string;
  }>(),
  { icon: "inbox", description: "" },
);
</script>

<template>
  <div class="wk-empty">
    <div class="wk-empty__icon">
      <t-icon :name="icon" size="36px" />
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
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 56px 24px;
  text-align: center;
  gap: 8px;
}
.wk-empty__icon {
  width: 64px;
  height: 64px;
  border-radius: 16px;
  background: var(--td-bg-color-secondarycontainer);
  color: var(--td-text-color-placeholder);
  display: grid;
  place-items: center;
  margin-bottom: 6px;
}
.wk-empty__title {
  margin: 0;
  font-size: var(--app-text-xl);
  font-weight: 600;
  color: var(--td-text-color-primary);
}
.wk-empty__desc {
  margin: 0;
  max-width: 440px;
  font-size: var(--app-text-md);
  color: var(--td-text-color-secondary);
}
.wk-empty__actions {
  margin-top: 12px;
  display: flex;
  gap: 8px;
}
</style>
