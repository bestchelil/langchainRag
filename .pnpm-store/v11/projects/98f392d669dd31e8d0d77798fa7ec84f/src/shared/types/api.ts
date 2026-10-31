/** 统一响应 envelope：code=0 成功，非 0 对齐 HTTP 状态码 */
export interface ApiResponse<T = unknown> {
  code: number;
  message: string;
  data: T | null;
}

export interface DocumentOut {
  id: string;
  filename: string;
  content_type: string;
  topic: string | null;
  effective_date: string | null;
  status: string;
  error_message: string | null;
  chunk_count: number;
  index_version: number;
  created_at: string;
}

export interface MilvusChunkOut {
  id: string;
  document_id: string;
  seq: number;
  content: string;
  filename: string | null;
  topic: string | null;
}

export interface MilvusChunkStats {
  collection: string;
  dimension: number;
  total_chunks: number;
  indexed_documents: number;
}

export interface TokenOut {
  access_token: string;
  token_type: string;
}

/** JWT payload（非标准 claim 放宽为 unknown） */
export interface JwtPayload {
  sub?: string;
  role?: string;
  exp?: number;
  [key: string]: unknown;
}
