"""Structured contracts shared by providers, tools, policy and API routes."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


Decision = Literal["observe", "warn", "protect"]
AgentRole = Literal["plasma", "magnet", "thermal", "electrical", "safety"]
Handoff = Literal["plasma", "magnet", "thermal", "electrical", "safety", "human"]
RunSource = Literal["model", "mock", "fallback"]
RunTrigger = Literal["manual", "auto"]
ActionName = Literal[
    "trigger_tearing_warning",
    "trigger_tearing_protection",
    "propose_protection",
    "record_agent_event",
]


def _clean_text(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip()
    return value


def _clean_text_list(value: Any) -> Any:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return value


class ToolCall(BaseModel):
    """A single tool invocation requested by the model."""

    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: Any) -> Any:
        return _clean_text(value)

    @field_validator("arguments", mode="before")
    @classmethod
    def normalize_arguments(cls, value: Any) -> Any:
        if value is None:
            return {}
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                return {"_raw": value}
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        return value if isinstance(value, dict) else {"value": value}


class ModelResponse(BaseModel):
    """Unified model response shape.

    A native tool-call turn has ``decision=None`` and a non-empty
    ``tool_calls`` list.  A final response has a decision and is validated by
    the orchestrator before the policy layer may act on it.
    """

    model_config = ConfigDict(extra="ignore")

    decision: Decision | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    event_id: str = ""
    reason: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    handoff: Handoff = "safety"
    # Optional fields used by sub-agent JSON.  The Coordinator also receives
    # them, but only ``decision/confidence/reason/handoff`` drive policy.
    role: str | None = None
    evidence: list[str] = Field(default_factory=list)
    recommendation: str = ""
    risk_id: str | None = None

    @field_validator("decision", mode="before")
    @classmethod
    def normalize_decision(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip().lower()
            return value or None
        return value

    @field_validator("confidence", mode="before")
    @classmethod
    def normalize_confidence(cls, value: Any) -> Any:
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                return value
        return value

    @field_validator("event_id", "reason", mode="before")
    @classmethod
    def normalize_text(cls, value: Any) -> Any:
        return _clean_text(value) if isinstance(value, str) else ""

    @field_validator("tool_calls", mode="before")
    @classmethod
    def normalize_tool_calls(cls, value: Any) -> Any:
        """Accept native tool calls, dicts and model-friendly tool-name strings."""

        if value is None:
            return []
        if isinstance(value, (str, dict)):
            value = [value]
        if not isinstance(value, list):
            return value
        normalized: list[Any] = []
        for item in value:
            if isinstance(item, str):
                text = item.strip()
                if not text:
                    continue
                if text.startswith("{"):
                    try:
                        parsed = json.loads(text)
                    except json.JSONDecodeError:
                        normalized.append({"name": text})
                    else:
                        normalized.append(parsed if isinstance(parsed, dict) else {"name": text})
                else:
                    normalized.append({"name": text})
                continue
            if isinstance(item, dict):
                function = item.get("function")
                if isinstance(function, dict):
                    normalized.append({
                        "id": item.get("id"),
                        "name": function.get("name"),
                        "arguments": function.get("arguments"),
                    })
                elif "name" not in item and "tool" in item:
                    normalized.append({**item, "name": item["tool"]})
                else:
                    normalized.append(item)
                continue
            normalized.append(item)
        return normalized

    @field_validator("role", mode="before")
    @classmethod
    def normalize_role(cls, value: Any) -> Any:
        return _clean_text(value) if isinstance(value, str) else None

    @field_validator("evidence", mode="before")
    @classmethod
    def normalize_evidence(cls, value: Any) -> Any:
        return _clean_text_list(value)

    @field_validator("recommendation", mode="before")
    @classmethod
    def normalize_recommendation(cls, value: Any) -> Any:
        return _clean_text(value) if isinstance(value, str) else ""

    @field_validator("handoff", mode="before")
    @classmethod
    def normalize_handoff(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower() or "safety"
        return value

    @model_validator(mode="after")
    def validate_shape(self) -> "ModelResponse":
        if self.decision is None and not self.tool_calls:
            raise ValueError("模型响应必须包含 decision 或 tool_calls")
        return self

    @property
    def is_tool_turn(self) -> bool:
        return self.decision is None and bool(self.tool_calls)


class SubAgentFinding(BaseModel):
    """Structured hand-off between one sub-agent and the Coordinator."""

    model_config = ConfigDict(extra="ignore")

    role: AgentRole
    event_id: str
    device_id: str
    severity: Decision
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)
    recommendation: str = ""

    @field_validator("role", "severity", mode="before")
    @classmethod
    def normalize_literal(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("severity", mode="before")
    @classmethod
    def normalize_severity(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip().lower()
            if value == "safe":
                return "observe"
            if value == "warning":
                return "warn"
            if value == "protection":
                return "protect"
        return value

    @field_validator("evidence", mode="before")
    @classmethod
    def normalize_evidence(cls, value: Any) -> Any:
        return _clean_text_list(value)

    @field_validator("recommendation", mode="before")
    @classmethod
    def normalize_recommendation(cls, value: Any) -> Any:
        return _clean_text(value) if isinstance(value, str) else ""

    @field_validator("confidence", mode="before")
    @classmethod
    def normalize_confidence(cls, value: Any) -> Any:
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                return value
        return value


class DeviceObservation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    device_id: str
    name: str
    type: str
    type_label: str = ""
    phase: str
    fault: bool = False
    run_id: str | None = None
    condition: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    pulse: dict[str, Any] | None = None
    tearing_signal: float | None = None
    risks: list[dict[str, Any]] = Field(default_factory=list)
    risk_summary: dict[str, Any] = Field(default_factory=dict)


class IncidentObservation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    event_id: str
    device_id: str
    severity: Decision
    source: str = "agent"
    warning_until_seconds: float | None = None


class Observation(BaseModel):
    decision_mode: Literal["mock", "live"] | None = None
    """One system snapshot shared by every agent in the same analysis cycle."""

    model_config = ConfigDict(extra="ignore")

    event_id: str
    run_id: str | None = None
    active: bool = False
    scenario: str | None = None
    sampled_at: str
    elapsed_seconds: float | None = None
    target_device_id: str
    devices: list[DeviceObservation] = Field(default_factory=list)
    grid: dict[str, Any] = Field(default_factory=dict)
    incident: IncidentObservation | None = None
    mock_tearing_signal: float | None = None
    mock_threshold_since_seconds: float | None = None
    protection_used: bool = False
    takeover: bool = False
    allowed_actions: list[str] = Field(default_factory=list)


class PolicyResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    allowed: bool = False
    action: str = "none"
    status: Literal["applied", "skipped", "denied", "proposed"] = "skipped"
    message: str = ""
    event_id: str = ""
    device_id: str | None = None
    severity: Decision | None = None
    incident: dict[str, Any] | None = None


class ToolCallRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    ok: bool = True
    proposed: bool = False
    summary: str = ""


class AgentRunResult(BaseModel):
    """Public result of one Coordinator + sub-agent analysis cycle."""

    model_config = ConfigDict(extra="ignore")

    event_id: str
    audit_id: str
    run_id: str | None = None
    trigger: RunTrigger = "manual"
    started_at: str
    finished_at: str
    elapsed_ms: int = 0
    mode: str = "mock"
    requested_mode: str = "mock"
    provider: str = "deepseek"
    model: str = "deepseek-flash"
    source: RunSource = "mock"
    fallback: bool = False
    fallback_reason: str | None = None
    target_device_id: str = "tokamak-01"
    risk_id: str | None = None
    decision: Decision = "observe"
    confidence: float = 0.0
    reason: str = ""
    handoff: Handoff = "safety"
    findings: list[SubAgentFinding] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    policy: PolicyResult = Field(default_factory=PolicyResult)
    takeover: bool = False


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str | None = None
    device_id: str | None = None
    apply: bool = True


class TakeoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    active: bool = True


class ModeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["mock", "live"]
    provider: Literal["deepseek", "openai"] | None = None


class ConnectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["deepseek", "openai"]
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$")
    api_key: SecretStr = Field(default=SecretStr(""), max_length=2048)
