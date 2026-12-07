"""Finite operating pulses for the MAST-based tokamak demonstration."""

from dataclasses import dataclass, field

from .plasma import Fuel, PlasmaInputs, PlasmaPoint, calculate_outputs


RAMP_UP_SECONDS = 10
FLAT_TOP_SECONDS = 30
RAMP_DOWN_SECONDS = 10
COOLDOWN_SECONDS = 15
RETARGET_SECONDS = 3
SAMPLES_PER_SECOND = 4
SAMPLE_SECONDS = 1 / SAMPLES_PER_SECOND
OFF = (1.0, 1.0, 0.0)


@dataclass(frozen=True)
class Ramp:
    start: float
    duration: float
    previous: tuple[float, float, float]
    target: tuple[float, float, float]

    def at(self, elapsed: float) -> tuple[float, float, float]:
        if elapsed <= self.start:
            return self.previous
        if elapsed >= self.start + self.duration:
            return self.target
        x = (elapsed - self.start) / self.duration
        fraction = x * x * (3 - 2 * x)
        te, ti, ne = self.previous
        target_te, target_ti, target_ne = self.target
        return (
            te + fraction * (target_te - te),
            ti + fraction * (target_ti - ti),
            ne + fraction * (target_ne - ne),
        )


@dataclass
class TokamakPulse:
    started: float
    fuel: Fuel
    ramps: list[Ramp]
    shutdown_at: float = RAMP_UP_SECONDS + FLAT_TOP_SECONDS
    ramp_down_seconds: float = RAMP_DOWN_SECONDS
    sampled_power: list[float] = field(default_factory=lambda: [0.0])
    sampled_energy_mwh: float = 0.0

    @classmethod
    def start(cls, now: float, inputs: PlasmaInputs):
        ramp = Ramp(0.0, RAMP_UP_SECONDS, OFF, (inputs.te, inputs.ti, inputs.ne))
        return cls(now, inputs.fuel, [ramp])

    @property
    def plasma_end(self) -> float:
        return self.shutdown_at + self.ramp_down_seconds

    @property
    def duration(self) -> float:
        return self.plasma_end + COOLDOWN_SECONDS

    def elapsed(self, now: float) -> float:
        return min(self.duration, max(0.0, now - self.started))

    def phase(self, elapsed: float) -> tuple[str, float]:
        if elapsed >= self.duration:
            return "complete", self.duration
        if elapsed >= self.plasma_end:
            return "cooldown", self.duration
        if elapsed >= self.shutdown_at:
            return "ramp_down", self.plasma_end
        if elapsed < RAMP_UP_SECONDS:
            return "ramp_up", min(RAMP_UP_SECONDS, self.shutdown_at)
        return "flat_top", self.shutdown_at

    def _ramp_at(self, elapsed: float) -> Ramp:
        return next(ramp for ramp in reversed(self.ramps) if ramp.start <= elapsed)

    def point_at(self, elapsed: float) -> PlasmaPoint:
        if elapsed >= self.shutdown_at:
            previous = self._ramp_at(self.shutdown_at).at(self.shutdown_at)
            ramp = Ramp(self.shutdown_at, self.ramp_down_seconds, previous, OFF)
        else:
            ramp = self._ramp_at(elapsed)
        return PlasmaPoint(self.fuel, *ramp.at(elapsed))

    def retarget(self, elapsed: float, inputs: PlasmaInputs):
        previous = self._ramp_at(elapsed).at(elapsed)
        duration = max(RAMP_UP_SECONDS - elapsed, RETARGET_SECONDS)
        self.ramps.append(Ramp(elapsed, duration, previous, (inputs.te, inputs.ti, inputs.ne)))

    def observe(self, now: float, volumes: tuple[float, ...]):
        elapsed = self.elapsed(now)
        phase, phase_end = self.phase(elapsed)
        sample_index = int(elapsed * SAMPLES_PER_SECOND)
        while len(self.sampled_power) <= sample_index:
            t = len(self.sampled_power) * SAMPLE_SECONDS
            # Integrate using the preceding grid point, so reading at a fractional
            # step or editing a setpoint never changes the previously accrued energy.
            self.sampled_energy_mwh += self.sampled_power[-1] * SAMPLE_SECONDS / 3600
            power = calculate_outputs(self.point_at(t), volumes)["gross_electric_mwe"] if t < self.plasma_end else 0.0
            self.sampled_power.append(power)

        point = self.point_at(elapsed)
        outputs = calculate_outputs(point, volumes)
        energy = self.sampled_energy_mwh + self.sampled_power[-1] * (elapsed - sample_index * SAMPLE_SECONDS) / 3600
        history = [[tick * SAMPLE_SECONDS, power] for tick, power in enumerate(self.sampled_power)
                   if tick % SAMPLES_PER_SECOND == 0]
        if elapsed > history[-1][0]:
            history.append([elapsed, outputs["gross_electric_mwe"]])
        te, ti, ne = self.ramps[0].target
        return outputs, {
            "phase": phase,
            "time_basis": "demo_seconds",
            "elapsed_seconds": elapsed,
            "phase_remaining_seconds": phase_end - elapsed,
            "duration_seconds": self.duration,
            "can_start": phase == "complete",
            "can_stop": elapsed < self.shutdown_at,
            "actual_inputs": actual_inputs(point),
            "profile_reference": {"te": te, "ti": ti, "ne": ne},
            "gross_energy_mwh": energy,
            "power_history": history,
        }


def actual_inputs(point: PlasmaPoint):
    return {
        "fuel": point.fuel,
        "te": point.te if point.ne > 0 else None,
        "ti": point.ti if point.ne > 0 else None,
        "ne": point.ne,
    }


def idle_state(fuel: Fuel, volumes: tuple[float, ...]):
    point = PlasmaPoint(fuel, *OFF)
    return calculate_outputs(point, volumes), {
        "phase": "idle",
        "time_basis": "demo_seconds",
        "elapsed_seconds": 0.0,
        "phase_remaining_seconds": 0.0,
        "duration_seconds": RAMP_UP_SECONDS + FLAT_TOP_SECONDS + RAMP_DOWN_SECONDS + COOLDOWN_SECONDS,
        "can_start": True,
        "can_stop": False,
        "actual_inputs": actual_inputs(point),
        "profile_reference": None,
        "gross_energy_mwh": 0.0,
        "power_history": [],
    }
