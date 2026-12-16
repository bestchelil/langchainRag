import type {
  McpTokenCreatePayload,
  McpTokenCreateResult,
  McpTokenItem,
} from "@/types/api";
import { apiDelete, apiGet, apiPost } from "@/utils/request";

export const listMcpTokens = () => apiGet<McpTokenItem[]>("/mcp/tokens");

export const createMcpToken = (payload: McpTokenCreatePayload) =>
  apiPost<McpTokenCreateResult>("/mcp/tokens", payload);

export const deleteMcpToken = (tokenId: string) =>
  apiDelete<void>(`/mcp/tokens/${encodeURIComponent(tokenId)}`);
