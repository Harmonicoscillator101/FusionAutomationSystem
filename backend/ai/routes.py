"""HTTP endpoints for the real system management Agent."""

from __future__ import annotations

import logging
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError

from .. import demo, digital_twin
from .audit import audit_log
from .config import (
    AIConfigError, PUBLIC_DEMO_MESSAGE, activate_runtime_connection, clear_runtime_connection, get_config,
    prepare_runtime_connection, public_demo_enabled, set_runtime_mode,
)
from .orchestrator import AnalysisBusy, is_busy, run_analysis
from .providers import ProviderError, verify_connection
from .schemas import AnalyzeRequest, ConnectionRequest, ModeRequest, TakeoverRequest


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/ai", tags=["ai"])
connection_lock = Lock()
CONNECTION_ERRORS = {
    "auth": "密钥无效，或账户没有所选模型的调用权限。",
    "rate_limit": "服务商限制了请求频率或额度。请检查账户余额和限额。",
    "bad_request": "服务商拒绝了所选模型的请求。请检查模型 ID。",
    "timeout": "连接模型超时，请稍后重试。",
}


def connection_origin(request: Request) -> None:
    require_live_ai()
    if request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise HTTPException(403, "请在本机配置模型。")
    if request.headers.get("origin") != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "请从当前 FAS 页面提交模型设置。")


async def read_connection(request: Request, _: None = Depends(connection_origin)) -> ConnectionRequest:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(415, "请提交 JSON 格式的模型设置。")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 8192:
            raise HTTPException(413, "模型设置过长。")
    try:
        return ConnectionRequest.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "请选择服务商，检查模型 ID 和密钥长度。") from None


def check_mode_available() -> None:
    if is_busy():
        raise HTTPException(409, "Agent 分析进行中，请等待当前分析结束后再切换模式。")


def require_live_ai() -> None:
    if public_demo_enabled():
        raise HTTPException(403, PUBLIC_DEMO_MESSAGE)


@router.get("/status")
def read_status(include_connection: bool = False):
    config = get_config()
    with digital_twin.state_lock:
        session = demo.run
        active = bool(session and session.active)
        takeover = bool(session and session.active and session.ai_takeover)
        active_run_id = session.id if active and session else None
        auto_managed = bool(
            active and session and session.scenario == "auto_tearing_mode" and session.ai_auto_defer
        )
    status = {
        **config.safe_summary(),
        "takeover": takeover,
        "active_run_id": active_run_id,
        "auto_managed": auto_managed,
        "busy": is_busy(),
        "last_run": audit_log.last(),
    }
    if include_connection:
        status.update(key_available=bool(config.api_key), session_key=config.session_key)
    if config.public_demo:
        status["public_demo"] = True
    return status


@router.post("/analyze")
def analyze(request: AnalyzeRequest | None = None):
    settings = request or AnalyzeRequest()
    with digital_twin.state_lock:
        session = demo.run
        review_run_id = session.id if session and session.active and session.scenario == "device_monitoring" else None
    if review_run_id and settings.apply:
        return demo.request_review_analysis(settings.run_id or review_run_id, settings.device_id or demo.FAULT_DEVICE)
    try:
        return run_analysis(
            target_device_id=settings.device_id,
            run_id=settings.run_id,
            apply=settings.apply,
            trigger="manual",
        )
    except AnalysisBusy as error:
        raise HTTPException(409, str(error)) from error
    except HTTPException:
        raise
    except Exception as error:  # pragma: no cover - defensive API boundary
        logger.exception("AI analysis failed")
        raise HTTPException(503, "Agent 分析暂时不可用，请稍后重试。") from error


@router.post("/mode")
def switch_mode(request: ModeRequest):
    """Switch mode or provider for the running process."""

    if request.mode == "live":
        require_live_ai()
    if not connection_lock.acquire(blocking=False):
        raise HTTPException(409, "正在验证模型连接。")
    try:
        check_mode_available()
        try:
            config = set_runtime_mode(request.mode, request.provider)
        except AIConfigError as error:
            raise HTTPException(422, str(error)) from error
    finally:
        connection_lock.release()
    if request.mode == "live" and not config.live:
        reason = config.fallback_reason or "真实模型不可用，已回退到 Mock。"
        raise HTTPException(409, reason)
    return read_status()


@router.post("/connection")
def connect_model(settings: ConnectionRequest = Depends(read_connection)):
    if not connection_lock.acquire(blocking=False):
        raise HTTPException(409, "正在验证模型连接。")
    try:
        check_mode_available()
        key = settings.api_key.get_secret_value().strip()
        if key and (not key.isascii() or any(ord(character) < 33 or ord(character) > 126 for character in key)):
            raise HTTPException(422, "API 密钥包含无效字符。")
        try:
            config = prepare_runtime_connection(settings.provider, settings.model, key)
            verify_connection(config)
        except AIConfigError as error:
            raise HTTPException(422, str(error)) from None
        except ProviderError as error:
            message = CONNECTION_ERRORS.get(error.code, f"模型连接失败。请确认模型 ID 可用。{error.message}")
            raise HTTPException(422, message) from None
        check_mode_available()
        activate_runtime_connection(config)
    finally:
        connection_lock.release()
    return read_status(include_connection=True)


@router.delete("/connection", dependencies=[Depends(connection_origin)])
def forget_connection():
    if not connection_lock.acquire(blocking=False):
        raise HTTPException(409, "正在验证模型连接。")
    try:
        check_mode_available()
        clear_runtime_connection()
    finally:
        connection_lock.release()
    return read_status(include_connection=True)


@router.get("/runs")
def list_runs(limit: int = 20):
    return {"runs": audit_log.recent(limit)}


@router.get("/runs/{audit_id}")
def read_run(audit_id: str):
    for entry in audit_log.recent(audit_log.limit):
        if entry.get("audit_id") == audit_id:
            return entry
    raise HTTPException(404, "未找到这条 Agent 分析记录。")


@router.post("/takeover")
def set_takeover(request: TakeoverRequest):
    config = get_config()
    with digital_twin.state_lock:
        session = demo.active_run(request.run_id)
        now = monotonic()
        session.ai_takeover = bool(request.active)
        if request.active:
            session.ai_auto_disabled = True
            session.ai_auto_defer = False
            message = "人工接管：系统管理 Agent 停止执行处置，仅提供分析建议。"
        else:
            session.ai_auto_disabled = False
            if config.live and config.auto_enabled and session.allows_live_decision:
                session.ai_auto_fallback = None
                session.ai_auto_defer = True
                session.ai_auto_deadline = now + max(
                    config.timeout_seconds + config.auto_interval_seconds + 10.0,
                    config.auto_interval_seconds * 4,
                )
            else:
                session.ai_auto_defer = False
            message = "解除人工接管：系统管理 Agent 恢复分析与自动演示管理。"
        frame = None
        if demo.FAULT_DEVICE in digital_twin.DEVICES:
            device = digital_twin.device_metadata(demo.FAULT_DEVICE)
            frame = digital_twin.telemetry_device(
                device, digital_twin.current_state(device), now, digital_twin.utc_timestamp(),
            )
        incident = session.tearing_mode
        session.log(now, "系统", message, frame, incident if session.active else None)
        if session.active:
            demo.frame_at(session, now, observe_mock=False)
        return {"run_id": session.id, "takeover": session.ai_takeover, "message": message}
