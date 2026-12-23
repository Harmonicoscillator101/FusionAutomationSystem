"""Time-resolved pulse for the Solov’ev demonstration device."""

from dataclasses import dataclass

from .plasma import PlasmaInputs, PlasmaPoint, calculate_outputs

MS_PER_DEMO_SECOND = 10
FORMATION_END = 30
COMPRESSION_END = 90
SUSTAIN_END = 190
DECAY_MS = 70
PROTECTIVE_DECAY_MS = 25
RESTART_DELAY_SECONDS = 8


@dataclass
class FrcPulse:
    started: float
    target: PlasmaInputs
    stopped_ms: float | None = None

    @property
    def decay_start(self):
        return SUSTAIN_END if self.stopped_ms is None else self.stopped_ms

    @property
    def end_ms(self):
        return self.decay_start + (DECAY_MS if self.stopped_ms is None else PROTECTIVE_DECAY_MS)

    def elapsed_ms(self, now):
        return min(self.end_ms, max(0.0, (now - self.started) * MS_PER_DEMO_SECOND))

    def phase(self, elapsed):
        if elapsed >= self.end_ms:
            return "complete"
        if elapsed >= self.decay_start:
            return "frc_decay"
        if elapsed < FORMATION_END:
            return "frc_formation"
        if elapsed < COMPRESSION_END:
            return "frc_compression"
        return "frc_sustain"

    def end_early(self, now):
        if self.stopped_ms is None and self.elapsed_ms(now) < SUSTAIN_END:
            self.stopped_ms = self.elapsed_ms(now)

    @staticmethod
    def amplitude(elapsed):
        if elapsed < FORMATION_END:
            return 0.35 * elapsed / FORMATION_END
        if elapsed < COMPRESSION_END:
            return 0.35 + 0.65 * (elapsed - FORMATION_END) / (COMPRESSION_END - FORMATION_END)
        return 1.0

    def observe(self, now, volumes):
        elapsed = self.elapsed_ms(now)
        fraction = self.amplitude(elapsed)
        if elapsed >= self.decay_start:
            remaining = (self.end_ms - elapsed) / (self.end_ms - self.decay_start)
            fraction = self.amplitude(self.decay_start) * remaining ** 2
        point = PlasmaPoint(
            self.target.fuel,
            1 + (self.target.te - 1) * fraction,
            1 + (self.target.ti - 1) * fraction,
            self.target.ne * fraction,
        )
        return calculate_outputs(point, volumes), {
            "phase": self.phase(elapsed), "elapsed_ms": round(elapsed, 2), "duration_ms": self.end_ms,
            "ms_per_demo_second": MS_PER_DEMO_SECOND, "ended_early": self.stopped_ms is not None,
            "actual_inputs": {"fuel": point.fuel, "te": point.te, "ti": point.ti, "ne": point.ne},
        }
