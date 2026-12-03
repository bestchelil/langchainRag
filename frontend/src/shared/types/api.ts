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

export interface DocumentCapabilities {
  max_upload_size_mb: number;
  max_upload_size_bytes?: number;
  max_batch_files: number;
  allowed_extensions: string[];
  size_unit?: string;
}

export interface SourceLocation {
  block_type?: string | null;
  page?: number | null;
  bbox?: string | null;
  anchor_id?: string | null;
}

/** 融合排名后的一个命中子块 */
export interface AskSource extends SourceLocation {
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
  source_metadata: Record<string, unknown> | null;
}

/** 进入最终上下文的一个父块 */
export interface AskContextBlock extends SourceLocation {
  document_id: string;
  parent_seq: number;
  filename: string | null;
  topic: string | null;
  content: string;
  truncated: boolean;
  hit_child_seqs: number[];
  source_metadata: Record<string, unknown> | null;
}

/** 混合检索结果：生成状态、命中子块及预算内的上下文（含可选关系补充）。 */
export interface AskResponse {
  /** clarification = 门控判定需要向用户澄清，此时 answer 为引导语、clarifications 为候选方向。 */
  status: "generated" | "retrieval_only" | "clarification";
  error_code: "GENERATION_FAILED" | null;
  answer: string;
  clarifications: string[];
  gate_action: string | null;
  gate_reason: string | null;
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
