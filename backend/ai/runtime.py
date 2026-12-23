"""Background supervisor that lets the real Agent manage the automatic demo.

The deterministic Mock thresholds remain the default.  Only when ``FAS_AI_MODE``
is effectively live, ``FAS_AI_AUTO`` is enabled and an automatic scenario is
running does this supervisor take over the warning/protection decisions.  It
keeps the sampling loop responsive by running the multi-agent analysis in a
worker thread and never holds the digital-twin lock while calling the model.
"""

from __future__ import annotations

import json
from time import monotonic

from .. import demo, digital_twin
from .config import get_config
from .orchestrator import AnalysisBusy, run_analysis
from .providers import build_provider, ProviderError


_last_auto_at = 0.0
_last_run_id: str | None = None
_last_error: str | None = None


def reset_supervisor() -> None:
    global _last_auto_at, _last_run_id, _last_error
    _last_auto_at = 0.0
    _last_run_id = None
    _last_error = None


def _lease(config, now: float) -> float:
    return now + max(
        config.timeout_seconds + config.auto_interval_seconds + 10.0,
        config.auto_interval_seconds * 4,
    )


def rule_review_reason(review, grid):
    evidence = review["evidence"]
    signal = evidence.get("signal")
    if signal:
        reason = f"{signal['label']}信号为 {signal['value']:g}。"
        if evidence["local_protection"]:
            reason += " 本地规则已执行保护，建议保持暂停并复查工况。"
        else:
            reason += " 建议观察后续变化，必要时由操作员批准暂停。"
    elif review["kind"] == "demand":
        reason = f"城市需求由 {evidence['previous_mw']:g} MW 变为 {evidence['demand_mw']:g} MW。"
    else:
        reason = "已检查这台装置的风险、运行阶段和净出力。"
    return (f"{reason} 评估时库存补供 {grid['storage_discharge_mw']:.3f} MW，"
            f"补供后缺口 {grid['shortfall_mw']:.3f} MW。")


def log_review(session, review, reason, source):
    now = demo.monotonic()
    frame = None
    if review["device_id"] in digital_twin.DEVICES:
        device = digital_twin.device_metadata(review["device_id"])
        state = digital_twin.current_state(device)
        if demo.operations.device_context(state) == review["context"]:
            frame = digital_twin.telemetry_device(device, state, now, digital_twin.utc_timestamp())
    session.log(now, "系统管理 Agent", reason, frame, operation={
        "event_id": review["event_id"], "source": source, "stage": "analysis",
        **({"provider": review["model_provider"], "model": review["model_name"]} if source == "model" else {}),
    })


def prepare_reviews(config):
    with digital_twin.state_lock:
        session = demo.run
        if not session or not session.active or session.scenario != "device_monitoring":
            return
        grid = demo.operation_grid(session.latest)
        for review in session.reviews.values():
            if review["status"] == "analyzing":
                reason = rule_review_reason(review, grid)
                fallback = config.requested_mode == "live" and not config.live
                review.update(status="pending", source="fallback" if fallback else "mock", reason=reason,
                              fallback_reason=config.fallback_reason if fallback else None, analysis_grid=grid,
                              model_status="queued" if config.live else None)
                log_review(session, review, reason, review["source"])
            elif not config.live and review.get("model_status") in {"queued", "running"}:
                review["model_status"] = "cancelled"


def analyze_review(config):
    prepare_reviews(config)
    if not config.live:
        return
    with digital_twin.state_lock:
        session = demo.run
        if not session or not session.active or session.scenario != "device_monitoring":
            return
        review = next((
            item for item in session.reviews.values()
            if item["status"] == "pending" and item.get("model_status") == "queued"
            and not (
                item["evidence"].get("local_protection")
                and item["event_id"] in session.pulse_events.values()
            )
        ), None)
        if review is None:
            return
        review["model_status"] = "running"
        review["model_provider"] = config.provider
        review["model_name"] = config.model
        event_id = review["event_id"]
        payload = {**review, "current_grid": demo.operation_grid(session.latest)}

    response = None
    fallback_reason = None
    try:
        response = build_provider(config).respond(
            system=(
                "你是聚变数字孪生的运行 Agent。根据输入的异常信号、阈值、脉冲时间及最新供电信息，"
                "提出供人工审批的一个方案。返回 JSON，包含 event_id（与输入一致）、"
                "decision（observe/warn/protect）、confidence、reason（中文，引用证据与影响）及"
                "recommendation（输入 options 中的 id，排除 reject）。避免编造未提供的数值。"
            ),
            input=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            tools=[],
        )
        options = {option["id"] for option in payload["options"]} - {"reject"}
        if response.event_id != event_id or response.recommendation not in options or not response.reason:
            raise ProviderError("模型方案缺少有效的事件 ID、动作或依据。")
    except ProviderError as error:
        fallback_reason = error.message
    except Exception:
        fallback_reason = "真实模型暂不可用。"

    with digital_twin.state_lock:
        if (demo.run is not session or not session.active or session.reviews.get(event_id) is not review
                or review["model_status"] != "running"):
            return
        if review["status"] != "pending":
            review["model_status"] = "cancelled"
        elif fallback_reason:
            review.update(model_status="failed", source="fallback", fallback_reason=fallback_reason)
        else:
            review.update(model_status="complete", source="model", model_reason=response.reason,
                          model_action=response.recommendation)
            log_review(session, review, response.reason, "model")


def supervisor_tick(now: float | None = None):
    """Run one supervisor decision; returns the Agent result when an analysis ran."""

    global _last_auto_at, _last_run_id, _last_error
    now = monotonic() if now is None else now
    config = get_config()
    if not (config.live and config.auto_enabled):
        with digital_twin.state_lock:
            session = demo.run
            if session is not None and session.active and session.ai_auto_defer:
                session.ai_auto_defer = False
            if session and session.active and session.decision_mode == "live" and not session.ai_auto_disabled:
                session.ai_auto_fallback = "真实 AI 模式已停用，已使用确定性回退。"
                session.ai_auto_disabled = True
        return None

    run_id: str | None = None
    target_phase = None
    with digital_twin.state_lock:
        session = demo.run
        if session is None or not session.active:
            _last_run_id = None
            return None
        if not session.allows_live_decision:
            session.ai_auto_defer = False
            return None
        if session.ai_takeover or session.ai_auto_disabled or session.fault_at is not None:
            session.ai_auto_defer = False
            return None
        if session.tearing_mode is not None and session.tearing_mode.severity == "protection":
            session.ai_auto_defer = False
            return None
        if session.id != _last_run_id:
            _last_run_id = session.id
            _last_auto_at = 0.0
        device = digital_twin.device_metadata(demo.FAULT_DEVICE)
        state = digital_twin.current_state(device)
        target_phase = digital_twin.telemetry_device(
            device, state, now, digital_twin.utc_timestamp(),
        )["phase"]
        if target_phase != "flat_top":
            session.ai_auto_defer = session.decision_mode == "live"
            if session.ai_auto_defer:
                session.ai_auto_deadline = _lease(config, now)
            return None
        # Claim the automatic decision path before the signal reaches 0.35 so
        # the deterministic Mock threshold cannot race with the real Agent.
        session.ai_auto_defer = True
        session.ai_auto_deadline = _lease(config, now)
        run_id = session.id
        signal = session.mock_signal

    # Wait until the warning threshold is reached; before that there is
    # nothing for the Agent to decide and no need to spend tokens.  Triggering
    # at 0.35 also guarantees the first live decision is a warning (or later),
    # so the normal demonstration order warn -> protect is preserved.
    if signal < demo.MOCK_WARNING_THRESHOLD:
        return None
    if _last_auto_at and now - _last_auto_at < config.auto_interval_seconds:
        return None
    _last_auto_at = now
    try:
        result = run_analysis(
            target_device_id=demo.FAULT_DEVICE,
            run_id=run_id,
            apply=True,
            trigger="auto",
        )
        _last_error = None
        return result
    except AnalysisBusy:
        return None
    except Exception as error:  # pragma: no cover - defensive supervisor
        _last_error = type(error).__name__
        with digital_twin.state_lock:
            session = demo.run
            if session is not None and session.id == run_id and session.active:
                session.ai_auto_disabled = True
                session.ai_auto_defer = False
                session.ai_auto_fallback = "真实 Agent 分析暂不可用，已使用确定性回退。"
        return None


async def supervisor_loop():
    """Lifespan task: tick the supervisor without blocking demo sampling."""

    import anyio

    while True:
        await anyio.sleep(0.5)
        try:
            await anyio.to_thread.run_sync(supervisor_tick)
        except Exception:  # pragma: no cover - keep the demo loop alive
            continue


async def review_loop():
    import anyio

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(model_review_loop)
        while True:
            await anyio.sleep(0.5)
            await anyio.to_thread.run_sync(prepare_reviews, get_config())


async def model_review_loop():
    import anyio

    while True:
        await anyio.sleep(0.5)
        config = get_config()
        if config.live:
            await anyio.to_thread.run_sync(analyze_review, config)
