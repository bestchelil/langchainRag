"""配置加载的单元测试：不读取真实 .env，也不需要真实密钥。

运行：python -m unittest discover -s tests -t . -v
"""

import unittest
from pathlib import Path

from pydantic import ValidationError

from backend.app.config import BACKEND_ROOT, Settings


# 单元测试，用于验证 Settings 配置类中字段的默认值是否正确
class SettingTest(unittest.TestCase):
    def test_required_fields(self) -> None:
        settings = Settings(
            _env_file=None,  # 隔离真实 backend/.env：本用例只测字段默认值
            deepseek_api_key="test-key",
            database_url="mysql+pymysql://user:pass@127.0.0.1:3306/db",
            jwt_secret_key="test-secret",
        )
        self.assertEqual(settings.deepseek_temperature, 0.7)
        self.assertEqual(settings.max_upload_size, 20)

    # 测试上传路径是否以 BACKEND_ROOT 为根
    def test_relative_upload_path_is_anchored_at_backend_root(self) -> None:
        settings = Settings(
            _env_file=None,
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
            upload_path=Path("data/upload"),
        )
        self.assertTrue(settings.upload_path.is_absolute())
        self.assertEqual(settings.upload_path, (BACKEND_ROOT / "data" / "upload").resolve())

    # 测试绝对路径是否保留
    def test_absolute_upload_path_is_kept(self) -> None:
        absolute = Path.cwd() / "somewhere"
        settings = Settings(
            _env_file=None,
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
            upload_path=absolute,
        )
        self.assertEqual(settings.upload_path, absolute)

    # 测试未知字段是否被拒绝
    def test_unknown_env_key_is_rejected(self) -> None:
        # extra="forbid" 让 .env 里的拼写错误立刻报错，而不是被静默忽略。
        with self.assertRaises(ValidationError):
            Settings.model_validate(
                {
                    "deepseek_api_key": "test-key",
                    "database_url": "sqlite://",
                    "jwt_secret_key": "test-secret",
                    "deepseek_temprature": 0.5,  # 故意拼错
                }
            )


if __name__ == "__main__":
    unittest.main()
