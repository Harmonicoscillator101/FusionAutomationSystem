"""HTTP endpoints for the real system management Agent."""

from __future__ import annotations

import logging
from time import monotonic

from fastapi import APIRouter, HTTPException

from .. import demo, digital_twin
from .audit import audit_log
from .config import AIConfigError, get_config, reset_runtime_mode, set_runtime_mode
from .orchestrator import AnalysisBusy, is_busy, run_analysis
from .schemas import AnalyzeRequest, ModeRequest, TakeoverRequest


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/ai", tags=["ai"])


@router.get("/status")
def read_status():
    config = get_config()
    with digital_twin.state_lock:
        session = demo.run
        active = bool(session and session.active)
        takeover = bool(session and session.active and session.ai_takeover)
        active_run_id = session.id if active and session else None
        auto_managed = bool(
            active and session and session.scenario == "auto_tearing_mode" and session.ai_auto_defer
        )
    return {
        **config.safe_summary(),
        "takeover": takeover,
        "active_run_id": active_run_id,
        "auto_managed": auto_managed,
        "busy": is_busy(),
        "last_run": audit_log.last(),
    }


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
    """Switch Mock / real DeepSeek for the running process.

    ``.env`` remains the default on restart.  If live mode cannot be armed
    (for example because no API key is configured), the switch is rolled back
    to Mock and the browser receives the safe reason.
    """

    if is_busy():
        raise HTTPException(409, "Agent 分析进行中，请等待当前分析结束后再切换模式。")
    try:
        config = set_runtime_mode(request.mode)
    except AIConfigError as error:
        raise HTTPException(422, str(error)) from error
    if request.mode == "live" and not config.live:
        reason = config.fallback_reason or "真实模型不可用，已回退到 Mock。"
        # Do not leave the process stuck in a requested-live fallback state;
        # the user can retry after fixing the backend configuration.
        reset_runtime_mode()
        raise HTTPException(409, reason)
    return read_status()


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
