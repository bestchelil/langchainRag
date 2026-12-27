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
    key: "settings",
    title: t("settings.title"),
    path: "__settings_general__",
    icon: "setting",
    sticky: false,
  },
]);

function isMenuActive(path: string) {
  if (path === "__settings_general__") {
    return uiStore.showSettingsModal;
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
  if (path === "__settings_general__") {
    uiStore.openSettings("general");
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
    <!-- 顶部品牌与快捷入口 -->
    <div v-if="!uiStore.sidebarCollapsed" class="logo_row">
      <button
        type="button"
        class="logo_box"
        aria-label="返回知识库列表"
        @click="router.push('/platform/knowledge-bases')"
      >
        <span class="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="15" height="15" fill="none">
            <path d="M5 7.5L12 4l7 3.5-7 3.5L5 7.5Z" stroke="currentColor" stroke-width="2" stroke-linejoin="round" />
            <path d="M5 12l7 3.5 7-3.5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
            <path d="M5 16.5L12 20l7-3.5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </span>
        <span class="brand-name">langchainRag<span class="brand-dot" aria-hidden="true"></span></span>
      </button>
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
          <svg viewBox="0 0 20 20" width="16" height="16" fill="none" aria-hidden="true">
            <rect x="1.5" y="1.5" width="17" height="17" rx="3" stroke="currentColor" stroke-width="1.5" />
            <line x1="7.5" y1="1.5" x2="7.5" y2="18.5" stroke="currentColor" stroke-width="1.5" />
            <line x1="4" y1="7.5" x2="4" y2="12.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
          </svg>
        </button>
      </div>
    </div>

    <t-tooltip v-else :content="t('menu.expandSidebar')" placement="right">
      <button
        type="button"
        class="menu_item sidebar-toggle-item"
        :aria-label="t('menu.expandSidebar')"
        @click="uiStore.toggleSidebar()"
      >
        <span class="menu_item-box">
          <svg viewBox="0 0 20 20" width="16" height="16" fill="none" aria-hidden="true">
            <rect x="1.5" y="1.5" width="17" height="17" rx="3" stroke="currentColor" stroke-width="1.5" />
            <line x1="7.5" y1="1.5" x2="7.5" y2="18.5" stroke="currentColor" stroke-width="1.5" />
            <line x1="5" y1="10" x2="3" y2="8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
            <line x1="5" y1="10" x2="3" y2="12" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
          </svg>
        </span>
      </button>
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
    <nav class="menu_top" aria-label="主导航">
      <div v-if="uiStore.sidebarCollapsed" class="menu_box">
        <t-tooltip :content="`${t('menu.search')} (${cmdModKeyLabel}K)`" placement="right">
          <button
            type="button"
            class="menu_item"
            :aria-label="t('menu.search')"
            @click="commandPaletteStore.openPalette('')"
          >
            <span class="menu_item-box">
              <t-icon name="search" size="18px" />
            </span>
          </button>
        </t-tooltip>
      </div>

      <div
        v-for="item in topMenuItems"
        :key="item.key"
        class="menu_box"
        :class="{ 'menu_box--sticky': item.sticky && !uiStore.sidebarCollapsed }"
      >
        <t-tooltip :content="item.title" placement="right" :disabled="!uiStore.sidebarCollapsed">
          <button
            type="button"
            class="menu_item"
            :class="{ menu_item_active: isMenuActive(item.path) }"
            :aria-current="isMenuActive(item.path) ? 'page' : undefined"
            :aria-label="uiStore.sidebarCollapsed ? item.title : undefined"
            @click="handleMenuClick(item.path)"
          >
            <span class="menu_item-box">
              <t-icon :name="item.icon" size="18px" class="menu_icon_svg" />
              <span v-if="!uiStore.sidebarCollapsed" class="menu_title">{{ item.title }}</span>
            </span>
          </button>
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
                <button
                  type="button"
                  class="session-title-btn"
                  :title="sess.title"
                  :aria-current="route.params.chatid === sess.id ? 'page' : undefined"
                  @click="openSession(sess.id)"
                >
                  {{ sess.title }}
                </button>
                <div class="session-actions">
                  <button
                    type="button"
                    class="session-act-btn"
                    title="重命名"
                    :aria-label="`重命名对话 ${sess.title}`"
                    @click="startRename(sess.id, sess.title)"
                  >
                    <t-icon name="edit" size="13px" />
                  </button>
                  <button
                    type="button"
                    class="session-act-btn is-danger"
                    title="删除"
                    :aria-label="`删除对话 ${sess.title}`"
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
    </nav>

    <UserMenu :collapsed="uiStore.sidebarCollapsed" />
  </aside>
</template>

<style scoped lang="less">
.aside_box {
  position: relative;
  z-index: 2;
  width: var(--sidebar-width, 252px);
  height: 100dvh;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  padding: 16px 12px 10px;
  background: var(--td-bg-color-sidebar);
  border-right: 1px solid var(--rh-hairline-strong);
  transition: width var(--app-motion-fast) var(--ease-settle);
  user-select: none;
}
.aside_box--resizing {
  transition: none;
}
.aside_box--collapsed {
  width: 64px;
  padding: 16px 8px 10px;
}

.logo_row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 2px 14px;
  margin-bottom: 12px;
  border-bottom: 1px solid var(--rh-ink);
}
.logo_box {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  border: 0;
  padding: 3px 2px;
  background: transparent;
  cursor: pointer;
  color: var(--rh-ink);
  &:hover .brand-mark {
    background: var(--rh-orange);
    color: #111214;
  }
}
.brand-mark {
  width: 26px;
  height: 26px;
  background: var(--rh-ink);
  color: var(--rh-lime);
  display: grid;
  place-items: center;
  flex-shrink: 0;
  transition: background-color 160ms var(--ease-settle), color 160ms var(--ease-settle);
}
:root[theme-mode="dark"] .brand-mark {
  background: var(--rh-orange);
  color: #111214;
}
.brand-name {
  font-family: var(--app-font-display);
  font-size: 14px;
  font-weight: 800;
  letter-spacing: -0.03em;
  color: var(--rh-ink);
}
.brand-dot {
  display: inline-block;
  width: 0.22em;
  height: 0.22em;
  margin-left: 0.1em;
  background: var(--rh-orange);
  vertical-align: baseline;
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
  border: 1px solid transparent;
  background: transparent;
  color: var(--td-text-color-secondary);
  display: grid;
  place-items: center;
  cursor: pointer;
  transition: background-color 140ms var(--ease-settle), color 140ms var(--ease-settle), border-color 140ms var(--ease-settle);
  &:hover {
    background: var(--rh-ink);
    color: var(--rh-ink-inverse);
  }
}

.sidebar-toggle-item {
  margin-bottom: 8px;
  justify-content: center;
}

.menu_top {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.menu_box--sticky {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--td-bg-color-sidebar);
  padding-bottom: 4px;
}

.menu_item {
  position: relative;
  width: 100%;
  display: flex;
  align-items: center;
  height: 36px;
  padding: 0 10px;
  border: 0;
  background: transparent;
  color: var(--td-text-color-secondary);
  text-align: left;
  cursor: pointer;
  font-family: inherit;
  font-weight: 600;
  transition: background-color 160ms var(--ease-settle), color 160ms var(--ease-settle);

  &:hover {
    background: var(--td-bg-color-container-hover);
    color: var(--rh-ink);
  }
  &.menu_item_active {
    background: var(--rh-ink);
    color: var(--rh-ink-inverse);
    font-weight: 700;
    &::after {
      content: "";
      position: absolute;
      left: 0;
      right: 0;
      bottom: 0;
      height: 3px;
      background: var(--rh-accent);
    }
  }
}
:root[theme-mode="dark"] .menu_item.menu_item_active {
  background: var(--rh-card);
  color: var(--rh-ink);
  border: 1px solid var(--rh-hairline-strong);
  &::after {
    background: var(--rh-orange);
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
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--rh-hairline);
  display: flex;
  flex-direction: column;
  gap: 12px;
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
  padding: 2px 10px 6px;
  font-family: var(--app-font-family-mono);
  font-size: 10px;
  font-weight: 700;
  color: var(--rh-mute);
  letter-spacing: 0.08em;
}
.session-row {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  height: 33px;
  padding: 0 4px;
  color: var(--td-text-color-secondary);
  transition: background-color 140ms var(--ease-settle), color 140ms var(--ease-settle);

  &:hover,
  &:focus-within {
    background: var(--td-bg-color-container-hover);
    color: var(--rh-ink);
    .session-actions {
      opacity: 1;
    }
  }
  &.is-active {
    background: var(--rh-card);
    color: var(--rh-ink);
    &::after {
      content: "";
      position: absolute;
      left: 0;
      right: 0;
      bottom: 0;
      height: 2px;
      background: var(--rh-accent);
    }
    .session-title-btn {
      font-weight: 700;
      color: var(--rh-ink);
    }
  }
}
.session-title-btn {
  flex: 1;
  min-width: 0;
  height: 100%;
  border: 0;
  padding: 0 8px;
  background: transparent;
  color: inherit;
  font-family: inherit;
  font-size: 13px;
  text-align: left;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  transition: transform 160ms var(--ease-settle);
}
.session-row:hover .session-title-btn {
  transform: translateX(2px);
}
.session-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  opacity: 0;
  transition: opacity 0.12s ease;
}
.session-act-btn {
  width: 24px;
  height: 24px;
  border: 0;
  background: transparent;
  color: var(--td-text-color-secondary);
  display: grid;
  place-items: center;
  cursor: pointer;
  transition: background-color 120ms ease, color 120ms ease;
  &:hover {
    background: var(--rh-ink);
    color: var(--rh-ink-inverse);
  }
  &.is-danger:hover {
    background: var(--rh-orange);
    color: #111214;
  }
}
</style>
