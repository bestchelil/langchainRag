import { apiDelete, apiGet, apiPost, apiPut } from "@/utils/request";
import type {
  KbJobItem,
  WikiFolderItem,
  WikiGraphResponse,
  WikiLintHealth,
  WikiPageDetail,
  WikiPageSummary,
  WikiRevisionItem,
} from "@/types/api";

const wikiBase = (kbId: string) => `/knowledge-bases/${encodeURIComponent(kbId)}/wiki`;

export interface WikiConfigState {
  wiki_enabled: boolean;
  wiki_granularity: "concise" | "standard" | "deep";
  wiki_language: string;
  wiki_auto_sync: boolean;
}

export interface WikiIngestResult {
  status: string;
  already_running?: boolean;
  job_id?: string | null;
  job?: KbJobItem;
  task_id?: string | null;
  created_pages?: number;
  updated_pages?: number;
  skipped_human_edited?: number;
  failed_pages?: number;
  linked_pages?: number;
  stale_refreshed?: number;
  pages_touched?: string[];
}

export const getWikiConfig = (kbId: string) =>
  apiGet<WikiConfigState>(`${wikiBase(kbId)}/config`);

export const updateWikiConfig = (kbId: string, payload: WikiConfigState) =>
  apiPut<WikiConfigState>(`${wikiBase(kbId)}/config`, payload);

export const listWikiPages = (
  kbId: string,
  params?: {
    folder_id?: string;
    page_type?: string;
    status?: string;
    q?: string;
    limit?: number;
    offset?: number;
  },
) => {
  const qs = new URLSearchParams();
  if (params?.folder_id) qs.set("folder_id", params.folder_id);
  if (params?.page_type) qs.set("page_type", params.page_type);
  if (params?.status) qs.set("status", params.status);
  if (params?.q) qs.set("q", params.q);
  if (params?.limit) qs.set("limit", String(params.limit));
  if (params?.offset) qs.set("offset", String(params.offset));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiGet<{ items: WikiPageSummary[]; total: number }>(`${wikiBase(kbId)}/pages${suffix}`);
};

export const getWikiPage = (kbId: string, pageId: string) =>
  apiGet<WikiPageDetail>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}`);

export const getWikiPageBySlug = (kbId: string, slug: string) =>
  apiGet<WikiPageDetail>(`${wikiBase(kbId)}/pages/by-slug?slug=${encodeURIComponent(slug)}`);

export const createWikiPage = (
  kbId: string,
  payload: {
    title: string;
    content: string;
    slug?: string;
    page_type?: string;
    summary?: string;
    folder_id?: string | null;
    aliases?: string[];
    status?: "draft" | "published";
    chunk_ids?: string[];
  },
) => apiPost<WikiPageDetail>(`${wikiBase(kbId)}/pages`, payload);

export const updateWikiPage = (
  kbId: string,
  pageId: string,
  payload: {
    expected_version: number;
    title: string;
    content: string;
    summary?: string;
    aliases?: string[];
    status?: "draft" | "published" | "stale";
  },
) => apiPut<WikiPageDetail>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}`, payload);

export const publishWikiPage = (kbId: string, pageId: string, expected_version: number) =>
  apiPost<WikiPageDetail>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}/publish`, {
    expected_version,
  });

export const rollbackWikiPage = (
  kbId: string,
  pageId: string,
  payload: { expected_version: number; target_version: number },
) => apiPost<WikiPageDetail>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}/rollback`, payload);

export const deleteWikiPage = (kbId: string, pageId: string) =>
  apiDelete<{ deleted: boolean }>(`${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}`);

export const listWikiRevisions = (kbId: string, pageId: string) =>
  apiGet<{ items: WikiRevisionItem[] }>(
    `${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}/revisions`,
  );

export const diffWikiRevisions = (
  kbId: string,
  pageId: string,
  fromVersion: number,
  toVersion: number,
) =>
  apiGet<{ from_version: number; to_version: number; diff: string }>(
    `${wikiBase(kbId)}/pages/${encodeURIComponent(pageId)}/diff?from_version=${fromVersion}&to_version=${toVersion}`,
  );

export const listWikiFolders = (kbId: string) =>
  apiGet<{ items: WikiFolderItem[] }>(`${wikiBase(kbId)}/folders`);

export const createWikiFolder = (kbId: string, path_labels: string[]) =>
  apiPost<WikiFolderItem>(`${wikiBase(kbId)}/folders`, { path_labels });

export const moveWikiPage = (kbId: string, slug: string, folder_id: string | null) =>
  apiPut<WikiPageSummary>(`${wikiBase(kbId)}/move-page`, { slug, folder_id });

export const deleteWikiFolder = (kbId: string, folderId: string) =>
  apiDelete<{ deleted: boolean }>(`${wikiBase(kbId)}/folders/${encodeURIComponent(folderId)}`);

export const ingestWiki = (
  kbId: string,
  payload: {
    confirm_model_costs: boolean;
    source_ids?: string[];
    granularity?: "concise" | "standard" | "deep";
    language?: string;
    refresh_stale_only?: boolean;
    async_process?: boolean;
  },
) => apiPost<WikiIngestResult>(`${wikiBase(kbId)}/ingest`, payload);

export const getWikiLint = (kbId: string) =>
  apiGet<WikiLintHealth>(`${wikiBase(kbId)}/lint`);

export const fixWikiLint = (kbId: string) =>
  apiPost<{ removed_links: number; health: WikiLintHealth }>(`${wikiBase(kbId)}/lint/fix`, {});

export const getWikiGraph = (
  kbId: string,
  params?: { mode?: "full" | "local"; center?: string; depth?: number; limit?: number },
) => {
  const qs = new URLSearchParams();
  if (params?.mode) qs.set("mode", params.mode);
  if (params?.center) qs.set("center", params.center);
  if (params?.depth) qs.set("depth", String(params.depth));
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiGet<WikiGraphResponse>(`${wikiBase(kbId)}/graph${suffix}`);
};
