"""Background supervisor that lets the real Agent manage the automatic demo.

The deterministic Mock thresholds remain the default.  Only when ``FAS_AI_MODE``
is effectively live, ``FAS_AI_AUTO`` is enabled and an automatic scenario is
running does this supervisor take over the warning/protection decisions.  It
keeps the sampling loop responsive by running the multi-agent analysis in a
worker thread and never holds the digital-twin lock while calling the model.
"""

from __future__ import annotations

from time import monotonic

from .. import demo, digital_twin
from .config import get_config
from .orchestrator import AnalysisBusy, run_analysis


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
        return None

    run_id: str | None = None
    target_phase = None
    with digital_twin.state_lock:
        session = demo.run
        if session is None or not session.active:
            _last_run_id = None
            return None
        if session.scenario != "auto_tearing_mode":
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
            session.ai_auto_defer = False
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
