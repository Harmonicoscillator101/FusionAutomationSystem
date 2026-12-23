"""Energy accounting and electrical Agent dispatch for the city demo."""

from dataclasses import dataclass, field


CAPACITY_MWH = 0.006
INITIAL_SOC = 0.60
LOW_SOC = 0.20
CHARGE_LIMIT_MW = 2.0
DISCHARGE_LIMIT_MW = 2.0
RECOVERY_MW = 0.2


@dataclass
class PowerStorage:
    energy_mwh: float = CAPACITY_MWH * INITIAL_SOC
    power: dict = field(default_factory=lambda: dict(fusion_charge_mw=0.0, recovery_mw=0.0, discharge_mw=0.0))

    @property
    def status(self) -> str:
        if self.energy_mwh <= 1e-10:
            return "empty"
        if self.energy_mwh <= CAPACITY_MWH * LOW_SOC:
            return "low"
        return "normal"

    def settle(self, seconds: float):
        net_charge = self.power["fusion_charge_mw"] + self.power["recovery_mw"] - self.power["discharge_mw"]
        energy = self.energy_mwh + net_charge * max(0.0, seconds) / 3600
        self.energy_mwh = min(CAPACITY_MWH, max(0.0, energy))

    def dispatch(self, generation_mw: float, demand_mw: float, seconds: float, active: bool = True) -> dict:
        balance = round(generation_mw - demand_mw, 6)
        surplus = recovery = discharge = 0.0
        if active:
            if balance < 0 and self.status != "empty":
                discharge = min(DISCHARGE_LIMIT_MW, -balance, self.energy_mwh * 3600 / seconds)
            elif balance >= 0:
                limit = min(CHARGE_LIMIT_MW, (CAPACITY_MWH - self.energy_mwh) * 3600 / seconds)
                surplus = min(balance, limit)
                recovery = min(RECOVERY_MW, limit - surplus)
        return {"fusion_charge_mw": surplus, "recovery_mw": recovery, "discharge_mw": discharge}

    def snapshot(self, power: dict | None = None) -> dict:
        return {
            "energy_mwh": round(self.energy_mwh, 8),
            "capacity_mwh": CAPACITY_MWH,
            "soc": round(self.energy_mwh / CAPACITY_MWH, 6),
            "low_soc_threshold": LOW_SOC,
            "status": self.status,
            "charge_limit_mw": CHARGE_LIMIT_MW,
            "discharge_limit_mw": DISCHARGE_LIMIT_MW,
            **(self.power if power is None else power),
        }
