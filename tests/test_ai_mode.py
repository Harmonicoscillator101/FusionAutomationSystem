"""Runtime Mock/live switch exposed to the AI Mission console."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from backend.ai import config, routes
from backend.ai.schemas import ModeRequest


class RuntimeModeSwitchTest(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_runtime_mode()

    def tearDown(self) -> None:
        config.reset_runtime_mode()

    def _env(self, **overrides: str) -> dict[str, str]:
        values = {
            "FAS_AI_ENV_FILE": "",
            "FAS_AI_MODE": "mock",
            "FAS_AI_PROVIDER": "deepseek",
            "FAS_AI_MODEL": "deepseek-flash",
            "FAS_AI_BASE_URL": "https://api.deepseek.com",
            "FAS_AI_API_KEY": "test-key",
            "DEEPSEEK_API_KEY": "",
        }
        values.update(overrides)
        return values

    def test_switch_mock_live_and_back(self) -> None:
        with patch.dict(os.environ, self._env(), clear=False):
            self.assertEqual(config.get_config().mode, "mock")

            status = routes.switch_mode(ModeRequest(mode="live"))
            self.assertEqual(status["mode"], "live")
            self.assertEqual(status["requested_mode"], "live")
            self.assertTrue(status["live"])
            self.assertFalse(status["fallback"])
            self.assertIsNone(status["reason"])
            self.assertEqual(config.runtime_mode(), "live")

            status = routes.switch_mode(ModeRequest(mode="mock"))
            self.assertEqual(status["mode"], "mock")
            self.assertEqual(status["requested_mode"], "mock")
            self.assertFalse(status["live"])
            self.assertFalse(status["fallback"])
            self.assertIsNone(status["reason"])
            self.assertEqual(config.runtime_mode(), "mock")

    def test_live_without_key_is_rejected_and_rolled_back(self) -> None:
        with patch.dict(os.environ, self._env(FAS_AI_API_KEY="", DEEPSEEK_API_KEY=""), clear=False):
            with self.assertRaises(HTTPException) as ctx:
                routes.switch_mode(ModeRequest(mode="live"))
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertIn("FAS_AI_API_KEY", str(ctx.exception.detail))
            self.assertIsNone(config.runtime_mode())
            status = routes.read_status()
            self.assertEqual(status["mode"], "mock")
            self.assertFalse(status["fallback"])

    def test_switch_is_rejected_while_analysis_is_running(self) -> None:
        with patch.dict(os.environ, self._env(), clear=False):
            with patch("backend.ai.routes.is_busy", return_value=True):
                with self.assertRaises(HTTPException) as ctx:
                    routes.switch_mode(ModeRequest(mode="live"))
                self.assertEqual(ctx.exception.status_code, 409)
                self.assertIn("分析进行中", str(ctx.exception.detail))
            self.assertIsNone(config.runtime_mode())

    def test_switch_to_openai_uses_openai_settings_and_preserves_deepseek(self) -> None:
        with patch.dict(os.environ, self._env(FAS_AI_OPENAI_API_KEY="openai-test-key"), clear=True):
            status = routes.switch_mode(ModeRequest(mode="live", provider="openai"))
            self.assertEqual((status["provider"], status["model"]), ("openai", "gpt-5-mini"))
            self.assertNotIn("api_key", status)
            self.assertEqual(config.get_config().api_key, "openai-test-key")
            self.assertEqual(config.get_config().base_url, "https://api.openai.com/v1")
            status = routes.switch_mode(ModeRequest(mode="live", provider="deepseek"))
            self.assertEqual(status["provider"], "deepseek")
            self.assertEqual(config.get_config().api_key, "test-key")

    def test_missing_openai_key_keeps_current_provider(self) -> None:
        with patch.dict(os.environ, self._env(), clear=True):
            routes.switch_mode(ModeRequest(mode="live", provider="deepseek"))
            with self.assertRaises(HTTPException) as ctx:
                routes.switch_mode(ModeRequest(mode="live", provider="openai"))
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertIn("FAS_AI_OPENAI_API_KEY", ctx.exception.detail)
            self.assertEqual(routes.read_status()["provider"], "deepseek")
            self.assertTrue(routes.read_status()["live"])

    def test_default_env_mode_is_restored_after_reset(self) -> None:
        with patch.dict(os.environ, self._env(FAS_AI_MODE="live"), clear=False):
            self.assertTrue(config.get_config().live)
            routes.switch_mode(ModeRequest(mode="mock"))
            self.assertFalse(config.get_config().live)
            config.reset_runtime_mode()
            self.assertTrue(config.get_config().live)


if __name__ == "__main__":
    unittest.main()
