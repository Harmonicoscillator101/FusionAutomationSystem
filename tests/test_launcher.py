"""Checks for the standalone (DSH-independent) launcher scripts."""

from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class StandaloneLauncherTest(unittest.TestCase):
    def test_launcher_files_exist(self) -> None:
        for relative in (
            "scripts/start-fas.ps1",
            "scripts/start-fas.bat",
            "scripts/start-fas.sh",
            ".env.example",
        ):
            path = ROOT / relative
            self.assertTrue(path.is_file(), relative)
            self.assertGreater(path.stat().st_size, 40, relative)

    def test_powershell_launcher_bootstraps_and_starts_uvicorn(self) -> None:
        content = (ROOT / "scripts" / "start-fas.ps1").read_text(encoding="utf-8-sig")
        for text in (
            "requirements.txt", ".venv", "Copy-Item", ".env.example",
            "FAS_AI_API_KEY", "uvicorn", "backend.main:app",
            "127.0.0.1", "param(", "$Mode", "$Port", "$NoBrowser", "PSScriptRoot",
            "/api/ai/status", "端口",
        ):
            self.assertIn(text, content)

    def test_batch_entry_point_wraps_powershell_script(self) -> None:
        content = (ROOT / "scripts" / "start-fas.bat").read_text(encoding="utf-8")
        self.assertIn("start-fas.ps1", content)
        self.assertIn("-ExecutionPolicy Bypass", content)
        self.assertIn("pause", content)

    def test_shell_entry_point_targets_project_root(self) -> None:
        content = (ROOT / "scripts" / "start-fas.sh").read_text(encoding="utf-8")
        for text in (".venv/bin/python", "requirements.txt", ".env.example", "uvicorn", "backend.main:app"):
            self.assertIn(text, content)


if __name__ == "__main__":
    unittest.main()
