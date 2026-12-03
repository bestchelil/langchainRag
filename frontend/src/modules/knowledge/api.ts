import { ApiError, errorMessage, getStoredToken, setStoredToken } from "@/shared/http/client";

export interface KnowledgeBase { id: string; name: string }
export interface Source { id: string; filename: string }
export interface Chunk { id: string; sequence: number; content: string; start_offset: number; end_offset: number }
export interface SearchResult { chunk_id: string; source_id: string; filename: string; sequence: number; content: string; score?: number }

// These endpoints return bare arrays, unlike the legacy API's response envelope.
async function getList<T>(path: string): Promise<T[]> {
  const token = getStoredToken();
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      headers: { Accept: "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      signal: AbortSignal.timeout(120_000),
    });
  } catch {
    throw new ApiError(0, "网络连接失败或请求超时，请重试");
  }
  if (response.status === 401 && token && getStoredToken() === token) setStoredToken(null);
  let body: unknown = null;
  try { body = await response.json(); } catch { /* invalid response handled below */ }
  if (!response.ok) throw new ApiError(response.status, errorMessage(body, response.status));
  if (!Array.isArray(body)) throw new ApiError(response.status, "响应不是有效的列表数据");
  return body as T[];
}
async function postObject<T>(path: string, body: BodyInit, contentType?: string): Promise<T> {
  const token = getStoredToken();
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method: "POST", body,
      headers: { Accept: "application/json", ...(contentType ? { "Content-Type": contentType } : {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      signal: AbortSignal.timeout(120_000),
    });
  } catch {
    throw new ApiError(0, "网络连接失败或请求超时；操作可能仍在继续，请刷新后再重试");
  }
  if (response.status === 401 && token && getStoredToken() === token) setStoredToken(null);
  let data: unknown = null;
  try { data = await response.json(); } catch { /* invalid response handled below */ }
  if (!response.ok) throw new ApiError(response.status, errorMessage(data, response.status));
  if (!data || typeof data !== "object" || typeof (data as { id?: unknown }).id !== "string") {
    throw new ApiError(response.status, "响应不是有效的数据，请刷新后确认操作结果");
  }
  return data as T;
}
const basePath = (id: string) => `/knowledge-bases/${encodeURIComponent(id)}`;
export const createKnowledgeBase = (name: string) => postObject<KnowledgeBase>("/knowledge-bases", JSON.stringify({ name }), "application/json");
export const uploadSource = (id: string, file: File) => {
  const body = new FormData();
  body.append("file", file);
  return postObject<Source>(`${basePath(id)}/sources`, body);
};
export const uploadPdfSource = (id: string, file: File) => {
  const body = new FormData();
  body.append("file", file);
  return postObject<Source>(`${basePath(id)}/sources/pdf`, body);
};
export const listKnowledgeBases = () => getList<KnowledgeBase>("/knowledge-bases");
export const listSources = (id: string, offset: number, limit: number) => getList<Source>(`${basePath(id)}/sources?limit=${limit}&offset=${offset}`);
export const listChunks = (id: string, source: string, offset: number, limit: number) => getList<Chunk>(`${basePath(id)}/sources/${encodeURIComponent(source)}/chunks?limit=${limit}&offset=${offset}`);
export const searchLiteral = (id: string, q: string) => getList<SearchResult>(`${basePath(id)}/search-literal?${new URLSearchParams({ q, limit: "50" })}`);
// Vector search may call the configured external embedding provider; the backend owns that configuration.
export const searchVector = (id: string, q: string, topK = 5) => getList<SearchResult>(`${basePath(id)}/search?${new URLSearchParams({ q, top_k: String(topK) })}`);
