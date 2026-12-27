import { apiDelete, apiGet, apiPatch, apiPost, apiPut, apiUpload } from "@/utils/request";
import type {
  GraphConfig,
  GraphEgoResponse,
  GraphEntityDetailResponse,
  GraphOverviewResponse,
  GraphSearchResponse,
  GraphTestBuildResult,
  KbJobItem,
  KnowledgeBaseDetail,
  KnowledgeBaseItem,
  KnowledgeChunkItem,
  KnowledgeMemberItem,
  KnowledgeSearchHit,
  KnowledgeSourceItem,
  UnifiedUploadResult,
  UploadLimits,
} from "@/types/api";

const kbPath = (id: string) => `/knowledge-bases/${encodeURIComponent(id)}`;

export const listKnowledgeBases = () => apiGet<KnowledgeBaseItem[]>("/knowledge-bases");

export const getUploadLimits = () => apiGet<UploadLimits>("/knowledge-bases/upload-limits");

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

export const reindexKnowledgeBase = (id: string, options?: { asyncProcess?: boolean }) => {
  const qs = options?.asyncProcess ? "?async_process=true" : "";
  return apiPost<{
    generation?: number;
    indexed_count?: number;
    status?: string;
    already_running?: boolean;
    job_id?: string;
    task_id?: string | null;
    job?: KbJobItem;
  }>(`${kbPath(id)}/reindex${qs}`);
};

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

// ===== GraphRAG 接口 =====
export const getGraphConfig = (id: string) => apiGet<GraphConfig>(`${kbPath(id)}/graph-config`);

export const updateGraphConfig = (
  id: string,
  payload: {
    graph_enabled: boolean;
    extraction_mode?: "single_stage" | "two_stage";
    entity_types: string[];
    graph_hops: number;
    graph_chunk_ratio?: number;
    tags?: string[];
    text?: string;
    nodes?: Array<{ name: string; attributes: string[] }>;
    relations?: Array<{ node1: string; node2: string; type: string }>;
    custom_instructions?: string;
  },
) => apiPut<GraphConfig>(`${kbPath(id)}/graph-config`, payload);

export const fabriGraphTags = (id: string) =>
  apiPost<{ tags: string[] }>(`${kbPath(id)}/graph/extract/fabri-tag`);

export const fabriGraphText = (id: string, tags: string[]) =>
  apiPost<{ text: string }>(`${kbPath(id)}/graph/extract/fabri-text`, { tags }, { timeout: 120_000 });

export const extractGraphTextRelation = (
  id: string,
  payload: { text: string; tags: string[]; custom_instructions?: string },
) =>
  apiPost<{
    nodes: Array<{ name: string; attributes: string[] }>;
    relations: Array<{ node1: string; node2: string; type: string }>;
  }>(`${kbPath(id)}/graph/extract/text-relation`, payload, { timeout: 180_000 });

export const testBuildGraph = (
  id: string,
  payload: {
    source_id?: string | null;
    sample_chunks?: number;
    entity_types?: string[] | null;
    extraction_mode?: "single_stage" | "two_stage";
  },
) =>
  apiPost<GraphTestBuildResult>(`${kbPath(id)}/graph/test-build`, payload, {
    timeout: 600_000,
  });

export const getGraphOverview = (
  id: string,
  q?: string,
  limit = 120,
  opts?: {
    maxRelations?: number;
    includeIsolated?: boolean;
    sortBy?: "degree" | "chunks" | "name";
    sourceId?: string;
  },
) => {
  const params = new URLSearchParams({ limit: String(limit) });
  if (q?.trim()) params.set("q", q.trim());
  if (opts?.maxRelations) params.set("max_relations", String(opts.maxRelations));
  if (opts?.includeIsolated === false) params.set("include_isolated", "false");
  if (opts?.sortBy) params.set("sort_by", opts.sortBy);
  if (opts?.sourceId?.trim()) params.set("source_id", opts.sourceId.trim());
  return apiGet<GraphOverviewResponse>(`${kbPath(id)}/graph?${params}`);
};

export const getGraphEgo = (
  id: string,
  entityId: string,
  opts?: { hops?: number; maxNodes?: number; maxRelations?: number },
) => {
  const params = new URLSearchParams({ entity_id: entityId });
  if (opts?.hops) params.set("hops", String(opts.hops));
  if (opts?.maxNodes) params.set("max_nodes", String(opts.maxNodes));
  if (opts?.maxRelations) params.set("max_relations", String(opts.maxRelations));
  return apiGet<GraphEgoResponse>(`${kbPath(id)}/graph/ego?${params}`);
};

export const getGraphEntityDetail = (id: string, entityId: string, maxSourceChunks = 12) => {
  const params = new URLSearchParams({ max_source_chunks: String(maxSourceChunks) });
  return apiGet<GraphEntityDetailResponse>(
    `${kbPath(id)}/graph/entities/${encodeURIComponent(entityId)}?${params}`,
  );
};

export const searchGraph = (
  id: string,
  payload: { query: string; hops?: number; max_nodes?: number; max_relations?: number },
) => apiPost<GraphSearchResponse>(`${kbPath(id)}/graph-search`, payload);

export const rebuildGraph = (id: string) =>
  apiPost<{
    knowledge_base_id: string;
    status?: string;
    already_running?: boolean;
    job_id?: string;
    task_id?: string | null;
    job?: KbJobItem;
    [key: string]: unknown;
  }>(`${kbPath(id)}/graph/rebuild?async_process=true`, { confirm_model_costs: true });

export const rebuildSourceGraph = (id: string, sourceId: string) =>
  apiPost<{
    knowledge_base_id: string;
    source_id: string;
    status?: string;
    already_running?: boolean;
    graph_status?: string;
    job_id?: string;
    task_id?: string | null;
    job?: KbJobItem;
  }>(`${kbPath(id)}/sources/${encodeURIComponent(sourceId)}/graph/rebuild?async_process=true`);
