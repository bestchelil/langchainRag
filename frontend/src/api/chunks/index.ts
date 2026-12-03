import { ApiError, request } from "@/utils/request";
import type { MilvusChunkOut, MilvusChunkStats } from "@/types/api";

export async function getChunkStats(): Promise<MilvusChunkStats> {
  const res = await request<MilvusChunkStats>("/chunks/stats");
  if (!res.data) throw new ApiError(500, "获取分块统计失败");
  return res.data;
}

export async function listChunks(limit = 20, offset = 0): Promise<MilvusChunkOut[]> {
  const res = await request<MilvusChunkOut[]>(`/chunks?limit=${limit}&offset=${offset}`);
  return res.data ?? [];
}
