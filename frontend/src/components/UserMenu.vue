<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import { useI18n } from "vue-i18n";

import { saveLocale, type SupportedLocale } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import { useUIStore } from "@/stores/ui";

const props = defineProps<{ collapsed?: boolean }>();

const router = useRouter();
const authStore = useAuthStore();
const uiStore = useUIStore();
const { t, locale } = useI18n();
const popupVisible = ref(false);

const initial = computed(() => (authStore.username || "U").slice(0, 1).toUpperCase());

function toggleLang() {
  const next: SupportedLocale = locale.value === "zh-CN" ? "en-US" : "zh-CN";
  locale.value = next;
  saveLocale(next);
}

function openSettings(section = "general") {
  popupVisible.value = false;
  uiStore.openSettings(section);
}

function handleLogout() {
  popupVisible.value = false;
  authStore.logout();
  void router.replace({ name: "login" });
}
</script>

<template>
  <div class="wk-user-menu">
    <t-popup
      v-model:visible="popupVisible"
      trigger="click"
      placement="top-left"
      overlayClassName="card-more-popup"
    >
      <button
        type="button"
        class="wk-user-trigger"
        :class="{ 'is-collapsed': props.collapsed }"
        :aria-label="`账号菜单 ${authStore.username}`"
      >
        <span class="wk-user-avatar" aria-hidden="true">{{ initial }}</span>
        <template v-if="!props.collapsed">
          <span class="wk-user-info">
            <span class="wk-user-name">{{ authStore.username }}</span>
            <span class="wk-user-role">{{ authStore.roleLabel }}</span>
          </span>
          <t-icon name="ellipsis" size="16px" class="wk-user-more" />
        </template>
      </button>

      <template #content>
        <div class="popup-menu wk-user-popup">
          <div class="wk-user-popup-head">
            <strong>{{ authStore.username }}</strong>
            <t-tag size="small" variant="light" theme="primary">{{ authStore.roleLabel }}</t-tag>
          </div>
          <button type="button" class="popup-menu-item" @click="openSettings('general')">
            <t-icon name="setting" size="16px" />
            <span>{{ t("menu.settings") }}</span>
          </button>
          <button type="button" class="popup-menu-item" @click="openSettings('mcp')">
            <t-icon name="api" size="16px" />
            <span>{{ t("settings.integrations") }}</span>
          </button>
          <button type="button" class="popup-menu-item" @click="uiStore.toggleTheme()">
            <t-icon :name="uiStore.themeMode === 'light' ? 'mode-dark' : 'mode-light'" size="16px" />
            <span>{{ uiStore.themeMode === "light" ? t("settings.themeDark") : t("settings.themeLight") }}</span>
          </button>
          <button type="button" class="popup-menu-item" @click="toggleLang()">
            <t-icon name="translate" size="16px" />
            <span>{{ locale === "zh-CN" ? "English" : "简体中文" }}</span>
          </button>
          <div class="wk-menu-divider" />
          <button type="button" class="popup-menu-item is-danger" @click="handleLogout">
            <t-icon name="logout" size="16px" />
            <span>{{ t("menu.logout") }}</span>
          </button>
        </div>
      </template>
    </t-popup>
  </div>
</template>

<style scoped lang="less">
.wk-user-menu {
  padding: 8px 4px 4px;
  border-top: 1px solid var(--td-component-stroke);
}
.wk-user-trigger {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 6px;
  border: 0;
  background: transparent;
  text-align: left;
  font-family: inherit;
  cursor: pointer;
  transition: background-color var(--app-motion-fast) ease;

  &:hover {
    background: var(--td-bg-color-container-hover);
  }
  &.is-collapsed {
    justify-content: center;
    padding: 6px;
  }
}
.wk-user-avatar {
  width: 30px;
  height: 30px;
  background: var(--rh-ink);
  color: var(--rh-lime);
  font-family: var(--app-font-display);
  font-size: 12.5px;
  font-weight: 800;
  display: grid;
  place-items: center;
  flex-shrink: 0;
}
:root[theme-mode="dark"] .wk-user-avatar {
  background: var(--rh-orange);
  color: #111214;
}
.wk-user-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  line-height: 1.25;
}
.wk-user-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--td-text-color-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wk-user-role {
  font-size: 11px;
  color: var(--td-text-color-placeholder);
}
.wk-user-more {
  color: var(--td-text-color-placeholder);
}
.wk-user-popup {
  min-width: 196px;
}
.wk-user-popup-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--td-component-stroke);
  margin-bottom: 4px;
  font-size: 13px;
}
.wk-menu-divider {
  height: 1px;
  background: var(--td-component-stroke);
  margin: 4px 0;
}
</style>
