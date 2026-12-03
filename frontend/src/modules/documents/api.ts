import type { BatchUploadResponse, DocumentCapabilities, DocumentOut } from "@/shared/types/api";
import { ApiError, request } from "@/shared/http/client";

export async function getDocumentCapabilities(): Promise<DocumentCapabilities> {
  const res = await request<DocumentCapabilities>("/documents/capabilities");
  const data = res.data;
  if (!data || !(data.max_upload_size_mb > 0) || !Number.isInteger(data.max_batch_files)
    || data.max_batch_files < 1 || !Array.isArray(data.allowed_extensions) || !data.allowed_extensions.length) {
    throw new ApiError(500, "上传能力配置无效，请稍后重试");
  }
  return data;
}

export interface DocumentListParams {
  limit?: number;
  offset?: number;
}

export async function listDocuments(
  params: DocumentListParams = {},
): Promise<{ items: DocumentOut[]; total: number }> {
  const search = new URLSearchParams();
  if (params.limit != null) search.set("limit", String(params.limit));
  if (params.offset != null) search.set("offset", String(params.offset));
  const qs = search.toString();
  const res = await request<DocumentOut[]>(`/documents${qs ? `?${qs}` : ""}`);
  return { items: res.data ?? [], total: res.data?.length ?? 0 };
}

export interface UploadPayload {
  file: File;
  topic?: string;
  effectiveDate?: string;
}

export async function uploadDocument(
  payload: UploadPayload,
): Promise<DocumentOut> {
  const form = new FormData();
  form.set("file", payload.file);
  if (payload.topic) form.set("topic", payload.topic);
  if (payload.effectiveDate) form.set("effective_date", payload.effectiveDate);
  const res = await request<DocumentOut>("/documents", {
    method: "POST",
    body: form,
  });
  if (!res.data) {
    throw new ApiError(500, "上传响应缺少文档数据");
  }
  return res.data;
}

export interface PurgeDeletedResult {
  deleted_count: number;
}

/** 管理员手动物理清除全部已软删除文档（不受定时任务保留期限制）。 */
export async function purgeDeletedDocuments(): Promise<PurgeDeletedResult> {
  const res = await request<PurgeDeletedResult>("/documents/purge-deleted", {
    method: "POST",
  });
  if (!res.data) {
    throw new ApiError(500, "清除响应缺少结果数据");
  }
  return res.data;
}

export async function deleteDocument(id: string): Promise<DocumentOut> {
  const res = await request<DocumentOut>(
    `/documents/${encodeURIComponent(id)}`,
    { method: "DELETE" },
  );
  if (!res.data) {
    throw new ApiError(500, "删除响应缺少文档数据");
  }
  return res.data;
}

/** 查询单个文档状态（上传后前端轮询 ready/failed 用，对应后端 GET /documents/{id}）。 */
export async function getDocument(id: string): Promise<DocumentOut> {
  const res = await request<DocumentOut>(
    `/documents/${encodeURIComponent(id)}`,
  );
  if (!res.data) {
    throw new ApiError(500, "获取文档失败");
  }
  return res.data;
}

export interface BatchUploadOptions {
  topic?: string;
  effectiveDate?: string;
}

/** 一次上传多份文档：字段名固定为 files，对每份文件 append 一次。 */
export async function uploadDocumentsBatch(
  files: File[],
  options: BatchUploadOptions = {},
): Promise<BatchUploadResponse> {
  const form = new FormData();
  // 关键：字段名必须是 files，且对每份文件 append 一次（后端 list[UploadFile] 靠重复字段名识别）
  for (const file of files) {
    form.append("files", file);
  }
  if (options.topic) form.set("topic", options.topic);
  if (options.effectiveDate) form.set("effective_date", options.effectiveDate);
  const res = await request<BatchUploadResponse>("/documents/batch", {
    method: "POST",
    body: form,
  });
  if (!res.data) {
    throw new ApiError(500, "批量上传响应缺少结果数据");
  }
  return res.data;
}
