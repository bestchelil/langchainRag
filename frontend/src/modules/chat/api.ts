import { getStoredToken, request } from "@/shared";

export interface ChatSession {
  id: string;
  title: string;
  knowledge_base_ids: string[];
  agent_mode: string;
}

export interface ChatCitation {
  chunk_id: string;
  source_id?: string;
  knowledge_base_id?: string;
  filename?: string;
  page?: number | null;
}

export interface ChatToolCall {
  step: number;
  tool: string;
  args: Record<string, unknown>;
}

export interface ChatMessage {
  id?: string;
  role: "user" | "assistant" | "system";
  content: string;
  thinking_trace?: string | null;
  tool_calls?: ChatToolCall[];
  citations?: ChatCitation[];
}

export interface SseCallbacks {
  onThinking?: (delta: string) => void;
  onToolCall?: (payload: ChatToolCall) => void;
  onCitation?: (citation: ChatCitation) => void;
  onToken?: (delta: string) => void;
  onDone?: (payload: {
    answer: string;
    thinking_trace: string;
    tool_calls: ChatToolCall[];
    citations: ChatCitation[];
  }) => void;
}

async function apiJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await request<T>(path, init);
  return res as unknown as T;
}

export function listKnowledgeBases(): Promise<{ id: string; name: string }[]> {
  return apiJson("/knowledge-bases");
}

export function listChatSessions(): Promise<ChatSession[]> {
  return apiJson("/chat/sessions");
}

export function createChatSession(title: string, knowledgeBaseIds: string[]): Promise<ChatSession> {
  return apiJson("/chat/sessions", {
    method: "POST",
    body: JSON.stringify({ title, knowledge_base_ids: knowledgeBaseIds, agent_mode: "react" }),
  });
}

export function listChatMessages(sessionId: string): Promise<ChatMessage[]> {
  return apiJson(`/chat/sessions/${encodeURIComponent(sessionId)}/messages`);
}

export async function streamChatMessage(
  sessionId: string,
  content: string,
  callbacks: SseCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const token = getStoredToken();
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;

  const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sessionId)}/messages`, {
    method: "POST",
    headers,
    body: JSON.stringify({ content }),
    signal,
  });
  if (!resp.ok || !resp.body) {
    throw new Error(`流式对话请求失败 (${resp.status})`);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";

    for (const frame of frames) {
      let eventName = "message";
      let dataLine = "";
      for (const line of frame.split("\n")) {
        if (line.startsWith("event:")) eventName = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
      }
      if (!dataLine) continue;
      const parsed = JSON.parse(dataLine) as Record<string, unknown>;
      if (eventName === "thinking") callbacks.onThinking?.(String(parsed.delta ?? ""));
      else if (eventName === "tool_call") callbacks.onToolCall?.(parsed as unknown as ChatToolCall);
      else if (eventName === "citation") callbacks.onCitation?.(parsed as unknown as ChatCitation);
      else if (eventName === "token") callbacks.onToken?.(String(parsed.delta ?? ""));
      else if (eventName === "done") {
        callbacks.onDone?.(
          parsed as unknown as {
            answer: string;
            thinking_trace: string;
            tool_calls: ChatToolCall[];
            citations: ChatCitation[];
          },
        );
      }
    }
  }
}
