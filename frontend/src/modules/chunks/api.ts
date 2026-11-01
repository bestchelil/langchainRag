import { request } from "@/shared/http/client";
import type { MilvusChunkOut, MilvusChunkStats } from "@/shared/types/api";

/** 分块只读接口：分页取回内容，不包含向量，避免传输无关大字段。 */
export async function listChunks(limit = 20, offset = 0): Promise<MilvusChunkOut[]> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  const response = await request<MilvusChunkOut[]>(`/chunks?${params}`);
  return response.data ?? [];
}

export async function getChunkStats(): Promise<MilvusChunkStats | null> {
  const response = await request<MilvusChunkStats>("/chunks/stats");
  return response.data;
}
