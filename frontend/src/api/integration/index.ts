import { apiPost } from "@/utils/request";
import type { DependenciesHealth } from "@/types/api";

export interface McpJsonRpcResponse<T = unknown> {
  jsonrpc: string;
  id: string | number | null;
  result?: T;
  error?: { code: number; message: string };
}

export const callMcpRpc = <T = unknown>(
  method: string,
  params: Record<string, unknown> = {},
  id: string | number = Date.now(),
) =>
  apiPost<McpJsonRpcResponse<T>>("/mcp", {
    jsonrpc: "2.0",
    id,
    method,
    params,
  });

export const testChannelWebhook = (
  channel: "feishu" | "wecom" | "slack",
  payload: { knowledge_base_id: string; text: string },
) => {
  const path =
    channel === "feishu"
      ? "/channels/feishu/webhook"
      : channel === "wecom"
        ? "/channels/wecom/webhook"
        : "/channels/slack/events";
  return apiPost<{ answer?: string; citations?: unknown[]; challenge?: string }>(path, payload);
};

export async function fetchDependenciesHealth(): Promise<DependenciesHealth> {
  const token = typeof localStorage !== "undefined" ? localStorage.getItem("rag_token") : null;
  const res = await fetch("/health/dependencies", {
    headers: { Accept: "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  });
  return (await res.json()) as DependenciesHealth;
}
