import { ref, watch } from "vue";
import { defineStore } from "pinia";

const SETTINGS_KEY = "WeKnora_settings";

interface PersistedSettings {
  selectedKnowledgeBases: string[];
  chatMode: "react" | "ask";
  askTopK: number;
}

function loadInitial(): PersistedSettings {
  const defaults: PersistedSettings = {
    selectedKnowledgeBases: [],
    chatMode: "react",
    askTopK: 5,
  };
  if (typeof localStorage === "undefined") return defaults;
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (!raw) return defaults;
    const parsed = JSON.parse(raw) as Partial<PersistedSettings>;
    return {
      selectedKnowledgeBases: Array.isArray(parsed.selectedKnowledgeBases)
        ? parsed.selectedKnowledgeBases.filter((x) => typeof x === "string")
        : [],
      chatMode: parsed.chatMode === "ask" ? "ask" : "react",
      askTopK:
        typeof parsed.askTopK === "number" && parsed.askTopK >= 1 && parsed.askTopK <= 20
          ? parsed.askTopK
          : 5,
    };
  } catch {
    return defaults;
  }
}

export const useSettingsStore = defineStore("settings", () => {
  const init = loadInitial();
  const selectedKnowledgeBases = ref<string[]>(init.selectedKnowledgeBases);
  const chatMode = ref<"react" | "ask">(init.chatMode);
  const askTopK = ref<number>(init.askTopK);

  watch(
    [selectedKnowledgeBases, chatMode, askTopK],
    () => {
      if (typeof localStorage === "undefined") return;
      localStorage.setItem(
        SETTINGS_KEY,
        JSON.stringify({
          selectedKnowledgeBases: selectedKnowledgeBases.value,
          chatMode: chatMode.value,
          askTopK: askTopK.value,
        }),
      );
    },
    { deep: true },
  );

  return {
    selectedKnowledgeBases,
    chatMode,
    askTopK,
  };
});
