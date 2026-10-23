"""Embedding 工厂：按配置初始化 OpenAI 兼容协议的 embedding 模型。

DeepSeek 不提供 /embeddings，向量化需单独接一个 OpenAI 兼容端点
（SiliconFlow BAAI/bge-m3、智谱 embedding-3、阿里 text-embedding-v3 等）。
"""

from langchain_openai import OpenAIEmbeddings
from pydantic import SecretStr

from backend.app.config import Settings, get_settings


def create_embedding(settings: Settings | None = None) -> OpenAIEmbeddings:
    """按配置创建 embedding 客户端；未配置时明确报错。"""
    settings = settings or get_settings()
    if not settings.embedding_base_url or not settings.embedding_api_key:
        raise ValueError(
            "未配置 embedding：请在 backend/.env 设置 EMBEDDING_BASE_URL 与 EMBEDDING_API_KEY"
        )
    return OpenAIEmbeddings(
        model=settings.embedding_model,
        api_key=SecretStr(settings.embedding_api_key),
        base_url=settings.embedding_base_url,
        # 非 OpenAI 模型 tiktoken 不认识，关闭上下文长度校验，避免误报
        check_embedding_ctx_length=False,
    )
