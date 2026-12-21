"""Environment-backed configuration for the FAS AI plugin layer.

Secrets are read on the backend only.  The browser never receives the API
key or the raw provider response; it only sees the safe status summary.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Mapping


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"
Mode = Literal["mock", "live"]
# The current live integration is DeepSeek (the model behind this Agent).  The
# provider layer is an interface so another vendor can be added later without
# changing the orchestrator, tools or policy code.
ProviderName = Literal["deepseek"]

DEFAULT_PROVIDER: ProviderName = "deepseek"
DEFAULT_MODELS: dict[ProviderName, str] = {
    "deepseek": "deepseek-flash",
}
DEFAULT_BASE_URLS: dict[ProviderName, str] = {
    "deepseek": "https://api.deepseek.com",
}

# Runtime override selected from the web UI.  It is deliberately in-memory:
# a restart falls back to the .env / OS environment configuration.
_runtime_mode: Mode | None = None


class AIConfigError(ValueError):
    """Raised when an explicit AI setting has an invalid value."""


@dataclass(frozen=True)
class AIConfig:
    requested_mode: Mode = "mock"
    mode: Mode = "mock"
    provider: ProviderName = DEFAULT_PROVIDER
    model: str = DEFAULT_MODELS[DEFAULT_PROVIDER]
    api_key: str = ""
    base_url: str = DEFAULT_BASE_URLS[DEFAULT_PROVIDER]
    timeout_seconds: float = 20.0
    max_output_tokens: int = 1200
    min_confidence: float = 0.60
    max_tool_rounds: int = 3
    max_retries: int = 1
    auto_enabled: bool = True
    auto_interval_seconds: float = 2.0
    policy_guard: bool = True
    fallback_reason: str | None = None
    env_file: str | None = None

    @property
    def configured(self) -> bool:
        """True when live mode has everything the provider needs."""

        return self.requested_mode == "live" and self.mode == "live" and bool(self.api_key) and bool(self.model)

    @property
    def live(self) -> bool:
        return self.mode == "live"

    @property
    def fallback(self) -> bool:
        """True when live mode was requested but the effective mode is mock."""

        return self.requested_mode == "live" and self.mode != "live"

    def safe_summary(self) -> dict:
        """Status shape that is safe to return to the browser."""

        return {
            "requested_mode": self.requested_mode,
            "mode": self.mode,
            "provider": self.provider,
            "model": self.model,
            "configured": self.configured,
            "live": self.live,
            "fallback": self.fallback,
            "reason": self.fallback_reason,
            "auto_enabled": self.auto_enabled,
            "auto_interval_seconds": self.auto_interval_seconds,
            "min_confidence": self.min_confidence,
            "max_retries": self.max_retries,
            "policy_guard": self.policy_guard,
        }

    def fallback_config(self, reason: str) -> "AIConfig":
        """Return a mock configuration that records why live mode was disabled."""

        return replace(
            self,
            mode="mock",
            fallback_reason=reason,
        )


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def read_dotenv(path: Path) -> dict[str, str]:
    """Read the small subset of ``.env`` syntax used by this project.

    The parser deliberately avoids variable expansion and arbitrary shell
    syntax.  Real environment variables always win over the file.
    """

    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def _dotenv_path(environ: Mapping[str, str]) -> tuple[Path | None, str | None]:
    configured = environ.get("FAS_AI_ENV_FILE")
    if configured is not None:
        if not configured.strip():
            return None, None
        path = Path(configured).expanduser()
    else:
        path = DEFAULT_ENV_FILE
    return path, str(path) if path.is_file() else None


def _resolved_env(env: Mapping[str, str] | None = None) -> tuple[dict[str, str], str | None]:
    source = dict(os.environ)
    if env:
        source.update(env)
    dotenv_path, used_file = _dotenv_path(source)
    values = dict(source)
    if dotenv_path is not None:
        for key, value in read_dotenv(dotenv_path).items():
            values.setdefault(key, value)
    return values, used_file


def _parse_bool(values: Mapping[str, str], name: str, default: bool) -> bool:
    raw = values.get(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise AIConfigError(f"{name} 必须是 true 或 false")


def _parse_float(values: Mapping[str, str], name: str, default: float, low: float, high: float) -> float:
    raw = values.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = float(raw.strip())
    except ValueError as error:
        raise AIConfigError(f"{name} 必须是数字") from error
    if not low <= parsed <= high:
        raise AIConfigError(f"{name} 必须在 {low:g} 到 {high:g} 之间")
    return parsed


def _parse_int(values: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = values.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
    except ValueError as error:
        raise AIConfigError(f"{name} 必须是整数") from error
    if not low <= parsed <= high:
        raise AIConfigError(f"{name} 必须在 {low} 到 {high} 之间")
    return parsed


def load_config(env: Mapping[str, str] | None = None) -> AIConfig:
    """Load configuration; invalid explicit values raise :class:`AIConfigError`.

    A live request without an API key is not an exception: it degrades to mock
    and records ``fallback_reason`` so the UI can show the safe fallback.
    """

    values, env_file = _resolved_env(env)
    raw_mode = (values.get("FAS_AI_MODE") or "mock").strip().lower()
    if raw_mode not in {"mock", "live"}:
        raise AIConfigError("FAS_AI_MODE 必须是 mock 或 live")
    requested_mode: Mode = raw_mode  # type: ignore[assignment]

    raw_provider = (values.get("FAS_AI_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    if raw_provider != "deepseek":
        raise AIConfigError("当前仅支持 FAS_AI_PROVIDER=deepseek")
    provider: ProviderName = raw_provider  # type: ignore[assignment]

    model = (values.get("FAS_AI_MODEL") or DEFAULT_MODELS[provider]).strip()
    base_url = (values.get("FAS_AI_BASE_URL") or DEFAULT_BASE_URLS[provider]).strip().rstrip("/")
    api_key = (values.get("FAS_AI_API_KEY") or "").strip()
    if not api_key:
        # Convenience for local shells that already export provider keys.  The
        # documented FAS_AI_API_KEY always takes precedence.
        api_key = (values.get(f"{provider.upper()}_API_KEY") or "").strip()

    config = AIConfig(
        requested_mode=requested_mode,
        mode=requested_mode,
        provider=provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
        timeout_seconds=_parse_float(values, "FAS_AI_TIMEOUT_SECONDS", 20.0, 1.0, 120.0),
        max_output_tokens=_parse_int(values, "FAS_AI_MAX_OUTPUT_TOKENS", 1200, 128, 8192),
        min_confidence=_parse_float(values, "FAS_AI_MIN_CONFIDENCE", 0.60, 0.0, 1.0),
        max_tool_rounds=_parse_int(values, "FAS_AI_MAX_TOOL_ROUNDS", 3, 0, 8),
        max_retries=_parse_int(values, "FAS_AI_RETRIES", 1, 0, 3),
        auto_enabled=_parse_bool(values, "FAS_AI_AUTO", True),
        auto_interval_seconds=_parse_float(values, "FAS_AI_AUTO_INTERVAL_SECONDS", 2.0, 0.5, 60.0),
        policy_guard=_parse_bool(values, "FAS_AI_POLICY_GUARD", True),
        env_file=env_file,
    )

    if requested_mode == "live" and not api_key:
        return config.fallback_config("缺少 FAS_AI_API_KEY，已使用 Mock 确定性回退")
    if requested_mode == "live" and not model:
        return config.fallback_config("缺少 FAS_AI_MODEL，已使用 Mock 确定性回退")
    return config


def get_config(env: Mapping[str, str] | None = None) -> AIConfig:
    """Return a usable configuration; never raise to the request path."""

    try:
        config = load_config(env)
    except AIConfigError as error:
        try:
            values, _ = _resolved_env(env)
            requested = "live" if (values.get("FAS_AI_MODE") or "").strip().lower() == "live" else "mock"
        except Exception:  # pragma: no cover - defensive
            requested = "mock"
        fallback = AIConfig(requested_mode=requested, mode=requested)
        config = fallback.fallback_config(str(error))
    return _apply_runtime_override(config)


def _apply_runtime_override(config: AIConfig) -> AIConfig:
    override = _runtime_mode
    if override is None:
        return config
    if override == "mock":
        return replace(config, requested_mode="mock", mode="mock", fallback_reason=None)
    if config.api_key and config.model:
        return replace(config, requested_mode="live", mode="live", fallback_reason=None)
    return replace(
        config,
        requested_mode="live",
        mode="mock",
        fallback_reason="缺少 FAS_AI_API_KEY，已使用 Mock 确定性回退",
    )


def set_runtime_mode(mode: str) -> AIConfig:
    """Switch Mock/live for this process without editing ``.env``."""

    global _runtime_mode
    normalized = (mode or "").strip().lower()
    if normalized not in {"mock", "live"}:
        raise AIConfigError("FAS_AI_MODE 必须是 mock 或 live")
    _runtime_mode = normalized  # type: ignore[assignment]
    return get_config()


def reset_runtime_mode() -> None:
    """Drop any in-process override; used by tests and local resets."""

    global _runtime_mode
    _runtime_mode = None


def runtime_mode() -> Mode | None:
    return _runtime_mode
