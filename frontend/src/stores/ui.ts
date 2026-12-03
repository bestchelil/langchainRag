import { computed, ref } from "vue";
import { defineStore } from "pinia";

export type ThemeMode = "light" | "dark";
export const SIDEBAR_COLLAPSED_WIDTH = 64;
export const SIDEBAR_DEFAULT_WIDTH = 252;
export const SIDEBAR_MIN_WIDTH = 216;
export const SIDEBAR_MAX_WIDTH = 340;

const THEME_KEY = "WeKnora_theme";
const SIDEBAR_COLLAPSED_KEY = "WeKnora_sidebar_collapsed";
const SIDEBAR_WIDTH_KEY = "WeKnora_sidebar_width";

export function applyTheme(mode: ThemeMode): void {
  if (typeof document === "undefined") return;
  document.documentElement.setAttribute("theme-mode", mode);
  document.documentElement.style.colorScheme = mode;
}

export const useUIStore = defineStore("ui", () => {
  const initialTheme: ThemeMode =
    typeof localStorage !== "undefined" && localStorage.getItem(THEME_KEY) === "dark"
      ? "dark"
      : "light";
  const themeMode = ref<ThemeMode>(initialTheme);
  applyTheme(initialTheme);

  const sidebarCollapsed = ref<boolean>(
    typeof localStorage !== "undefined" && localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "true",
  );
  const savedWidth =
    typeof localStorage !== "undefined" ? Number(localStorage.getItem(SIDEBAR_WIDTH_KEY)) : 0;
  const sidebarWidth = ref<number>(
    Number.isFinite(savedWidth) && savedWidth >= SIDEBAR_MIN_WIDTH && savedWidth <= SIDEBAR_MAX_WIDTH
      ? savedWidth
      : SIDEBAR_DEFAULT_WIDTH,
  );
  const sidebarResizing = ref(false);
  const sidebarDisplayWidth = computed(() =>
    sidebarCollapsed.value ? SIDEBAR_COLLAPSED_WIDTH : sidebarWidth.value,
  );

  // Settings modal state (synchronized with /platform/settings)
  const showSettingsModal = ref(false);
  const settingsInitialSection = ref<string>("general");

  // Knowledge base create/edit modal state
  const showKBEditorModal = ref(false);
  const kbEditorMode = ref<"create" | "edit">("create");
  const kbEditorKbId = ref<string | null>(null);

  function setTheme(mode: ThemeMode) {
    themeMode.value = mode;
    if (typeof localStorage !== "undefined") localStorage.setItem(THEME_KEY, mode);
    applyTheme(mode);
  }

  function toggleTheme() {
    setTheme(themeMode.value === "light" ? "dark" : "light");
  }

  function toggleSidebar() {
    sidebarCollapsed.value = !sidebarCollapsed.value;
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(SIDEBAR_COLLAPSED_KEY, String(sidebarCollapsed.value));
    }
  }

  function setSidebarWidth(width: number) {
    if (width <= 140) {
      if (!sidebarCollapsed.value) toggleSidebar();
      return;
    }
    if (sidebarCollapsed.value) {
      sidebarCollapsed.value = false;
      if (typeof localStorage !== "undefined") {
        localStorage.setItem(SIDEBAR_COLLAPSED_KEY, "false");
      }
    }
    const clamped = Math.max(SIDEBAR_MIN_WIDTH, Math.min(SIDEBAR_MAX_WIDTH, Math.round(width)));
    sidebarWidth.value = clamped;
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(SIDEBAR_WIDTH_KEY, String(clamped));
    }
  }

  function openSettings(section = "general") {
    settingsInitialSection.value = section;
    showSettingsModal.value = true;
  }

  function closeSettings() {
    showSettingsModal.value = false;
  }

  function openCreateKB() {
    kbEditorMode.value = "create";
    kbEditorKbId.value = null;
    showKBEditorModal.value = true;
  }

  function openEditKB(kbId: string) {
    kbEditorMode.value = "edit";
    kbEditorKbId.value = kbId;
    showKBEditorModal.value = true;
  }

  function closeKBEditor() {
    showKBEditorModal.value = false;
  }

  return {
    themeMode,
    sidebarCollapsed,
    sidebarWidth,
    sidebarResizing,
    sidebarDisplayWidth,
    showSettingsModal,
    settingsInitialSection,
    showKBEditorModal,
    kbEditorMode,
    kbEditorKbId,
    setTheme,
    toggleTheme,
    toggleSidebar,
    setSidebarWidth,
    openSettings,
    closeSettings,
    openCreateKB,
    openEditKB,
    closeKBEditor,
  };
});
