import unittest
from typing import cast

from langchain_openai import ChatOpenAI

from backend.app.config import Settings
from backend.app.services.model_factory import create_model


class ModelFactoryTest(unittest.TestCase):
    @staticmethod
    def _settings(temperature: float) -> Settings:
        return Settings(
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
            deepseek_temperature=temperature,
        )

    def test_temperature_comes_from_settings(self) -> None:
        model = cast(ChatOpenAI, create_model(settings=self._settings(0.3)))
        self.assertEqual(model.temperature, 0.3)

    def test_explicit_temperature_wins(self) -> None:
        model = cast(
            ChatOpenAI,
            create_model(temperature=0.9, settings=self._settings(0.3)),
        )
        self.assertEqual(model.temperature, 0.9)


if __name__ == "__main__":
    unittest.main()
