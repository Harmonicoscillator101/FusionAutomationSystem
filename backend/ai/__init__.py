"""Real DeepSeek Agent integration for the Fusion Automation System.

The package keeps model access behind one provider interface so that the
Coordinator, tools, policy checks and audit trail stay independent of the
transport.  ``FAS_AI_MODE=mock`` keeps the deterministic demonstration
available without any credentials; ``FAS_AI_MODE=live`` calls DeepSeek
through :mod:`backend.ai.providers`.
"""

from .config import AIConfig, AIConfigError, get_config, load_config

__all__ = ["AIConfig", "AIConfigError", "get_config", "load_config"]
