<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import PanelResizeHandle from "@/components/PanelResizeHandle.vue";
import UserMenu from "@/components/UserMenu.vue";
import { useCommandPaletteStore } from "@/stores/commandPalette";
import { useMenuStore } from "@/stores/menu";
import { SIDEBAR_COLLAPSED_WIDTH, SIDEBAR_MAX_WIDTH, useUIStore } from "@/stores/ui";

const route = useRoute();
const router = useRouter();
const { t } = useI18n();
const uiStore = useUIStore();
const menuStore = useMenuStore();
const commandPaletteStore = useCommandPaletteStore();

const editingSessionId = ref<string | null>(null);
const editingTitle = ref("");
const cmdModKeyLabel = typeof navigator !== "undefined" && /Mac/i.test(navigator.platform) ? "⌘" : "Ctrl+";

const currentPath = computed(() => route.path);

const topMenuItems = computed(() => [
  {
    key: "creatChat",
    title: t("menu.newChat"),
    path: "/platform/creatChat",
    icon: "chat-add",
    sticky: true,
  },
  {
    key: "knowledge-bases",
    title: t("menu.knowledgeBase"),
    path: "/platform/knowledge-bases",
    icon: "folder",
    sticky: false,
  },
  {
    key: "ask",
    title: t("chat.modeAsk"),
    path: "/platform/chat/ask",
    icon: "search",
    sticky: false,
  },
  {
    key: "integrations",
    title: t("menu.integrations"),
    path: "__settings_integrations__",
    icon: "api",
    sticky: false,
  },
]);

function isMenuActive(path: string) {
  if (path === "__settings_integrations__") {
    return uiStore.showSettingsModal && uiStore.settingsInitialSection === "integrations";
  }
  if (path === "/platform/creatChat") {
    return currentPath.value === "/platform/creatChat" || currentPath.value.endsWith("/creatChat");
  }
  if (path === "/platform/knowledge-bases") {
    return currentPath.value.startsWith("/platform/knowledge-bases") && !currentPath.value.endsWith("/creatChat");
  }
  return currentPath.value === path;
}

function handleMenuClick(path: string) {
  if (path === "__settings_integrations__") {
    uiStore.openSettings("integrations");
    return;
  }
  void router.push(path);
}

function openSession(id: string) {
  if (editingSessionId.value === id) return;
  void router.push(`/platform/chat/${encodeURIComponent(id)}`);
}

function startRename(id: string, title: string) {
  editingSessionId.value = id;
  editingTitle.value = title;
}

async function commitRename(id: string) {
  const next = editingTitle.value.trim();
  editingSessionId.value = null;
  if (!next) return;
  try {
    await menuStore.renameSession(id, next);
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "重命名失败");
  }
}

function confirmDeleteSession(id: string, title: string) {
  const dialog = DialogPlugin.confirm({
    header: "删除对话",
    body: `确定要删除「${title}」吗？删除后聊天记录不可恢复。`,
    theme: "danger",
    confirmBtn: { content: "删除", theme: "danger" },
    onConfirm: async () => {
      try {
        await menuStore.removeSession(id);
        MessagePlugin.success("已删除会话");
        if (route.params.chatid === id) {
          void router.replace("/platform/creatChat");
        }
        dialog.destroy();
      } catch (err) {
        MessagePlugin.error(err instanceof Error ? err.message : "删除失败");
      }
    },
  });
}

function startSidebarResize() {
  uiStore.sidebarResizing = true;
}

function resizeSidebar(width: number) {
  uiStore.setSidebarWidth(width);
}

onMounted(() => {
  void menuStore.refreshSessions();
});
</script>

<template>
  <aside
    class="aside_box"
    :class="{
      'aside_box--collapsed': uiStore.sidebarCollapsed,
      'aside_box--resizing': uiStore.sidebarResizing,
    }"
  >
    <!-- 顶部 Logo 与折叠/搜索（对齐 WeKnora menu.vue） -->
    <div v-if="!uiStore.sidebarCollapsed" class="logo_row">
      <div class="logo_box" @click="router.push('/platform/knowledge-bases')">
        <img class="logo" src="@/assets/img/weknora.png" alt="WeKnora" />
      </div>
      <div class="logo_actions">
        <t-tooltip placement="bottom">
          <template #content>
            <span>{{ t("menu.search") }} ({{ cmdModKeyLabel }}K)</span>
          </template>
          <button
            type="button"
            class="header-icon-btn"
            :aria-label="t('menu.search')"
            @click="commandPaletteStore.openPalette('')"
          >
            <t-icon name="search" size="16px" />
          </button>
        </t-tooltip>
        <button
          type="button"
          class="sidebar-toggle"
          :title="t('menu.collapseSidebar')"
          :aria-label="t('menu.collapseSidebar')"
          @click="uiStore.toggleSidebar()"
        >
          <svg viewBox="0 0 20 20" width="16" height="16" fill="none">
            <rect x="1.5" y="1.5" width="17" height="17" rx="3" stroke="currentColor" stroke-width="1.5" />
            <line x1="7.5" y1="1.5" x2="7.5" y2="18.5" stroke="currentColor" stroke-width="1.5" />
            <line x1="4" y1="7.5" x2="4" y2="12.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
          </svg>
        </button>
      </div>
    </div>

    <t-tooltip v-else :content="t('menu.expandSidebar')" placement="right">
      <div class="menu_item sidebar-toggle-item" @click="uiStore.toggleSidebar()">
        <div class="menu_item-box">
          <svg viewBox="0 0 20 20" width="16" height="16" fill="none">
            <rect x="1.5" y="1.5" width="17" height="17" rx="3" stroke="currentColor" stroke-width="1.5" />
            <line x1="7.5" y1="1.5" x2="7.5" y2="18.5" stroke="currentColor" stroke-width="1.5" />
            <line x1="5" y1="10" x2="3" y2="8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
            <line x1="5" y1="10" x2="3" y2="12" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
          </svg>
        </div>
      </div>
    </t-tooltip>

    <PanelResizeHandle
      edge="right"
      :value="uiStore.sidebarDisplayWidth"
      :min="SIDEBAR_COLLAPSED_WIDTH"
      :max="SIDEBAR_MAX_WIDTH"
      @start="startSidebarResize"
      @resize="resizeSidebar"
      @end="uiStore.sidebarResizing = false"
    />

    <!-- 主菜单 + 按日期分组的历史会话 -->
    <div class="menu_top">
      <div v-if="uiStore.sidebarCollapsed" class="menu_box">
        <t-tooltip :content="`${t('menu.search')} (${cmdModKeyLabel}K)`" placement="right">
          <div class="menu_item" @click="commandPaletteStore.openPalette('')">
            <div class="menu_item-box">
              <t-icon name="search" size="18px" />
            </div>
          </div>
        </t-tooltip>
      </div>

      <div
        v-for="item in topMenuItems"
        :key="item.key"
        class="menu_box"
        :class="{ 'menu_box--sticky': item.sticky && !uiStore.sidebarCollapsed }"
      >
        <t-tooltip :content="item.title" placement="right" :disabled="!uiStore.sidebarCollapsed">
          <div
            class="menu_item"
            :class="{ menu_item_active: isMenuActive(item.path) }"
            @click="handleMenuClick(item.path)"
          >
            <div class="menu_item-box">
              <t-icon :name="item.icon" size="18px" class="menu_icon_svg" />
              <span v-if="!uiStore.sidebarCollapsed" class="menu_title">{{ item.title }}</span>
            </div>
          </div>
        </t-tooltip>
      </div>

      <!-- 历史会话分组列表 -->
      <div v-if="!uiStore.sidebarCollapsed" class="submenu">
        <div v-if="menuStore.loadingSessions && menuStore.sessions.length === 0" class="submenu_skel">
          <t-skeleton v-for="n in 4" :key="n" animation="gradient" :row-col="[{ width: '100%', height: '14px' }]" />
        </div>
        <div v-else-if="menuStore.groupedSessions.length === 0" class="submenu_empty">
          {{ t("menu.emptySessions") }}
        </div>
        <template v-else>
          <div v-for="group in menuStore.groupedSessions" :key="group.key" class="session-group">
            <div class="session-group-title">{{ t(`menu.${group.key}`) }}</div>
            <div
              v-for="sess in group.items"
              :key="sess.id"
              class="session-row"
              :class="{ 'is-active': route.params.chatid === sess.id }"
              @click="openSession(sess.id)"
            >
              <t-input
                v-if="editingSessionId === sess.id"
                v-model="editingTitle"
                size="small"
                autofocus
                @click.stop
                @enter="commitRename(sess.id)"
                @blur="commitRename(sess.id)"
              />
              <template v-else>
                <span class="session-title" :title="sess.title">{{ sess.title }}</span>
                <div class="session-actions" @click.stop>
                  <button
                    type="button"
                    class="session-act-btn"
                    title="重命名"
                    @click="startRename(sess.id, sess.title)"
                  >
                    <t-icon name="edit" size="13px" />
                  </button>
                  <button
                    type="button"
                    class="session-act-btn is-danger"
                    title="删除"
                    @click="confirmDeleteSession(sess.id, sess.title)"
                  >
                    <t-icon name="delete" size="13px" />
                  </button>
                </div>
              </template>
            </div>
          </div>
        </template>
      </div>
    </div>

    <UserMenu :collapsed="uiStore.sidebarCollapsed" />
  </aside>
</template>

<style scoped lang="less">
.aside_box {
  position: relative;
  width: var(--sidebar-width, 252px);
  height: 100dvh;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  padding: 12px 10px 8px;
  background: var(--td-bg-color-sidebar);
  border-right: 1px solid var(--td-component-stroke);
  transition: width 0.16s ease;
  user-select: none;
}
.aside_box--resizing {
  transition: none;
}
.aside_box--collapsed {
  width: 64px;
  padding: 12px 8px 8px;
}

.logo_row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 2px 6px 10px;
}
.logo_box {
  display: flex;
  align-items: center;
  cursor: pointer;
}
.logo {
  height: 26px;
  width: auto;
  object-fit: contain;
}
.logo_actions {
  display: flex;
  align-items: center;
  gap: 2px;
}
.header-icon-btn,
.sidebar-toggle {
  width: 28px;
  height: 28px;
  border: 0;
  border-radius: var(--app-radius-sm);
  background: transparent;
  color: var(--td-text-color-secondary);
  display: grid;
  place-items: center;
  cursor: pointer;
  &:hover {
    background: var(--td-bg-color-container-hover);
    color: var(--td-text-color-primary);
  }
}

.sidebar-toggle-item {
  margin-bottom: 6px;
  justify-content: center;
}

.menu_top {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.menu_box--sticky {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--td-bg-color-sidebar);
  padding-bottom: 4px;
}

.menu_item {
  display: flex;
  align-items: center;
  height: 38px;
  padding: 0 10px;
  border-radius: var(--app-radius-md);
  color: var(--td-text-color-secondary);
  cursor: pointer;
  transition: background-color var(--app-motion-fast) ease, color var(--app-motion-fast) ease;

  &:hover {
    background: var(--td-bg-color-container-hover);
    color: var(--td-text-color-primary);
  }
  &.menu_item_active {
    background: var(--td-brand-color-light);
    color: var(--td-brand-color);
    font-weight: 600;
  }
}
.aside_box--collapsed .menu_item {
  justify-content: center;
  padding: 0;
}
.menu_item-box {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}
.menu_title {
  font-size: 13.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.submenu {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--td-component-stroke);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.submenu_skel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 4px 8px;
}
.submenu_empty {
  padding: 12px 10px;
  font-size: 12px;
  color: var(--td-text-color-placeholder);
}
.session-group-title {
  padding: 4px 10px;
  font-size: 11px;
  font-weight: 600;
  color: var(--td-text-color-placeholder);
}
.session-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  height: 34px;
  padding: 0 8px 0 10px;
  border-radius: var(--app-radius-sm);
  cursor: pointer;
  color: var(--td-text-color-secondary);
  font-size: 13px;
  transition: background-color var(--app-motion-fast) ease;

  &:hover {
    background: var(--td-bg-color-container-hover);
    color: var(--td-text-color-primary);
    .session-actions {
      opacity: 1;
    }
  }
  &.is-active {
    background: var(--td-brand-color-light);
    color: var(--td-brand-color);
    font-weight: 500;
  }
}
.session-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.session-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  opacity: 0;
  transition: opacity 0.12s ease;
}
.session-act-btn {
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--td-text-color-placeholder);
  display: grid;
  place-items: center;
  cursor: pointer;
  &:hover {
    background: var(--td-bg-color-secondarycontainer);
    color: var(--td-text-color-primary);
  }
  &.is-danger:hover {
    color: var(--td-error-color);
  }
}
</style>
