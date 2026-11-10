"""应用配置：通过 pydantic-settings 从 backend/.env 与环境变量加载。

设计要点：
- extra="forbid"：.env 里出现拼写错误或未知键会立刻报错，而不是被静默忽略。
- 必填字段（deepseek_api_key / database_url / jwt_secret_key）无默认值，
  强制调用方显式提供，避免「忘了配却跑起来」。
"""

from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 后端包根目录（backend/），upload_path 等相对路径以此为基准解析。
BACKEND_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    app_name: str = "政务RAG系统"
    debug: bool = False  # 生产默认关闭；本地开发在 .env 里显式 DEBUG=true
    api_prefix: str = "/api"

    # DeepSeek 大模型
    deepseek_api_key: str
    deepseek_base_url: str = "http://47.238.252.61:8317/v1"
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_temperature: float = 0.7
    database_url: str

    # —— 数据库连接池（阶段 2）——
    db_pool_size: int = 10  # 连接池常驻连接数
    db_max_overflow: int = 20  # 峰值可额外扩容的连接数
    db_pool_timeout: int = 30  # 取连接超时（秒）

    # 上传
    upload_path: Path = BACKEND_ROOT / "data" / "upload"
    max_upload_size: int = 20  # 单位：MB

    # —— Embedding（OpenAI 兼容端点；DeepSeek 不提供 embeddings，需单独接）——
    embedding_base_url: str = ""  # 留空 = 未启用向量化；填兼容 /embeddings 的端点
    embedding_api_key: str = ""  # 向量化必须填，否则 index 会明确报错
    embedding_model: str = "BAAI/bge-m3"  # 默认 bge-m3（1024 维）
    embedding_dim: int = 1024  # 必须与 embedding_model 实际输出维度一致，建 collection 用

    # —— Milvus ——
    milvus_uri: str = "./milvus.db"  # Lite；Docker standalone 改 http://localhost:19530
    milvus_collection: str = "policy_chunks"
    milvus_batch_size: int = 100  # 单次 insert 条数

    # —— Celery 任务队列 ——
    # broker 用 Redis db 0（存待办消息），result backend 用 db 1（存任务结果），互不干扰。
    celery_broker_url: str = (
        "redis://:123456@localhost:6379/0"  # broker：投递队列（:123456 是本机 Redis 密码）
    )
    celery_result_backend: str = (
        "redis://:123456@localhost:6379/1"  # 结果后端（观测用，可不看结果）
    )

    # 服务监听（生产默认只监听本机、关闭热重载）
    host: str = "127.0.0.1"
    port: int = 8000
    reload: bool = False
    log_level: str = "INFO"

    # —— 安全（阶段 1）——
    jwt_secret_key: str  # 必填：JWT 签名密钥，生产从 KMS/密钥平台注入
    jwt_algorithm: str = "HS256"  # 签名算法
    jwt_expire_minutes: int = 30  # 过期时间（分钟）
    cors_origins: list[str] = []  # CORS 白名单，.env 里写 JSON 数组

    # —— 检索链路（父子块混合检索，docs/11）——
    parent_chunk_size: int = 1200  # 父块上限（字符）：上下文粒度
    parent_chunk_overlap: int = 0  # 父块不重叠：父块要拼接进同一上下文，重叠=重复内容
    child_chunk_size: int = 250  # 子块上限（字符）：召回粒度，短文本向量更聚焦
    child_chunk_overlap: int = 50  # 子块尾部重叠：召回边界容错
    retrieval_recall_k: int = 20  # 每路各自召回条数（融合前）；融合后取 top_k
    retrieval_rrf_k: int = 60  # RRF 常数 k：越大对排名靠后项越宽容
    retrieval_budget_chars: int = 4000  # 上下文预算（字符）：父块合并的总闸门

    model_config = SettingsConfigDict(
        env_file=BACKEND_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="forbid",  # 未知键立刻报错，而不是被静默忽略
    )

    @field_validator("upload_path")
    @classmethod
    def resolve_upload_path(cls, value: Path) -> Path:
        """把相对路径锚定到 BACKEND_ROOT，绝对路径原样保留。"""
        return value if value.is_absolute() else (BACKEND_ROOT / value).resolve()


@lru_cache
def get_settings() -> Settings:
    """进程内缓存 Settings 单例（lru_cache），避免每次读取都重新解析 .env。"""
    # 必填字段由 BaseSettings 从 backend/.env 或环境变量填充。
    return Settings()  # pyright: ignore[reportCallIssue]
