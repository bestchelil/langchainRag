"""应用配置：通过 pydantic-settings 从 backend/.env 与环境变量加载。

设计要点：
- extra="forbid"：.env 里出现拼写错误或未知键会立刻报错，而不是被静默忽略。
- 必填字段（deepseek_api_key / database_url / jwt_secret_key）无默认值，
  强制调用方显式提供，避免「忘了配却跑起来」。
"""

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 后端包根目录（backend/），upload_path 等相对路径以此为基准解析。
BACKEND_ROOT = Path(__file__).resolve().parents[1]

# 参考 WeKnora internal/utils/filesize.go：全链路统一使用单一部署期上限（默认 50 MiB）
DEFAULT_MAX_FILE_SIZE_MB = 50
# multipart / gRPC 封包余量（1 MiB），避免刚好达到上限的文件因协议头被误拒
UPLOAD_ENVELOPE_SLACK_BYTES = 1024 * 1024


class Settings(BaseSettings):
    app_name: str = "langchainRag 知识库"
    qa_assistant_role: str = Field(default="知识库问答助手", min_length=1, max_length=200)
    debug: bool = False  # 生产默认关闭；本地开发在 .env 里显式 DEBUG=true
    api_prefix: str = "/api"

    # DeepSeek 大模型
    deepseek_api_key: str
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_temperature: float = 0.7
    # 部分聚合网关（如 free.hiyo.top）只允许特定 Coding 客户端的 User-Agent，
    # 留空 = 不覆盖（走 SDK 默认 UA）。
    deepseek_user_agent: str = ""
    database_url: str

    # —— 数据库连接池（阶段 2）——
    db_pool_size: int = 10  # 连接池常驻连接数
    db_max_overflow: int = 20  # 峰值可额外扩容的连接数
    db_pool_timeout: int = 30  # 取连接超时（秒）

    # 上传（统一以 MAX_FILE_SIZE_MB 为单一事实源；保留旧别名字段兼容已有配置）
    upload_path: Path = BACKEND_ROOT / "data" / "upload"
    max_file_size_mb: int | None = Field(default=None, gt=0)
    max_upload_size: int = Field(default=DEFAULT_MAX_FILE_SIZE_MB, gt=0)  # 单位：MiB（旧别名）

    # —— Embedding（OpenAI 兼容端点；DeepSeek 不提供 embeddings，需单独接）——
    embedding_base_url: str = ""  # 留空 = 未启用向量化；填兼容 /embeddings 的端点
    embedding_api_key: str = ""  # 向量化必须填，否则 index 会明确报错
    embedding_model: str = "BAAI/bge-m3"  # 默认 bge-m3（1024 维）
    embedding_dim: int = 1024  # 必须与 embedding_model 实际输出维度一致，建 collection 用
    embedding_batch_size: int = Field(default=10, ge=1, le=256)  # 单次 /embeddings 切片条数

    # —— Milvus ——
    milvus_uri: str = "./milvus.db"  # Lite；Docker standalone 改 http://localhost:19530
    milvus_collection: str = "tech_doc_chunks"
    milvus_batch_size: int = 100  # 单次 insert 条数
    # 隔离知识库向量路径；默认留空以防止回退到旧集合。
    isolated_milvus_uri: str = ""
    isolated_milvus_collection: str = ""

    # —— Celery 任务队列 ——
    # broker 用 Redis db 0（存待办消息），result backend 用 db 1（存任务结果），互不干扰。
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"

    # 服务监听（生产默认只监听本机、关闭热重载）
    host: str = "127.0.0.1"
    port: int = 8000
    reload: bool = False
    log_level: str = "INFO"

    # —— 安全（阶段 1）——
    jwt_secret_key: str  # 必填：JWT 签名密钥，生产从 KMS/密钥平台注入
    jwt_algorithm: str = "HS256"  # 签名算法
    jwt_expire_minutes: int = Field(default=30, gt=0)  # 所有角色的过期时间（分钟）
    rate_limit_enabled: bool = False  # 默认关闭接口限流；需要时可通过 RATE_LIMIT_ENABLED=true 开启
    cors_origins: list[str] = []  # CORS 白名单，.env 里写 JSON 数组

    # —— 检索链路（父子块混合检索，docs/11）——
    parent_chunk_size: int = 1200  # 父块上限（字符）：上下文粒度
    parent_chunk_overlap: int = 0  # 父块不重叠：父块要拼接进同一上下文，重叠=重复内容
    child_chunk_size: int = 250  # 子块上限（字符）：召回粒度，短文本向量更聚焦
    child_chunk_overlap: int = 50  # 子块尾部重叠：召回边界容错
    retrieval_recall_k: int = 20  # 每路各自召回条数（融合前）；融合后取 top_k
    retrieval_rrf_k: int = 60  # RRF 常数 k：越大对排名靠后项越宽容
    # 可选开启：在截断处保护两条 Dense 头部结果
    retrieval_dense_head_protection_enabled: bool = False
    retrieval_budget_chars: int = 4000  # 上下文预算（字符）：父块合并的总闸门
    retrieval_relation_expansion_enabled: bool = True  # 仅 v2 生效；使用剩余上下文预算
    # 查询侧标识符扩展（方案C）：查询时用 LLM 扩出候选英文标识符增强 BM25 字面召回。
    # 默认关闭；端点走独立 query_expansion_* 配置，空值回退到 deepseek_*（与问答主模型解耦）。
    retrieval_query_expansion_enabled: bool = False
    query_expansion_base_url: str = ""  # 空 = 复用 deepseek_base_url
    query_expansion_api_key: str = ""  # 空 = 复用 deepseek_api_key
    query_expansion_model: str = ""  # 空 = 复用 deepseek_model
    query_expansion_user_agent: str = ""  # 空 = 复用 deepseek_user_agent
    query_expansion_max_tokens: int = 8000  # 推理模型 reasoning 链较长，需留足预算
    # Multi-Query 扩充 + 加权 RRF 融合（docs/25）：原 query(权重1.0) + K 改写(权重 w)
    # 每路 dense+sparse → 加权 RRF。改写是「检索探针」非答案内容；失败回退原 query 单路。
    # 端点复用 query_expansion_*（空值回退 deepseek_*）。
    retrieval_multi_query_enabled: bool = False
    multi_query_k: int = 3  # 每题的改写查询数
    multi_query_weight: float = 0.5  # 改写查询的融合权重（原 query 恒为 1.0）
    multi_query_max_tokens: int = 16000  # 推理模型批量改写 reasoning 链较长，需留足预算
    # —— 澄清门控（RAC ask-or-answer，docs/25）：检索后判断「直接答 or 向用户澄清」——
    # 门控判断是轻任务（读块→yes/no），用轻量非推理模型（minimax-m3.1-flash）；
    # 澄清生成是强任务（要 grounded 候选方向），用强推理模型（V4.1 Flash）。
    # gate_*/clarify_* 空值回退到 deepseek_*（与主模型解耦）。
    retrieval_gate_enabled: bool = False
    gate_base_url: str = ""
    gate_api_key: str = ""
    gate_model: str = "minimax-m3.1-flash"
    gate_user_agent: str = ""
    gate_max_tokens: int = 1000
    gate_temperature: float = 0.1
    clarify_base_url: str = ""
    clarify_api_key: str = ""
    clarify_model: str = ""
    clarify_user_agent: str = ""
    clarify_max_tokens: int = 8000
    clarify_temperature: float = 0.2
    # 零成本门控信号阈值：top-K 子块最频繁文档占比 < 此值 → 判定「文档分散」→ 澄清。
    gate_doc_concentration_threshold: float = 1.0
    gate_top_k: int = 10  # 门控信号统计所用子块条数
    # 实验性同页版面分组；不会自动改动已有文档。
    layout_grouping_enabled: bool = False

    # 隔离 PDF 导入：所有传输配置均由服务端控制。
    isolated_pdf_import_enabled: bool = False
    isolated_pdf_proto_dir: str = ""
    isolated_pdf_grpc_address: str = ""
    isolated_pdf_grpc_tls: bool = False
    isolated_pdf_grpc_token: str = ""
    isolated_pdf_grpc_timeout: float = Field(default=120, gt=0, le=1800)
    isolated_pdf_max_bytes: int = Field(default=20 * 1024 * 1024, gt=0, le=50 * 1024 * 1024)

    # —— pdfchain：unstructured hi_res 重解析链（可选，默认关闭）——
    pdfchain_enabled: bool = False  # 启用后 PDF 优先走 backend/pdfchain（OCR+版面+表格）
    pdfchain_json_dir: str = ""  # 预解析 JSON 落盘目录；空 = backend/data/parsed

    # —— WeKnora 风格多引擎文档解析与 docreader gRPC ——
    docreader_address: str = ""
    docreader_engine: str = "auto"
    docreader_tls: bool = False
    docreader_auth_token: str = ""
    docreader_proto_dir: str = ""
    docreader_timeout: float = 1800.0
    docreader_allow_local_fallback: bool = False
    docreader_parser_rules: list[dict[str, Any]] = []
    mineru_endpoint: str = ""
    mineru_api_key: str = ""
    mineru_server_api_key: str = ""
    paddleocr_vl_endpoint: str = ""
    paddleocr_vl_cloud_token: str = ""
    pdf_force_scanned: bool = False

    # —— Rerank 重排服务 ——
    rerank_enabled: bool = False
    rerank_base_url: str = ""
    rerank_api_key: str = ""
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    mmr_lambda: float = 0.7

    # —— 知识库统一入库 / 资产 / VLM / 自动化开关 ——
    kb_asset_dir: Path = BACKEND_ROOT / "data" / "kb_assets"
    kb_max_upload_bytes: int = Field(default=DEFAULT_MAX_FILE_SIZE_MB * 1024 * 1024, gt=0)
    kb_vlm_enabled: bool = False
    kb_vlm_base_url: str = ""
    kb_vlm_api_key: str = ""
    kb_vlm_model: str = ""
    kb_default_graph_enabled: bool = False
    kb_default_wiki_enabled: bool = False

    # —— Knowledge Graph (WeKnora 双后端：默认 MySQL；NEO4J_ENABLE=true 切换 Neo4j + APOC) ——
    neo4j_enable: bool = False
    neo4j_uri: str = "bolt://neo4j:7687"
    neo4j_username: str = "neo4j"
    neo4j_password: str = "password"
    graph_extraction_mode: str = "single_stage"  # single_stage (WeKnora 默认) | two_stage
    graph_extraction_unit: str = "parent_mapped"  # parent_mapped (父块抽取+子块证据回填) | child
    graph_extraction_concurrency: int = Field(default=4, ge=1, le=32)
    graph_extraction_max_tokens: int = Field(default=8192, ge=256, le=32768)
    graph_extraction_temperature: float = Field(default=0.3, ge=0.0, le=2.0)
    # 图谱抽取独立模型配置（留空自动回退到 deepseek_*）；支持多账号 base_url + api_key 列表
    graph_extraction_base_url: str = ""
    graph_extraction_api_key: str = ""
    graph_extraction_model: str = ""
    graph_extraction_user_agent: str = ""
    graph_extraction_extra_body: dict[str, Any] = {}
    graph_extraction_endpoints: list[dict[str, Any]] = []
    graph_extraction_timeout_sec: float = Field(default=60.0, gt=0, le=600)
    graph_extraction_max_retries: int = Field(default=1, ge=0, le=5)
    graph_extraction_cooldown_sec: float = Field(default=20.0, ge=0, le=300)
    graph_query_entity_llm_enabled: bool = True

    # —— Auto-Wiki 独立模型与并发配置（留空自动回退到 deepseek_*）——
    wiki_base_url: str = ""
    wiki_api_key: str = ""
    wiki_model: str = ""
    wiki_user_agent: str = ""
    wiki_max_tokens: int = Field(default=4000, ge=256, le=16384)
    wiki_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    wiki_extra_body: dict[str, Any] = {}
    wiki_endpoints: list[dict[str, Any]] = []
    wiki_timeout_sec: float = Field(default=60.0, gt=0, le=600)
    wiki_max_retries: int = Field(default=1, ge=0, le=5)
    wiki_cooldown_sec: float = Field(default=20.0, ge=0, le=300)
    wiki_concurrency: int = Field(default=4, ge=1, le=32)
    # 领域可扩展的 Wiki 噪音词与封面样板正则（默认保持跨行业通用）
    wiki_noise_terms: list[str] = []
    wiki_boilerplate_patterns: list[str] = []

    # —— Agent & 沙箱 ——
    agent_max_steps: int = 8
    web_search_enabled: bool = False
    web_search_provider: str = "duckduckgo"
    web_search_api_key: str = ""
    web_search_allowed_domains: list[str] = []
    web_search_timeout_sec: int = 8
    web_search_max_calls_per_turn: int = 3
    sandbox_enabled: bool = False
    sandbox_docker_image: str = "python:3.11-slim"
    sandbox_timeout_sec: int = 15

    # —— 外部数据源 Connectors ——
    connector_secret_key: str = ""
    connector_local_allowed_roots: list[str] = []
    connector_max_items_per_sync: int = Field(default=200, ge=1, le=2000)
    connector_web_timeout_sec: int = Field(default=10, ge=1, le=60)
    connector_web_max_pages: int = Field(default=50, ge=1, le=500)
    connector_s3_allow_private_endpoints: bool = False
    connector_schedule_enabled: bool = True

    # —— MCP 服务与 IM 渠道（Extension-3C） ——
    mcp_enabled: bool = False
    channels_enabled: bool = False
    channel_replay_window_sec: int = Field(default=300, ge=30, le=3600)

    # —— 可观测性（OpenTelemetry）——
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = "http://localhost:4317"
    otel_service_name: str = "langchainrag-weknora"

    model_config = SettingsConfigDict(
        env_file=BACKEND_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="forbid",  # 未知键立刻报错，而不是被静默忽略
    )

    @field_validator("upload_path", "kb_asset_dir")
    @classmethod
    def resolve_upload_path(cls, value: Path) -> Path:
        """把相对路径锚定到 BACKEND_ROOT，绝对路径原样保留。"""
        return value if value.is_absolute() else (BACKEND_ROOT / value).resolve()

    @model_validator(mode="after")
    def sync_upload_limits(self) -> "Settings":
        """对齐 WeKnora 单一事实源：优先 MAX_FILE_SIZE_MB，其次显式字节/旧别名，统一同步各字段。"""
        fields_set = self.model_fields_set
        if "max_file_size_mb" in fields_set and self.max_file_size_mb is not None:
            resolved_mb = self.max_file_size_mb
            self.max_upload_size = resolved_mb
            if "kb_max_upload_bytes" not in fields_set:
                self.kb_max_upload_bytes = resolved_mb * 1024 * 1024
        elif "kb_max_upload_bytes" in fields_set:
            resolved_mb = max(1, (self.kb_max_upload_bytes + 1024 * 1024 - 1) // (1024 * 1024))
            self.max_file_size_mb = resolved_mb
            if "max_upload_size" not in fields_set:
                self.max_upload_size = resolved_mb
        else:
            resolved_mb = self.max_upload_size
            self.max_file_size_mb = resolved_mb
            self.kb_max_upload_bytes = resolved_mb * 1024 * 1024
        return self


@lru_cache
def get_settings() -> Settings:
    """进程内缓存 Settings 单例（lru_cache），避免每次读取都重新解析 .env。"""
    # 必填字段由 BaseSettings 从 backend/.env 或环境变量填充。
    return Settings()  # pyright: ignore[reportCallIssue]
