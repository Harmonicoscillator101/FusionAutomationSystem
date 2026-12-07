from dataclasses import dataclass
from functools import lru_cache
import json
from math import cbrt, exp, sqrt
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


Fuel = Literal["dt", "dhe3"]


@dataclass(frozen=True)
class PlasmaPoint:
    fuel: Fuel
    te: float
    ti: float
    ne: float


class PlasmaInputs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    fuel: Fuel
    te: Annotated[float, Field(ge=2, le=80, description="Central electron temperature in keV")]
    ti: Annotated[float, Field(ge=2, le=80, description="Central ion temperature in keV")]
    ne: Annotated[float, Field(ge=2, le=30, description="Central electron density in 10^19 m^-3")]


# Bosch–Hale, Nuclear Fusion 32 (1992), table VII. The fit returns cm³/s.
REACTIONS = {
    "dt": (2, 17.59, 14.06, 34.3827, 1124656,
           (1.17302e-9, 1.51361e-2, 7.51886e-2, 4.60643e-3, 1.35e-2, -1.06750e-4, 1.36600e-5)),
    "dhe3": (3, 18.35, 0, 68.7508, 1124572,
             (5.51036e-10, 6.41918e-3, -2.02896e-3, -1.91080e-5, 1.35776e-4, 0, 0)),
}

ELECTRIC_EFFICIENCY = 0.35
JOULES_PER_MEV = 1.602176634e-13
JOULES_PER_KEV = JOULES_PER_MEV / 1000
STATIC = Path(__file__).resolve().parents[1] / "web/static"
EQUILIBRIUM_FILES = {
    "mast": STATIC / "tokamak/mast.json",
    "w7x": STATIC / "stellarator/w7x.json",
    "solovev": STATIC / "frc/solovev.json",
}


@lru_cache(maxsize=None)
def equilibrium_volumes(model: str):
    with EQUILIBRIUM_FILES[model].open(encoding="utf-8") as file:
        return tuple(json.load(file)["volumeByFluxM3"])


def calculate_outputs(inputs: PlasmaInputs | PlasmaPoint, volumes: tuple[float, ...]):
    shells = []
    electron_energy = 0.0
    ion_energy = 0.0
    active_charge = REACTIONS[inputs.fuel][0]
    for index, volume in enumerate(volumes):
        flux = (index + 0.5) / len(volumes)
        temperature_shape = (1 - flux) ** 1.4
        temperature = 1 + (inputs.ti - 1) * temperature_shape
        electron_temperature = 1 + (inputs.te - 1) * temperature_shape
        electron_density = 1e19 * inputs.ne * (0.25 + 0.75 * (1 - flux) ** 0.75)
        shells.append((volume, temperature, electron_density))
        electron_energy += 1.5 * volume * electron_density * electron_temperature * JOULES_PER_KEV
        ion_energy += 1.5 * volume * (2 * electron_density / active_charge) * temperature * JOULES_PER_KEV

    comparison = {}
    for fuel, (charge, energy, neutron_energy, gamow, mass, coefficients) in REACTIONS.items():
        c1, c2, c3, c4, c5, c6, c7 = coefficients
        rate = 0.0
        for volume, t, ne in shells:
            theta = t / (1 - t * (c2 + t * (c4 + t * c6)) / (1 + t * (c3 + t * (c5 + t * c7))))
            xi = cbrt(gamow**2 / (4 * theta))
            reactivity = 1e-6 * c1 * theta * sqrt(xi / (mass * t**3)) * exp(-3 * xi)
            rate += volume * (ne / charge)**2 * reactivity
        fusion = rate * energy * JOULES_PER_MEV / 1e6
        comparison[fuel] = {
            "reaction_rate_per_second": rate,
            "fusion_mw": fusion,
            "neutron_mw": fusion * neutron_energy / energy,
            "gross_electric_mwe": fusion * ELECTRIC_EFFICIENCY,
        }
    return {
        **comparison[inputs.fuel],
        "plasma_thermal_energy_mj": (electron_energy + ion_energy) / 1e6,
        "electric_efficiency": ELECTRIC_EFFICIENCY,
        "by_fuel": comparison,
    }
