"""配置加载验证。

运行：uv run python -m tests.test_config
"""

from backend.app.config import get_settings


def test_settings_load() -> None:
    settings = get_settings()
    assert settings.deepseek_api_key
    assert settings.database_url.startswith("mysql+")


if __name__ == "__main__":
    test_settings_load()
    print("Settings loaded successfully.")
