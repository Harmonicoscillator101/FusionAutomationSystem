"""MAST operating point calculation for callers using the tokamak model directly."""

from .plasma import PlasmaInputs as TokamakInputs
from .plasma import calculate_outputs as integrate_outputs
from .plasma import equilibrium_volumes


def mast_volumes():
    return equilibrium_volumes("mast")


def calculate_outputs(inputs: TokamakInputs):
    return integrate_outputs(inputs, mast_volumes())
