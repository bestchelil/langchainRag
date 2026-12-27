<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { useCommandPaletteStore } from "@/stores/commandPalette";
import { useKnowledgeStore } from "@/stores/knowledge";
import { useMenuStore } from "@/stores/menu";
import { useUIStore } from "@/stores/ui";

const router = useRouter();
const paletteStore = useCommandPaletteStore();
const kbStore = useKnowledgeStore();
const menuStore = useMenuStore();
const uiStore = useUIStore();

const query = ref("");
const activeIdx = ref(0);
const inputRef = ref<HTMLInputElement | null>(null);

interface CommandEntry {
  id: string;
  group: string;
  label: string;
  hint?: string;
  icon: string;
  run: () => void;
}

const items = computed<CommandEntry[]>(() => {
  const list: CommandEntry[] = [
    {
      id: "nav-creatChat",
      group: "页面导航",
      label: "发起新对话",
      hint: "ReAct Agent / RAG",
      icon: "chat-add",
      run: () => void router.push("/platform/creatChat"),
    },
    {
      id: "nav-kbs",
      group: "页面导航",
      label: "知识库列表",
      hint: "知识管理",
      icon: "folder",
      run: () => void router.push("/platform/knowledge-bases"),
    },
    ...kbStore.bases.map((kb) => ({
      id: `kb-${kb.id}`,
      group: "知识库",
      label: kb.name,
      hint: "进入详情",
      icon: "book",
      run: () => void router.push(`/platform/knowledge-bases/${encodeURIComponent(kb.id)}`),
    })),
    ...menuStore.sessions.slice(0, 10).map((s) => ({
      id: `sess-${s.id}`,
      group: "历史对话",
      label: s.title,
      hint: s.agent_mode === "rag" ? "RAG" : "ReAct",
      icon: "chat",
      run: () => void router.push(`/platform/chat/${encodeURIComponent(s.id)}`),
    })),
    {
      id: "act-settings",
      group: "系统操作",
      label: "打开系统设置与 MCP 集成",
      icon: "setting",
      run: () => uiStore.openSettings("general"),
    },
    {
      id: "act-theme",
      group: "系统操作",
      label: uiStore.themeMode === "light" ? "切换到深色模式" : "切换到浅色模式",
      icon: uiStore.themeMode === "light" ? "mode-dark" : "mode-light",
      run: () => uiStore.toggleTheme(),
    },
  ];
  const q = query.value.trim().toLowerCase();
  return q
    ? list.filter((it) => `${it.label} ${it.hint ?? ""} ${it.group}`.toLowerCase().includes(q))
    : list;
});

watch(
  () => paletteStore.open,
  (isOpen) => {
    if (isOpen) {
      query.value = paletteStore.initialQuery;
      activeIdx.value = 0;
      void kbStore.loadBases();
      void nextTick(() => inputRef.value?.focus());
    }
  },
);

watch(items, () => {
  activeIdx.value = 0;
});

function runEntry(entry?: CommandEntry) {
  if (!entry) return;
  paletteStore.closePalette();
  entry.run();
}

function onKeydown(e: KeyboardEvent) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    if (paletteStore.open) paletteStore.closePalette();
    else paletteStore.openPalette("");
    return;
  }
  if (!paletteStore.open) return;
  if (e.key === "Escape") {
    e.preventDefault();
    paletteStore.closePalette();
  } else if (e.key === "ArrowDown") {
    e.preventDefault();
    if (items.value.length) activeIdx.value = (activeIdx.value + 1) % items.value.length;
  } else if (e.key === "ArrowUp") {
    e.preventDefault();
    if (items.value.length) activeIdx.value = (activeIdx.value - 1 + items.value.length) % items.value.length;
  } else if (e.key === "Enter") {
    e.preventDefault();
    runEntry(items.value[activeIdx.value]);
  }
}

onMounted(() => window.addEventListener("keydown", onKeydown));
onUnmounted(() => window.removeEventListener("keydown", onKeydown));
</script>

<template>
  <Teleport to="body">
    <Transition name="rh-cmdk">
      <div v-if="paletteStore.open" class="cmdk-backdrop" @click.self="paletteStore.closePalette()">
        <div class="cmdk-panel" role="dialog" aria-modal="true" aria-label="全局搜索">
          <div class="cmdk-head">
            <t-icon name="search" size="18px" class="cmdk-icon" />
            <input
              ref="inputRef"
              v-model="query"
              class="cmdk-input"
              type="text"
              placeholder="搜索知识库、历史对话或快捷操作…"
            />
            <kbd class="cmdk-kbd" @click="paletteStore.closePalette()">ESC</kbd>
          </div>
          <div class="cmdk-body">
            <div v-if="items.length === 0" class="cmdk-empty">没有匹配的结果</div>
            <button
              v-for="(item, idx) in items"
              :key="item.id"
              type="button"
              class="cmdk-row"
              :class="{ 'is-active': idx === activeIdx }"
              @mouseenter="activeIdx = idx"
              @click="runEntry(item)"
            >
              <t-icon :name="item.icon" size="16px" />
              <span class="cmdk-label">{{ item.label }}</span>
              <span class="cmdk-group">{{ item.hint || item.group }}</span>
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped lang="less">
.cmdk-backdrop {
  position: fixed;
  inset: 0;
  z-index: var(--z-modal);
  background: rgba(11, 11, 12, 0.62);
  backdrop-filter: blur(5px);
  display: flex;
  justify-content: center;
  align-items: flex-start;
  padding-top: 13vh;
}
.cmdk-panel {
  width: min(580px, calc(100vw - 32px));
  background: var(--td-bg-color-container);
  border: 1px solid var(--rh-ink);
  border-top: 3px solid var(--rh-orange);
  box-shadow: var(--td-shadow-3);
  overflow: hidden;
}
.cmdk-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 13px 16px;
  border-bottom: 1px solid var(--td-component-stroke);
}
.cmdk-icon {
  color: var(--rh-orange);
}
.cmdk-input {
  flex: 1;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--td-text-color-primary);
  font-size: 14px;
  font-weight: 500;
}
.cmdk-kbd {
  padding: 2px 6px;
  font-family: var(--app-font-family-mono);
  font-size: 10.5px;
  background: var(--td-bg-color-secondarycontainer);
  border: 1px solid var(--td-component-border);
  color: var(--td-text-color-secondary);
  cursor: pointer;
}
.cmdk-body {
  max-height: 360px;
  overflow-y: auto;
  padding: 6px;
}
.cmdk-empty {
  padding: 32px;
  text-align: center;
  color: var(--td-text-color-placeholder);
  font-size: 13px;
}
.cmdk-row {
  position: relative;
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 12px;
  border: 0;
  background: transparent;
  color: var(--td-text-color-primary);
  cursor: pointer;
  text-align: left;
  font-size: 13.5px;
  transition: background-color 110ms ease, color 110ms ease;

  &.is-active {
    background: var(--rh-ink);
    color: var(--rh-ink-inverse);
    .cmdk-group {
      color: var(--rh-accent);
    }
  }
}
:root[theme-mode="dark"] .cmdk-row.is-active {
  background: var(--rh-orange);
  color: #111214;
  .cmdk-group {
    color: #111214;
  }
}
.cmdk-label {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
}
.cmdk-group {
  font-family: var(--app-font-family-mono);
  font-size: 10.5px;
  color: var(--td-text-color-placeholder);
}
.rh-cmdk-enter-active {
  transition: opacity 180ms var(--ease-settle);
  .cmdk-panel {
    transition: transform 200ms var(--ease-settle), opacity 180ms var(--ease-settle);
  }
}
.rh-cmdk-leave-active {
  transition: opacity 120ms ease;
}
.rh-cmdk-enter-from {
  opacity: 0;
  .cmdk-panel {
    opacity: 0;
    transform: translateY(-8px) scale(0.99);
  }
}
.rh-cmdk-leave-to {
  opacity: 0;
}
</style>
