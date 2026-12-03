import { computed, ref } from "vue";
import { defineStore } from "pinia";

import { deleteChatSession, listChatSessions, updateChatSession } from "@/api/chat";
import type { ChatSessionItem } from "@/types/api";

export interface SessionGroup {
  key: "today" | "yesterday" | "last7Days" | "older";
  items: ChatSessionItem[];
}

export const useMenuStore = defineStore("menu", () => {
  const sessions = ref<ChatSessionItem[]>([]);
  const loadingSessions = ref(false);

  // creatChat -> chat/:chatid 交接缓冲区（参照 WeKnora useMenuStore）
  const isFirstSession = ref(false);
  const firstQuery = ref("");
  const firstMode = ref<"react" | "ask">("react");
  const firstKbIds = ref<string[]>([]);
  const prefillQuery = ref("");

  async function refreshSessions() {
    loadingSessions.value = true;
    try {
      sessions.value = await listChatSessions();
    } catch {
      // keep existing list on transient errors
    } finally {
      loadingSessions.value = false;
    }
  }

  function prependSession(session: ChatSessionItem) {
    sessions.value = [session, ...sessions.value.filter((s) => s.id !== session.id)];
  }

  async function renameSession(sessionId: string, title: string) {
    const updated = await updateChatSession(sessionId, { title });
    sessions.value = sessions.value.map((s) => (s.id === sessionId ? updated : s));
    return updated;
  }

  async function removeSession(sessionId: string) {
    await deleteChatSession(sessionId);
    sessions.value = sessions.value.filter((s) => s.id !== sessionId);
  }

  function startFirstSession(payload: {
    query: string;
    mode: "react" | "ask";
    kbIds: string[];
  }) {
    isFirstSession.value = true;
    firstQuery.value = payload.query;
    firstMode.value = payload.mode;
    firstKbIds.value = [...payload.kbIds];
  }

  function consumeFirstSession() {
    if (!isFirstSession.value) return null;
    const out = {
      query: firstQuery.value,
      mode: firstMode.value,
      kbIds: [...firstKbIds.value],
    };
    isFirstSession.value = false;
    firstQuery.value = "";
    firstKbIds.value = [];
    return out;
  }

  const groupedSessions = computed<SessionGroup[]>(() => {
    const now = new Date();
    const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const yesterdayStart = todayStart - 86_400_000;
    const weekStart = todayStart - 7 * 86_400_000;

    const groups: Record<SessionGroup["key"], ChatSessionItem[]> = {
      today: [],
      yesterday: [],
      last7Days: [],
      older: [],
    };

    for (const s of sessions.value) {
      const ts = s.updated_at || s.created_at;
      const ms = ts ? Date.parse(ts) : NaN;
      if (!Number.isFinite(ms) || ms >= todayStart) groups.today.push(s);
      else if (ms >= yesterdayStart) groups.yesterday.push(s);
      else if (ms >= weekStart) groups.last7Days.push(s);
      else groups.older.push(s);
    }

    return (["today", "yesterday", "last7Days", "older"] as const)
      .filter((k) => groups[k].length > 0)
      .map((key) => ({ key, items: groups[key] }));
  });

  return {
    sessions,
    loadingSessions,
    groupedSessions,
    isFirstSession,
    firstQuery,
    firstMode,
    firstKbIds,
    prefillQuery,
    refreshSessions,
    prependSession,
    renameSession,
    removeSession,
    startFirstSession,
    consumeFirstSession,
  };
});
