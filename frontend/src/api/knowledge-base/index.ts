import { apiDelete, apiGet, apiPatch, apiPost, apiPut, apiUpload } from "@/utils/request";
import type {
  GraphConfig,
  GraphOverviewResponse,
  GraphSearchResponse,
  KnowledgeBaseDetail,
  KnowledgeBaseItem,
  KnowledgeChunkItem,
  KnowledgeMemberItem,
  KnowledgeSearchHit,
  KnowledgeSourceItem,
  UnifiedUploadResult,
} from "@/types/api";

const kbPath = (id: string) => `/knowledge-bases/${encodeURIComponent(id)}`;

export const listKnowledgeBases = () => apiGet<KnowledgeBaseItem[]>("/knowledge-bases");

export const getKnowledgeBaseDetail = (id: string) => apiGet<KnowledgeBaseDetail>(kbPath(id));

export const createKnowledgeBase = (payload: { name: string; description?: string | null }) =>
  apiPost<KnowledgeBaseItem>("/knowledge-bases", payload);

export const updateKnowledgeBase = (
  id: string,
  payload: {
    name?: string;
    description?: string | null;
    chunk_config?: Record<string, unknown> | null;
    retrieval_config?: Record<string, unknown> | null;
  },
) => apiPatch<KnowledgeBaseDetail>(kbPath(id), payload);

export const deleteKnowledgeBase = (id: string) => apiDelete(kbPath(id));

export const listKbMembers = (id: string) => apiGet<KnowledgeMemberItem[]>(`${kbPath(id)}/members`);

export const upsertKbMember = (
  id: string,
  payload: { user_id: string; role: "owner" | "editor" | "viewer" },
) => apiPost<{ knowledge_base_id: string; user_id: string; role: string }>(`${kbPath(id)}/members`, payload);

export const removeKbMember = (id: string, userId: string) =>
  apiDelete(`${kbPath(id)}/members/${encodeURIComponent(userId)}`);

export const listSources = (id: string, offset = 0, limit = 50, includeMeta = true) =>
  apiGet<KnowledgeSourceItem[]>(
    `${kbPath(id)}/sources?limit=${limit}&offset=${offset}&include_meta=${includeMeta}`,
  );

export const uploadUnifiedSource = (
  id: string,
  file: File,
  options: { engine?: string; asyncProcess?: boolean } = {},
) => {
  const form = new FormData();
  form.append("file", file);
  const params = new URLSearchParams();
  if (options.engine) params.set("engine", options.engine);
  if (options.asyncProcess) params.set("async_process", "true");
  const qs = params.toString();
  return apiUpload<UnifiedUploadResult>(`${kbPath(id)}/sources/upload${qs ? `?${qs}` : ""}`, form);
};

export const deleteSource = (id: string, sourceId: string) =>
  apiDelete<{ deleted: boolean; source_id: string }>(
    `${kbPath(id)}/sources/${encodeURIComponent(sourceId)}`,
  );

export const retrySource = (
  id: string,
  sourceId: string,
  options: { asyncProcess?: boolean; forceReparse?: boolean } = {},
) => {
  const params = new URLSearchParams();
  if (options.asyncProcess) params.set("async_process", "true");
  if (options.forceReparse) params.set("force_reparse", "true");
  const qs = params.toString();
  return apiPost<UnifiedUploadResult>(
    `${kbPath(id)}/sources/${encodeURIComponent(sourceId)}/retry${qs ? `?${qs}` : ""}`,
  );
};

export const reindexKnowledgeBase = (id: string) =>
  apiPost<{ generation: number; indexed_count: number }>(`${kbPath(id)}/reindex`);

export const listSourceChunks = (
  id: string,
  sourceId: string,
  offset = 0,
  limit = 50,
  includeMeta = true,
) =>
  apiGet<KnowledgeChunkItem[]>(
    `${kbPath(id)}/sources/${encodeURIComponent(sourceId)}/chunks?limit=${limit}&offset=${offset}&include_meta=${includeMeta}`,
  );

export const searchLiteral = (id: string, q: string, limit = 50) =>
  apiGet<KnowledgeSearchHit[]>(
    `${kbPath(id)}/search-literal?${new URLSearchParams({ q, limit: String(limit) })}`,
  );

export const searchVector = (
  id: string,
  q: string,
  topK = 5,
  expandParents = true,
  mode: "hybrid" | "dense" | "sparse" = "hybrid",
) =>
  apiGet<KnowledgeSearchHit[]>(
    `${kbPath(id)}/search?${new URLSearchParams({
      q,
      top_k: String(topK),
      expand_parents: String(expandParents),
      mode,
    })}`,
  );

export const getAssetUrl = (kbId: string, sourceId: string, filename: string) =>
  `/api${kbPath(kbId)}/assets/${encodeURIComponent(sourceId)}/${encodeURIComponent(filename)}`;

// ===== GraphRAG API =====
export const getGraphConfig = (id: string) => apiGet<GraphConfig>(`${kbPath(id)}/graph-config`);

export const updateGraphConfig = (
  id: string,
  payload: { graph_enabled: boolean; entity_types: string[]; graph_hops: number },
) => apiPut<GraphConfig>(`${kbPath(id)}/graph-config`, payload);

export const getGraphOverview = (id: string, q?: string, limit = 80) => {
  const params = new URLSearchParams({ limit: String(limit) });
  if (q?.trim()) params.set("q", q.trim());
  return apiGet<GraphOverviewResponse>(`${kbPath(id)}/graph?${params}`);
};

export const searchGraph = (
  id: string,
  payload: { query: string; hops?: number; max_nodes?: number; max_relations?: number },
) => apiPost<GraphSearchResponse>(`${kbPath(id)}/graph-search`, payload);

export const rebuildGraph = (id: string) =>
  apiPost<{ knowledge_base_id: string; [key: string]: unknown }>(`${kbPath(id)}/graph/rebuild`, {
    confirm_model_costs: true,
  });
