<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";

import SettingsModalShell from "@/components/SettingsModalShell.vue";
import { useUIStore } from "@/stores/ui";
import GeneralSettings from "@/views/settings/GeneralSettings.vue";
import IntegrationSettings from "@/views/settings/IntegrationSettings.vue";
import SystemInfo from "@/views/settings/SystemInfo.vue";

const route = useRoute();
const router = useRouter();
const { t } = useI18n();
const uiStore = useUIStore();

const currentSection = ref("general");
const visible = computed(() => uiStore.showSettingsModal || route.path === "/platform/settings");

const navItems = computed(() => [
  { key: "general", label: t("settings.general"), icon: "setting" },
  { key: "integrations", label: t("settings.integrations"), icon: "api" },
  { key: "system", label: t("settings.system"), icon: "server" },
]);

const activeTitle = computed(
  () => navItems.value.find((i) => i.key === currentSection.value)?.label ?? t("settings.title"),
);

watch(
  () => uiStore.settingsInitialSection,
  (sec) => {
    if (sec) currentSection.value = sec;
  },
  { immediate: true },
);

watch(
  () => route.query.section,
  (sec) => {
    if (typeof sec === "string" && sec) currentSection.value = sec;
  },
  { immediate: true },
);

function close() {
  uiStore.closeSettings();
  if (route.path === "/platform/settings") {
    void router.replace("/platform/knowledge-bases");
  }
}
</script>

<template>
  <SettingsModalShell :visible="visible" :title="t('settings.title')" @close="close">
    <template #sidebar>
      <aside class="settings-nav">
        <div class="settings-nav-title">{{ t("settings.title") }}</div>
        <button
          v-for="item in navItems"
          :key="item.key"
          type="button"
          class="settings-nav-item"
          :class="{ active: currentSection === item.key }"
          @click="currentSection = item.key"
        >
          <t-icon :name="item.icon" size="16px" />
          <span>{{ item.label }}</span>
        </button>
      </aside>
    </template>

    <template #header>
      <h2 class="settings-header-title">{{ activeTitle }}</h2>
    </template>

    <GeneralSettings v-if="currentSection === 'general'" />
    <IntegrationSettings v-else-if="currentSection === 'integrations'" />
    <SystemInfo v-else />
  </SettingsModalShell>
</template>

<style scoped lang="less">
.settings-nav {
  width: 210px;
  flex-shrink: 0;
  padding: 18px 12px;
  background: var(--td-bg-color-settings-modal);
  border-right: 1px solid var(--td-component-stroke);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.settings-nav-title {
  padding: 0 10px 10px;
  font-size: 16px;
  font-weight: 700;
}
.settings-nav-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 0;
  border-radius: var(--app-radius-md);
  background: transparent;
  color: var(--td-text-color-secondary);
  font-size: 13px;
  text-align: left;
  cursor: pointer;

  &:hover {
    background: var(--td-bg-color-container-hover);
    color: var(--td-text-color-primary);
  }
  &.active {
    background: var(--td-brand-color-light);
    color: var(--td-brand-color);
    font-weight: 600;
  }
}
.settings-header-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}
@media (max-width: 720px) {
  .settings-nav {
    width: 100%;
    flex-direction: row;
    overflow-x: auto;
    border-right: 0;
    border-bottom: 1px solid var(--td-component-stroke);
  }
  .settings-nav-title { display: none; }
}
</style>
