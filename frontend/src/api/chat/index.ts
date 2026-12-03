import { apiDelete, apiGet, apiPatch, apiPost } from "@/utils/request";
import type { ChatMessageItem, ChatSessionItem } from "@/types/api";

export const listChatSessions = () => apiGet<ChatSessionItem[]>("/chat/sessions");

export const createChatSession = (payload: {
  title?: string;
  knowledge_base_ids?: string[];
  agent_mode?: "react" | "rag";
}) => apiPost<ChatSessionItem>("/chat/sessions", payload);

export const updateChatSession = (
  sessionId: string,
  payload: { title?: string; knowledge_base_ids?: string[]; agent_mode?: "react" | "rag" },
) => apiPatch<ChatSessionItem>(`/chat/sessions/${encodeURIComponent(sessionId)}`, payload);

export const deleteChatSession = (sessionId: string) =>
  apiDelete(`/chat/sessions/${encodeURIComponent(sessionId)}`);

export const listChatMessages = (sessionId: string) =>
  apiGet<ChatMessageItem[]>(`/chat/sessions/${encodeURIComponent(sessionId)}/messages`);
