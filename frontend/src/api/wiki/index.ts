import { apiDelete, apiGet, apiPost, apiPut } from "@/utils/request";
import type {
  WikiDiagnosticItem,
  WikiFolderItem,
  WikiGraphResponse,
  WikiLintHealth,
  WikiPageDetail,
  WikiPageSummary,
  WikiRevisionItem,
} from "@/types/api";

const wikiBase = (kbId: string) => `/knowledge-bases/${encodeURIComponent(kbId)}/wiki`;
const legacyWikiBase = (kbId: string) => `/knowledge-bases/${encodeURIComponent(kbId)}/wiki-pages`;

// ===== WeKnora 对齐 Wiki v2 API (/wiki/*) =====
export const listWikiPages = (
  kbId: string,
  params: { page_type?: string; folder_id?: string; status?: string; q?: string; limit?: number; offset?: number } = {},
) => {
  const qs = new URLSearchParams();
  if (params.page_type) qs.set("page_type", params.page_type);
  if (params.folder_id) qs.set("folder_id", params.folder_id);
  if (params.status) qs.set("status", params.status);
  if (params.q) qs.set("q", params.q);
  if (params.limit != null) qs.set("limit", String(params.limit));
  if (params.offset != null) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return apiGet<WikiPageSummary[]>(`${wikiBase(kbId)}/pages${query ? `?${query}` : ""}`);
};

export const getWikiPageById = (kbId: string, pageId: string) =>
  apiGet<WikiPageDetail>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}`);

export const getWikiPageBySlug = (kbId: string, slug: string) =>
  apiGet<WikiPageDetail>(`${wikiBase(kbId)}/pages/by-slug?${new URLSearchParams({ slug })}`);

export const createWikiPage = (
  kbId: string,
  payload: {
    title: string;
    slug?: string;
    page_type?: string;
    summary?: string;
    content: string;
    folder_id?: string | null;
    aliases?: string[];
  },
) => apiPost<WikiPageDetail>(`${wikiBase(kbId)}/pages`, payload);

export const updateWikiPage = (
  kbId: string,
  pageId: string,
  payload: {
    expected_version: number;
    title: string;
    summary?: string;
    content: string;
    aliases?: string[];
  },
) => apiPut<WikiPageDetail>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}`, payload);

export const publishWikiPage = (kbId: string, pageId: string, expectedVersion: number) =>
  apiPost<WikiPageDetail>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}/publish`, {
    expected_version: expectedVersion,
  });

export const rollbackWikiPage = (
  kbId: string,
  pageId: string,
  payload: { expected_version: number; target_version: number },
) => apiPost<WikiPageDetail>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}/rollback`, payload);

export const listWikiRevisions = (kbId: string, pageId: string) =>
  apiGet<WikiRevisionItem[]>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}/revisions`);

export const diffWikiPage = (kbId: string, pageId: string, fromVersion: number, toVersion: number) =>
  apiGet<{ from_version: number; to_version: number; diff: string }>(
    `${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}/diff?from_version=${fromVersion}&to_version=${toVersion}`,
  );

export const deleteWikiPage = (kbId: string, pageId: string) =>
  apiDelete(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}`);

export const listWikiFolders = (kbId: string) => apiGet<WikiFolderItem[]>(`${wikiBase(kbId)}/folders`);

export const createWikiFolder = (kbId: string, pathLabels: string[]) =>
  apiPost<WikiFolderItem>(`${wikiBase(kbId)}/folders`, { path_labels: pathLabels });

export const moveWikiPage = (kbId: string, slug: string, folderId: string | null) =>
  apiPut<WikiPageSummary>(`${wikiBase(kbId)}/move-page`, { slug, folder_id: folderId });

export const deleteWikiFolder = (kbId: string, folderId: string) =>
  apiDelete(`${wikiBase(kbId)}/folders/${encodeURIComponent(folderId)}`);

export const ingestWikiTwoPass = (
  kbId: string,
  payload: { source_ids?: string[]; granularity?: "focused" | "standard" | "exhaustive"; language?: string },
) =>
  apiPost<{
    knowledge_base_id: string;
    summary_pages: number;
    created_pages: number;
    updated_pages: number;
    deferred_pages: number;
    folders_assigned: number;
    linkified_pages: number;
  }>(`${wikiBase(kbId)}/ingest`, { ...payload, confirm_model_costs: true });

export const lintWiki = (kbId: string) => apiGet<WikiLintHealth>(`${wikiBase(kbId)}/lint`);

export const repairWikiLinks = (kbId: string) =>
  apiPost<{ linkified_pages: number; health: WikiLintHealth }>(`${wikiBase(kbId)}/lint/fix`);

export const getWikiGraph = (
  kbId: string,
  params: { mode?: string; center?: string; depth?: number; limit?: number } = {},
) => {
  const qs = new URLSearchParams();
  if (params.mode) qs.set("mode", params.mode);
  if (params.center) qs.set("center", params.center);
  if (params.depth != null) qs.set("depth", String(params.depth));
  if (params.limit != null) qs.set("limit", String(params.limit));
  return apiGet<WikiGraphResponse>(`${wikiBase(kbId)}/graph?${qs}`);
};

// ===== 管理员诊断 & 证据审阅接口 (/wiki-pages/*) =====
export const listWikiDiagnostics = (kbId: string, limit = 50, offset = 0) =>
  apiGet<WikiDiagnosticItem[]>(`${legacyWikiBase(kbId)}/diagnostics?limit=${limit}&offset=${offset}`);

export const generateWikiDraftsForSource = (kbId: string, sourceId: string) =>
  apiPost<{ status: string; drafts: WikiPageSummary[] }>(`${legacyWikiBase(kbId)}/generate`, {
    source_id: sourceId,
    confirm_model_costs: true,
  });
