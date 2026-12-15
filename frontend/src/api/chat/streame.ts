import { fetchEventSource } from "@microsoft/fetch-event-source";
import { getStoredToken, setStoredToken } from "@/utils/request";
import type { ChatCitation, ChatToolCall, GraphTriple } from "@/types/api";

export interface StreamCallbacks {
  onThinking?: (delta: string, step?: number) => void;
  onToolCall?: (payload: ChatToolCall) => void;
  onToolResult?: (payload: {
    step: number;
    call_id?: string;
    tool: string;
    output: Record<string, unknown>;
  }) => void;
  onCitation?: (citation: ChatCitation) => void;
  onClarification?: (payload: { reason?: string; source?: string; options: string[] }) => void;
  onToken?: (delta: string) => void;
  onDone?: (payload: {
    answer: string;
    status?: string;
    thinking_trace: string;
    tool_calls: ChatToolCall[];
    citations: ChatCitation[];
    graph_triples?: GraphTriple[];
    graph_summary?: string;
    clarifications?: string[];
    retrieval_meta?: Record<string, unknown>;
  }) => void;
  onError?: (error: Error) => void;
}

/** 参照 WeKnora src/api/chat/streame.ts 使用 fetchEventSource 处理 SSE 流 */
export async function streamChatMessage(
  sessionId: string,
  content: string,
  callbacks: StreamCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  if (token) headers.Authorization = `Bearer ${token}`;

  await fetchEventSource(`/api/chat/sessions/${encodeURIComponent(sessionId)}/messages`, {
    method: "POST",
    headers,
    body: JSON.stringify({ content }),
    signal,
    openWhenHidden: true,
    async onopen(response) {
      if (response.status === 401 && token && getStoredToken() === token) {
        setStoredToken(null);
      }
      if (!response.ok) {
        let msg = `流式对话请求失败 (${response.status})`;
        try {
          const data = await response.json();
          if (typeof data?.message === "string") msg = data.message;
          else if (typeof data?.detail === "string") msg = data.detail;
        } catch {
          /* ignore */
        }
        throw new Error(msg);
      }
    },
    onmessage(ev) {
      if (!ev.data) return;
      let parsed: Record<string, unknown>;
      try {
        parsed = JSON.parse(ev.data) as Record<string, unknown>;
      } catch {
        return;
      }
      if (ev.event === "thinking") {
        callbacks.onThinking?.(String(parsed.delta ?? ""), Number(parsed.step ?? 0));
      } else if (ev.event === "tool_call") {
        callbacks.onToolCall?.(parsed as unknown as ChatToolCall);
      } else if (ev.event === "tool_result") {
        callbacks.onToolResult?.(
          parsed as unknown as {
            step: number;
            call_id?: string;
            tool: string;
            output: Record<string, unknown>;
          },
        );
      } else if (ev.event === "citation") {
        callbacks.onCitation?.(parsed as unknown as ChatCitation);
      } else if (ev.event === "clarification") {
        callbacks.onClarification?.({
          reason: typeof parsed.reason === "string" ? parsed.reason : undefined,
          source: typeof parsed.source === "string" ? parsed.source : undefined,
          options: Array.isArray(parsed.options) ? parsed.options.map(String) : [],
        });
      } else if (ev.event === "token") {
        callbacks.onToken?.(String(parsed.delta ?? ""));
      } else if (ev.event === "error") {
        const msg =
          typeof parsed.message === "string" ? parsed.message : "问答处理出现异常";
        callbacks.onError?.(new Error(msg));
      } else if (ev.event === "done") {
        callbacks.onDone?.(
          parsed as unknown as {
            answer: string;
            status?: string;
            thinking_trace: string;
            tool_calls: ChatToolCall[];
            citations: ChatCitation[];
            graph_triples?: GraphTriple[];
            graph_summary?: string;
            clarifications?: string[];
            retrieval_meta?: Record<string, unknown>;
          },
        );
      }
    },
    onerror(err) {
      const error = err instanceof Error ? err : new Error(String(err));
      callbacks.onError?.(error);
      throw error; // 阻止 fetchEventSource 自动无限重连
    },
  });
}
