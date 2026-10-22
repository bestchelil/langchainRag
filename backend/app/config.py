from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    app_name: str = "政务RAG系统"
    debug: bool = True
    api_prefix: str = "/api"

    deepseek_api_key: str
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_temperature: float = 0.7
    database_url: str

    upload_path: Path = BACKEND_ROOT / "data" / "upload"
    max_upload_size: int = 20

    model_config = SettingsConfigDict(
        env_file=BACKEND_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="forbid",  # 未知键立刻报错，而不是被静默忽略
    )

    @field_validator("upload_path")
    @classmethod
    def resolve_upload_path(cls, value: Path) -> Path:
        return value if value.is_absolute() else (BACKEND_ROOT / value).resolve()


# 加一个缓存
@lru_cache
def get_settings() -> Settings:
    # Required settings are populated by BaseSettings from backend/.env at runtime.
    return Settings()  # pyright: ignore[reportCallIssue]
