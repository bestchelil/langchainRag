/** 统一响应 envelope */
export interface ApiResponse<T = unknown> {
  code: number;
  message: string;
  data: T | null;
}

export interface TokenOut {
  access_token: string;
  token_type: string;
}

export interface UserInfo {
  id: string;
  username: string;
  role: "admin" | "uploader" | "viewer" | string;
  tenant_id: string | null;
  disabled: boolean;
}

export interface AuthMeResponse {
  user: UserInfo;
}

export interface JwtPayload {
  sub?: string;
  sub_type?: string;
  role?: string;
  exp?: number;
  [key: string]: unknown;
}

// ===== 旧版主 RAG 文档 & 分块 & 问答 =====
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

export interface DocumentCapabilities {
  max_upload_size_mb: number;
  max_upload_size_bytes?: number;
  max_batch_files: number;
  allowed_extensions: string[];
  size_unit?: string;
}

export interface UploadItemResult {
  filename: string;
  status: "success" | "duplicate" | "failed";
  document: DocumentOut | null;
  error: string | null;
}

export interface BatchUploadResponse {
  total: number;
  succeeded: number;
  failed: number;
  results: UploadItemResult[];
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

export interface SourceLocation {
  block_type?: string | null;
  page?: number | null;
  bbox?: string | null;
  anchor_id?: string | null;
}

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

export interface AskResponse {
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

// ===== 隔离知识库 (WeKnora 对齐) =====
export interface KnowledgeBaseItem {
  id: string;
  name: string;
}

export interface KnowledgeBaseDetail {
  id: string;
  name: string;
  description: string | null;
  embedding_model_id: string;
  active_generation: number;
  chunk_config: Record<string, unknown> | null;
  retrieval_config: Record<string, unknown> | null;
  created_by: string;
  created_at: string | null;
  source_count?: number;
}

export interface KnowledgeMemberItem {
  user_id: string;
  username: string;
  role: "owner" | "editor" | "viewer";
  system_role: string | null;
}

export interface KnowledgeSourceItem {
  id: string;
  filename: string;
  source_type?: string;
  status?: string;
  failed_stage?: string | null;
  error_message?: string | null;
  graph_status?: string | null;
  graph_error?: string | null;
  parent_count?: number;
  child_count?: number;
  indexed_chunk_count?: number;
  parser_engine?: string | null;
}

export interface UnifiedUploadResult {
  id: string;
  filename: string;
  status: string;
  parent_count: number;
  child_count: number;
  image_count: number;
  indexed_count: number;
}

export interface KnowledgeChunkItem {
  id: string;
  sequence: number;
  content: string;
  start_offset: number;
  end_offset: number;
  chunk_role?: string | null;
  parent_id?: string | null;
  block_type?: string | null;
  page?: number | null;
  locators?: unknown[];
}

export interface KnowledgeSearchHit {
  chunk_id: string;
  source_id: string;
  knowledge_base_id?: string;
  filename: string;
  sequence: number;
  content: string;
  score?: number;
  dense_score?: number | null;
  sparse_score?: number | null;
  rrf_score?: number | null;
  rerank_score?: number | null;
  page?: number | null;
  locators?: unknown[];
  parent_id?: string | null;
  parent_content?: string;
}

// ===== Wiki (WeKnora 对齐) =====
export interface WikiEvidenceChunk {
  chunk_id: string;
  source_id: string;
  filename: string;
  page: number | null;
  content: string;
}

export interface WikiPageSummary {
  id: string;
  knowledge_base_id: string;
  slug: string;
  title: string;
  page_type: string;
  summary: string;
  version: number;
  status: string;
  published_version: number | null;
  human_edited: boolean;
  last_edit_source: string;
  folder_id: string | null;
  category_path: string[];
  aliases: string[];
  in_links: string[];
  out_links: string[];
  source_refs: string[];
  chunk_refs: string[];
  evidence_refs: { chunk_id: string; document_id: string }[];
  updated_at: string | null;
}

export interface WikiPageDetail extends WikiPageSummary {
  content: string;
  evidence_chunks?: WikiEvidenceChunk[];
}

export interface WikiFolderItem {
  id: string;
  parent_id: string | null;
  name: string;
  slug: string;
  depth: number;
}

export interface WikiRevisionItem {
  version: number;
  title: string;
  page_type?: string;
  summary?: string;
  edit_source?: string;
  created_at?: string | null;
}

export interface WikiLintHealth {
  total_pages: number;
  broken_links: Array<{ slug: string; target: string }>;
  orphan_pages: string[];
  stale_evidence?: string[];
  [key: string]: unknown;
}

export interface WikiGraphNode {
  id: string;
  slug: string;
  title: string;
  page_type: string;
  status?: string;
  degree?: number;
}

export interface WikiGraphEdge {
  source: string;
  target: string;
  weight?: number;
}

export interface WikiGraphResponse {
  mode: string;
  nodes: WikiGraphNode[];
  edges: WikiGraphEdge[];
  clusters?: unknown[];
}

export interface WikiDiagnosticItem {
  id: string;
  status: "valid" | "invalid";
  title?: string;
}

// ===== GraphRAG =====
export interface GraphConfig {
  knowledge_base_id: string;
  graph_enabled: boolean;
  entity_types: string[];
  graph_hops: number;
  available_entity_types: string[];
}

export interface GraphEntityNode {
  id: string;
  name: string;
  entity_type: string;
  description: string;
  degree?: number;
  source_chunk_count?: number;
  source_chunk_ids?: string[];
}

export interface GraphRelationEdge {
  id: string;
  source_entity_id: string;
  target_entity_id: string;
  source_name?: string;
  target_name?: string;
  relation_type: string;
  weight: number;
  source_chunk_id?: string | null;
  source_chunk_ids?: string[];
}

export interface GraphTriple {
  id?: string;
  knowledge_base_id?: string;
  source: string;
  relation: string;
  target: string;
  weight?: number;
  source_entity_id?: string;
  target_entity_id?: string;
  source_chunk_ids?: string[];
}

export interface GraphOverviewResponse {
  knowledge_base_id?: string;
  entities: GraphEntityNode[];
  relations: GraphRelationEdge[];
  stats?: {
    total_entities: number;
    total_relations: number;
  };
}

export interface GraphSearchResponse {
  knowledge_base_id: string;
  query: string;
  entities: GraphEntityNode[];
  relations: GraphRelationEdge[];
  triples?: GraphTriple[];
  source_chunks: Array<{
    chunk_id: string;
    source_id?: string;
    filename?: string;
    page?: number | null;
    sequence?: number;
    content: string;
  }>;
  meta: Record<string, unknown>;
}

// ===== 数据源连接器 =====
export type ConnectorType = "local_dir" | "web_crawl" | "s3" | "notion";

export interface ConnectorItem {
  id: string;
  knowledge_base_id: string;
  connector_type: ConnectorType | string;
  name: string;
  config: Record<string, unknown>;
  secret_keys: string[];
  secrets_masked: Record<string, unknown>;
  cursor_state: Record<string, unknown>;
  cron_expr?: string | null;
  enabled: boolean;
  last_sync_at?: string | null;
  last_sync_status?: string | null;
  last_error?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface ConnectorCreatePayload {
  connector_type: ConnectorType | string;
  name: string;
  config: Record<string, unknown>;
  secrets?: Record<string, unknown>;
  cron_expr?: string | null;
  enabled?: boolean;
}

export interface ConnectorUpdatePayload {
  name?: string;
  config?: Record<string, unknown>;
  secrets?: Record<string, unknown>;
  clear_secrets?: string[];
  cron_expr?: string | null;
  enabled?: boolean;
}

export interface SyncJobItem {
  id: string;
  knowledge_base_id: string;
  connector_id: string;
  trigger_type: string;
  triggered_by?: string | null;
  status: string;
  scanned_count: number;
  added_count: number;
  updated_count: number;
  skipped_count: number;
  deleted_count: number;
  failed_count: number;
  cursor_before?: Record<string, unknown> | null;
  cursor_after?: Record<string, unknown> | null;
  error_message: string | null;
  item_errors: Array<{ external_id: string; filename: string; error: string }>;
  started_at?: string | null;
  finished_at?: string | null;
  created_at: string | null;
}

// ===== MCP Server & IM Channels (Extension-3C) =====
export interface McpTokenItem {
  id: string;
  name: string;
  token_prefix: string;
  knowledge_base_ids: string[];
  enabled: boolean;
  expires_at?: string | null;
  last_used_at?: string | null;
  created_at?: string | null;
}

export interface McpTokenCreatePayload {
  name: string;
  knowledge_base_ids: string[];
  expires_at?: string | null;
}

export interface McpTokenCreateResult extends McpTokenItem {
  token: string;
}

export type ImPlatform = "feishu" | "wecom" | "dingtalk";

export interface ImChannelItem {
  id: string;
  knowledge_base_id: string;
  platform: ImPlatform | string;
  name: string;
  config: Record<string, unknown>;
  secret_keys: string[];
  secrets_masked: Record<string, unknown>;
  enabled: boolean;
  last_event_at?: string | null;
  created_at?: string | null;
}

export interface ImChannelCreatePayload {
  platform: ImPlatform;
  name: string;
  config?: Record<string, unknown>;
  secrets?: Record<string, string>;
  enabled?: boolean;
}

// ===== 多轮 ReAct 对话 =====
export interface ChatSessionItem {
  id: string;
  title: string;
  knowledge_base_ids: string[];
  agent_mode: "react" | "rag" | string;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface ChatCitation {
  index?: number;
  chunk_id: string;
  source_id?: string;
  knowledge_base_id?: string;
  filename?: string;
  page?: number | null;
  sequence?: number;
  content?: string;
  parent_content?: string;
  score?: number;
  dense_score?: number | null;
  sparse_score?: number | null;
  rrf_score?: number | null;
  rerank_score?: number | null;
  graph_score?: number | null;
  retrieval_channels?: string[];
  locators?: unknown[];
}

export interface ChatToolCall {
  step: number;
  call_id?: string;
  tool: string;
  args: Record<string, unknown>;
  output?: Record<string, unknown>;
}

export interface ChatMessageItem {
  id?: string;
  role: "user" | "assistant" | "system";
  content: string;
  status?: string;
  thinking_trace?: string | null;
  tool_calls?: ChatToolCall[];
  citations?: ChatCitation[];
  graph_triples?: GraphTriple[];
  clarifications?: string[];
  created_at?: string | null;
  /** 仅前端用于展示旧 /api/ask 检索直答的完整上下文 */
  askResult?: AskResponse;
}

// ===== 系统健康 =====
export interface DependenciesHealth {
  status: "ok" | "unavailable";
  checks: {
    database: string;
    broker: string;
    vector_store: string;
    worker: string;
  };
  model: string;
}
