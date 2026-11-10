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

/** 融合排名后的一个命中子块 */
export interface AskSource {
  document_id: string;
  seq: number;
  parent_seq: number;
  content: string;
  dense_score: number | null;
  dense_rank: number | null;
  sparse_score: number | null;
  sparse_rank: number | null;
  rrf_score: number;
  rank: number;
  filename: string | null;
  topic: string | null;
}

/** 进入最终上下文的一个父块 */
export interface AskContextBlock {
  document_id: string;
  parent_seq: number;
  filename: string | null;
  topic: string | null;
  content: string;
  truncated: boolean;
  hit_child_seqs: number[];
}

/** 混合检索结果：状态说明 + 命中子块明细 + 预算合并后的父块上下文 */
export interface AskResponse {
  answer: string;
  sources: AskSource[];
  context_blocks: AskContextBlock[];
  context_chars: number;
  budget_chars: number;
}

/** 批量上传中单个文件的结果（成功 / 内容重复 / 失败） */
export interface UploadItemResult {
  filename: string;
  status: "success" | "duplicate" | "failed";
  document: DocumentOut | null;
  error: string | null;
}

/** 批量上传响应：逐文件结果 + 汇总计数 */
export interface BatchUploadResponse {
  total: number;
  succeeded: number;
  failed: number;
  results: UploadItemResult[];
}
