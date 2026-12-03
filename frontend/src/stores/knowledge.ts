import { ref } from "vue";
import { defineStore } from "pinia";

import { listKnowledgeBases } from "@/api/knowledge-base";
import type { KnowledgeBaseItem } from "@/types/api";

export const DEFAULT_LEGACY_KB_ID = "__default_legacy__";

export const useKnowledgeStore = defineStore("knowledge", () => {
  const bases = ref<KnowledgeBaseItem[]>([]);
  const loading = ref(false);
  const error = ref("");

  async function loadBases(force = false): Promise<KnowledgeBaseItem[]> {
    if (bases.value.length > 0 && !force) return bases.value;
    loading.value = true;
    error.value = "";
    try {
      bases.value = await listKnowledgeBases();
    } catch (err) {
      error.value = err instanceof Error ? err.message : "加载知识库失败";
    } finally {
      loading.value = false;
    }
    return bases.value;
  }

  function invalidate() {
    bases.value = [];
  }

  return { bases, loading, error, loadBases, invalidate };
});
