"""Export an axisymmetric Solov'ev field-reversed equilibrium for the digital twin."""

import json
from math import cos, pi, sin, sqrt
from pathlib import Path


OUTPUT = Path(__file__).resolve().parents[1] / "web/static/frc/solovev.json"
EQUILIBRIUM_SOURCE = "https://arxiv.org/abs/2507.04596"
SCALE_SOURCE = "https://doi.org/10.1038/s41467-025-58849-5"

# Roche et al., Fig. 4 and accompanying text, give these approximate scales
# for a simulated C-2W equilibrium. Use them to scale the analytic equilibrium.
RADIUS_M = 0.4
HALF_LENGTH_M = 1.0
TRAPPED_FLUX_WB = 0.006
FIELD_SCALE_T = 4 * TRAPPED_FLUX_WB / (pi * RADIUS_M**2)


def surface_points(flux):
    """Sample s = 1 - 4 u (1 - u - v²), with u = (R/Rs)² and v = Z/Zs."""
    angles = [pi * (i / 96 - 0.5) for i in range(97)]
    last = len(angles) - 1
    if flux == 1:
        return [
            [0.0 if i in (0, last) else RADIUS_M * cos(angle), HALF_LENGTH_M * sin(angle)]
            for i, angle in enumerate(angles)
        ]

    threshold = sqrt(1 - flux)
    extent = sqrt(1 - threshold)
    outer = []
    inner = []
    for i, angle in enumerate(angles):
        v = extent * sin(angle)
        span = 1 - v**2
        root = 0 if i in (0, last) else extent * cos(angle) * sqrt(span + threshold)
        outer_u = (span + root) / 2
        inner_u = (1 - flux) / (4 * outer_u)
        z = HALF_LENGTH_M * v
        outer.append([RADIUS_M * sqrt(outer_u), z])
        inner.append([RADIUS_M * sqrt(inner_u), z])
    return outer + inner[-2:0:-1]


def enclosed_volume(flux):
    """Integrate the area of circular annuli inside a surface over Z."""
    if flux == 1:
        return 4 * pi * RADIUS_M**2 * HALF_LENGTH_M / 3
    threshold = sqrt(1 - flux)
    extent_squared = 1 - threshold
    steps = 128
    angle_step = pi / (2 * steps)
    weighted_area = 0.0
    # Substituting v = sqrt(1 - threshold) sin(t) removes the endpoint square root.
    for i in range(steps + 1):
        angle = i * angle_step
        span = 1 - extent_squared * sin(angle)**2
        integrand = extent_squared * cos(angle)**2 * sqrt(span + threshold)
        weight = 1 if i in (0, steps) else 4 if i % 2 else 2
        weighted_area += weight * integrand
    return 2 * pi * RADIUS_M**2 * HALF_LENGTH_M * weighted_area * angle_step / 3


def export():
    volumes = [enclosed_volume(i / 100) for i in range(101)]
    axis_radius = RADIUS_M / sqrt(2)
    # Bz = B0 (2u + v² - 1) for a positive axial field at the midplane edge.
    # Integrate the azimuthal current density from curl(B)/mu0 over the R–Z half-plane.
    mu0 = 4 * pi * 1e-7
    current = -FIELD_SCALE_T * (1 / HALF_LENGTH_M**2 + 4 / RADIUS_M**2) * (
        2 * RADIUS_M**2 * HALF_LENGTH_M / 3
    ) / mu0
    data = {
        "source": EQUILIBRIUM_SOURCE,
        "scaleSource": SCALE_SOURCE,
        "separatrixRadiusM": RADIUS_M,
        "halfLengthM": HALF_LENGTH_M,
        "axialFieldScaleT": FIELD_SCALE_T,
        "plasmaCurrentMA": current / 1e6,
        "trappedPoloidalFluxWb": TRAPPED_FLUX_WB,
        "axis": [axis_radius, 0],
        "xPoints": [[0, -HALF_LENGTH_M], [0, HALF_LENGTH_M]],
        "boundary": surface_points(1),
        "surfaces": [
            {"flux": level, "points": surface_points(level)}
            for level in (0.0025, 0.01, 0.025, *(i / 20 for i in range(1, 20)))
        ],
        "volumeByFluxM3": [round(outer - inner, 12) for inner, outer in zip(volumes, volumes[1:])],
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as file:
        json.dump(data, file, separators=(",", ":"), allow_nan=False)
        file.write("\n")


if __name__ == "__main__":
    export()
