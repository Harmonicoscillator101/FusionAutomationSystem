export const fuels = {
  dt: { name: "D–T", reaction: "D + T → ⁴He + n" },
  dhe3: { name: "D–³He", reaction: "D + ³He → ⁴He + p" },
};

const temperatureShape = flux => (1 - flux) ** 1.4;
const densityShape = flux => (1 - flux) ** 0.75;
const electronTemperature = (flux, settings) => 1 + (settings.te - 1) * temperatureShape(flux);
const ionTemperature = (flux, settings) => 1 + (settings.ti - 1) * temperatureShape(flux);
const density = (flux, settings) => settings.ne * (0.25 + 0.75 * densityShape(flux));
const diffusivity = flux => 0.35 + 1.15 * flux ** 2;

export const layers = {
  te: {
    label: "电子温度 Tₑ", unit: "keV", at: electronTemperature,
    domain: s => [1, s.te], pulseDomain: reference => [1, reference.te],
  },
  ti: {
    label: "离子温度 Tᵢ", unit: "keV", at: ionTemperature,
    domain: s => [1, s.ti], pulseDomain: reference => [1, reference.ti],
  },
  ne: {
    label: "电子密度 nₑ", unit: "10¹⁹ m⁻³", at: density,
    domain: s => [s.ne / 4, s.ne], pulseDomain: reference => [0, reference.ne],
  },
  transport: {
    label: "电子热扩散系数 χₑ", unit: "m²/s", at: diffusivity, domain: () => [0.35, 1.5],
  },
};
