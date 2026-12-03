import type { BatchUploadResponse, DocumentCapabilities, DocumentOut } from "@/types/api";
import { ApiError, request } from "@/utils/request";

export async function getDocumentCapabilities(): Promise<DocumentCapabilities> {
  const res = await request<DocumentCapabilities>("/documents/capabilities");
  const data = res.data;
  if (
    !data ||
    !(data.max_upload_size_mb > 0) ||
    !Number.isInteger(data.max_batch_files) ||
    data.max_batch_files < 1 ||
    !Array.isArray(data.allowed_extensions) ||
    !data.allowed_extensions.length
  ) {
    throw new ApiError(500, "上传能力配置无效，请稍后重试");
  }
  return data;
}

export async function listDocuments(
  params: { limit?: number; offset?: number } = {},
): Promise<{ items: DocumentOut[]; total: number }> {
  const search = new URLSearchParams();
  if (params.limit != null) search.set("limit", String(params.limit));
  if (params.offset != null) search.set("offset", String(params.offset));
  const qs = search.toString();
  const res = await request<DocumentOut[]>(`/documents${qs ? `?${qs}` : ""}`);
  return { items: res.data ?? [], total: res.data?.length ?? 0 };
}

export async function getDocument(id: string): Promise<DocumentOut> {
  const res = await request<DocumentOut>(`/documents/${encodeURIComponent(id)}`);
  if (!res.data) throw new ApiError(500, "获取文档失败");
  return res.data;
}

export async function uploadDocumentsBatch(
  files: File[],
  options: { topic?: string; effectiveDate?: string } = {},
): Promise<BatchUploadResponse> {
  const form = new FormData();
  for (const file of files) form.append("files", file);
  if (options.topic) form.set("topic", options.topic);
  if (options.effectiveDate) form.set("effective_date", options.effectiveDate);
  const res = await request<BatchUploadResponse>("/documents/batch", { method: "POST", body: form });
  if (!res.data) throw new ApiError(500, "批量上传响应缺少结果数据");
  return res.data;
}

export async function deleteDocument(id: string): Promise<DocumentOut> {
  const res = await request<DocumentOut>(`/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!res.data) throw new ApiError(500, "删除响应缺少文档数据");
  return res.data;
}

export async function purgeDeletedDocuments(): Promise<{ deleted_count: number }> {
  const res = await request<{ deleted_count: number }>("/documents/purge-deleted", { method: "POST" });
  if (!res.data) throw new ApiError(500, "清除响应缺少结果数据");
  return res.data;
}
