"""Sample the final equilibrium in the DESC W7-X example for the digital twin."""

import argparse
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
from scipy.special import eval_jacobi


SOURCE = (
    "https://github.com/PlasmaControl/DESC/blob/7502abe5f90ab04e2555b687222ace6369b8a6cf/"
    "desc/examples/W7-X_output.h5"
)
SOURCE_SHA256 = "3516d82f2282ca816aaa7f58ab3d4f023da4ed646b3036a1e2f053e772663a30"
EQUILIBRIUM_INDEX = 7
OUTPUT = Path(__file__).resolve().parents[1] / "web/static/stellarator/w7x.json"


def fourier(angle, mode, derivative=False):
    phase = np.outer(angle, abs(mode))
    if derivative:
        return abs(mode) * np.where(mode < 0, np.cos(phase), -np.sin(phase))
    return np.where(mode < 0, np.sin(phase), np.cos(phase))


def evaluate(equilibrium, component, rho, theta, phi, poloidal_derivative=False):
    """Evaluate one component of DESC's Fourier–Zernike basis on a tensor grid."""
    l, m, n = equilibrium[f"_{component}_basis/_modes"][:].T
    radius = rho[:, None]
    radial = radius ** abs(m) * eval_jacobi((l - abs(m)) // 2, 0, abs(m), 2 * radius**2 - 1)
    poloidal = fourier(theta, m, derivative=poloidal_derivative)
    toroidal = fourier(phi * equilibrium["_NFP"][()], n)
    coefficients = equilibrium[f"_{component}_lmn"][:]
    return np.einsum("sl,tl,pl,l->spt", radial, poloidal, toroidal, coefficients, optimize=True)


def coordinates(equilibrium, rho, theta, phi):
    return np.stack([evaluate(equilibrium, component, rho, theta, phi) for component in ("R", "Z")], axis=-1)


def enclosed_volumes(equilibrium, flux_edges, period):
    # R² * dZ/dtheta has at most three times the original Fourier bandwidth.
    resolution = 3 * int(max(equilibrium["_M"][()], equilibrium["_N"][()])) + 1
    angles = np.linspace(0, 2 * np.pi, resolution, endpoint=False)
    rho = np.sqrt(flux_edges)
    phi = angles * period / (2 * np.pi)
    r = evaluate(equilibrium, "R", rho, angles, phi)
    z_theta = evaluate(equilibrium, "Z", rho, angles, phi, poloidal_derivative=True)
    # By Green's theorem, the section integral of R dR dZ is the contour integral of R² dZ / 2.
    return np.abs((2 * np.pi)**2 * (r**2 * z_theta).mean(axis=(1, 2)) / 2)


def export(sample):
    source_hash = hashlib.sha256(sample.read_bytes()).hexdigest()
    if source_hash != SOURCE_SHA256:
        raise ValueError("Expected the pinned DESC W7-X example listed in the README")

    with h5py.File(sample, "r") as file:
        eq = file[f"_equilibria/{EQUILIBRIUM_INDEX}"]
        nfp = int(eq["_NFP"][()])
        period = 2 * np.pi / nfp
        theta = np.linspace(0, 2 * np.pi, 64, endpoint=False)
        phi = np.linspace(0, period, 360 // nfp, endpoint=False)
        flux = np.r_[0, 0.0025, 0.01, 0.025, np.arange(1, 21) / 20]
        samples = coordinates(eq, np.sqrt(flux), theta, phi)
        volume = enclosed_volumes(eq, np.linspace(0, 1, 101), period)
        shells = np.diff(volume)
        if not np.all(np.isfinite(shells) & (shells > 0)):
            raise ValueError("The equilibrium must have nested flux shells with positive volume")

        # At the axis, the first-order cross-section Jacobian gives |B_phi| = |Psi| / (pi |J_RZ|).
        epsilon = 1e-5
        near_axis, = coordinates(eq, np.array([epsilon]), np.arange(4) * np.pi / 2, phi)
        basis_x = (near_axis[:, 0] - near_axis[:, 2]) / (2 * epsilon)
        basis_y = (near_axis[:, 1] - near_axis[:, 3]) / (2 * epsilon)
        jacobian = basis_x[:, 0] * basis_y[:, 1] - basis_x[:, 1] * basis_y[:, 0]
        toroidal_flux = float(eq["_Psi"][()])
        axis_field = abs(toroidal_flux) / (np.pi * np.abs(jacobian))
        iota = eq["_iota/_params"][:]
        iota_modes = eq["_iota/_basis/_modes"][:, 0]

        data = {
            "source": SOURCE,
            "sourceSha256": source_hash,
            "descVersion": file["__version__"].asstr()[()],
            "equilibriumIndex": EQUILIBRIUM_INDEX,
            "fieldPeriods": nfp,
            "toroidalFluxWb": toroidal_flux,
            "rotationalTransform": {"axis": float(iota[iota_modes == 0].sum()), "edge": float(iota.sum())},
            "axisToroidalFieldRangeT": [round(float(axis_field.min()), 6), round(float(axis_field.max()), 6)],
            "axis": samples[0, :, 0].round(6).tolist(),
            "surfaces": [
                {"flux": float(level), "sections": rings.round(6).tolist()}
                for level, rings in zip(flux[1:], samples[1:], strict=True)
            ],
            "volumeByFluxM3": shells.round(8).tolist(),
        }

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as file:
        json.dump(data, file, separators=(",", ":"), allow_nan=False)
        file.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path, help="Pinned DESC W7-X_output.h5 file")
    export(parser.parse_args().sample)
