"""Append-only audit trail for real Agent decisions.

The browser can read recent entries, but the API key and raw provider request
are never written here.  Entries are kept in memory and appended as JSONL so a
restart does not lose the last decisions.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Lock

from .config import PROJECT_ROOT
from .schemas import AgentRunResult


DEFAULT_AUDIT_FILE = PROJECT_ROOT / ".fas-ai-audit.jsonl"
MAX_ENTRIES = 100


class AuditLog:
    def __init__(self, path: Path | None = None, limit: int = MAX_ENTRIES):
        self.path = path or Path(os.environ.get("FAS_AI_AUDIT_FILE", str(DEFAULT_AUDIT_FILE)))
        self.limit = limit
        self._entries: list[dict] = []
        self._lock = Lock()
        self._loaded = False

    def reset(self, path: Path | None = None) -> None:
        """Reset in-memory state; used by tests and by the local demo reset."""

        with self._lock:
            self.path = path or Path(os.environ.get("FAS_AI_AUDIT_FILE", str(DEFAULT_AUDIT_FILE)))
            self._entries = []
            self._loaded = False

    def _load_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except (FileNotFoundError, OSError):
            return
        for line in lines[-self.limit:]:
            try:
                entry = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(entry, dict):
                self._entries.append(entry)
        self._entries = self._entries[-self.limit:]

    def append(self, result: AgentRunResult) -> None:
        entry = result.model_dump(mode="json")
        with self._lock:
            self._load_locked()
            self._entries.append(entry)
            self._entries = self._entries[-self.limit:]
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                # An unwritable audit file must not break the safety path.
                pass

    def recent(self, limit: int = 20) -> list[dict]:
        limit = max(1, min(int(limit), self.limit))
        with self._lock:
            self._load_locked()
            return list(reversed(self._entries[-limit:]))

    def last(self) -> dict | None:
        entries = self.recent(1)
        return entries[0] if entries else None


audit_log = AuditLog()
