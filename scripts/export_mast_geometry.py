"""Export the static equilibrium from the FreeGS MAST example for the web view."""

import json
from importlib.metadata import version
from pathlib import Path

import contourpy
import numpy as np
from freegs import control, critical, machine, picard
from freegs.equilibrium import Equilibrium
from freegs.jtor import ConstrainPaxisIp
from matplotlib.path import Path as PlotPath

SOURCE = (
    "https://github.com/freegs-plasma/freegs/blob/"
    "04b1cbb0802ac6baba0b5389cdf73412a57f5b3f/MAST-example.ipynb"
)
OUTPUT = Path(__file__).resolve().parents[1] / "web/static/tokamak/mast.json"


def export():
    tokamak = machine.MAST()
    equilibrium = Equilibrium(
        tokamak=tokamak, Rmin=0.1, Rmax=2.0, Zmin=-2.0, Zmax=2.0, nx=65, ny=65
    )
    profile = ConstrainPaxisIp(equilibrium, 3e3, 7e5, 0.4)
    constraints = control.constrain(
        xpoints=[(0.7, -1.1), (0.7, 1.1)],
        isoflux=[(0.7, -1.1, 1.45, 0.0), (0.7, 1.1, 1.45, 0.0)],
        gamma=1e-12,
    )
    constraints(equilibrium)
    picard.solve(equilibrium, profile, constraints)

    axes, x_points = critical.find_critical(equilibrium.R, equilibrium.Z, equilibrium.psi())
    axis = list(axes[0][:2])
    rz_grid = contourpy.contour_generator(
        x=equilibrium.R[:, 0], y=equilibrium.Z[0, :], z=equilibrium.psiN().T
    )
    surfaces = []
    for level in (0.2, 0.4, 0.6, 0.8, 0.95):
        ring, = (
            line for line in rz_grid.lines(level)
            if np.allclose(line[0], line[-1]) and PlotPath(line).contains_point(axis)
        )
        surfaces.append({"flux": level, "points": ring[:-1].round(6).tolist()})

    # Keep the extracted separatrix distinct from contours on the sampled grid.
    boundary = equilibrium.separatrix(npoints=144).round(6)
    flux = equilibrium.psiN()
    # Group axisymmetric integration cells by normalized flux for live fuel comparisons.
    dr, dz = 0.01, 0.01
    r_mid = np.arange(0.105, 2.0, dr)
    z_mid = np.arange(-1.995, 2.0, dz)
    radius, height = np.meshgrid(r_mid, z_mid, indexing="ij")
    inside = PlotPath(boundary).contains_points(
        np.column_stack((radius.ravel(), height.ravel()))
    ).reshape(radius.shape)
    local_flux = np.clip(equilibrium.psiNRZ(radius[inside], height[inside]), 0, 1)
    volume, _ = np.histogram(
        local_flux, bins=100, range=(0, 1), weights=2 * np.pi * radius[inside] * dr * dz
    )
    x_points = [
        [float(r), float(z)] for r, z, _ in x_points
        if np.min(np.hypot(boundary[:, 0] - r, boundary[:, 1] - z)) < 0.08
    ]
    data = {
        "source": SOURCE,
        "versions": {name: version(name) for name in ("freegs", "numpy", "scipy")},
        "axis": axis,
        "xPoints": x_points,
        "boundary": boundary.tolist(),
        "surfaces": surfaces,
        "fluxGrid": {
            "rMin": float(equilibrium.R[0, 0]),
            "rMax": float(equilibrium.R[-1, 0]),
            "zMin": float(equilibrium.Z[0, 0]),
            "zMax": float(equilibrium.Z[0, -1]),
            "values": flux.round(6).tolist(),
        },
        "volumeByFluxM3": volume.round(8).tolist(),
        "axisToroidalFieldT": round(float(equilibrium.Btor(*axis)), 4),
        "plasmaCurrentMA": round(equilibrium.plasmaCurrent() / 1e6, 3),
        "poloidalCoils": [
            {"name": name, "r": coil.R, "z": coil.Z}
            for name, coil in tokamak.coils if name != "P1"
        ],
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as file:
        json.dump(data, file, separators=(",", ":"), allow_nan=False)
        file.write("\n")


if __name__ == "__main__":
    export()
