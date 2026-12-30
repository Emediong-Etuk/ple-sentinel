"""Named textbook formulas per discipline, on plain floats in the stated units.

These carry no code limits, table values or project data: every limit has to come from the task's documents. Where no
formula here applies, the agent states its own expression and the ledger records that it did.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Callable

from sentinel import calc


@dataclasses.dataclass(frozen=True)
class Formula:
  discipline: str
  description: str
  params: dict[str, str]
  unit: str
  fn: Callable[..., float]


def _vd(factor):
  return lambda current, length, r, x, pf, sets: (
      factor * current * (length / 1000) * (r * pf + x * math.sqrt(1 - pf * pf)) / sets)


def _positive_log(ratio):
  if ratio <= 0:
    raise calc.CalcError("logarithm of a non-positive stress ratio")
  return math.log10(ratio)


_CABLE = {"current": "A", "length": "ft", "r": "ohm", "x": "ohm", "pf": "", "sets": ""}
FORMULAS: dict[str, Formula] = {
    "voltage_drop_3ph": Formula(
        "electrical", "Line-to-line drop sqrt(3)*I*L*(R*pf + X*sin)/sets; r and x are ohm per 1000 ft, L one way",
        _CABLE, "V", _vd(math.sqrt(3))),
    "voltage_drop_1ph": Formula(
        "electrical", "Two-wire drop 2*I*L*(R*pf + X*sin)/sets; r and x are ohm per 1000 ft, L one way",
        _CABLE, "V", _vd(2)),
    "full_load_current_3ph": Formula(
        "electrical", "S/(sqrt(3)*V)", {"power": "VA", "voltage": "V"}, "A",
        lambda power, voltage: power / (math.sqrt(3) * voltage)),
    "ampacity_temperature_correction": Formula(
        "electrical", "Table ampacity moved to another ambient: I*sqrt((Tc-Ta2)/(Tc-Ta1)), temperatures as numbers in C",
        {"ampacity": "A", "conductor_c": "", "table_ambient_c": "", "ambient_c": ""}, "A",
        lambda ampacity, conductor_c, table_ambient_c, ambient_c: ampacity * math.sqrt(
            (conductor_c - ambient_c) / (conductor_c - table_ambient_c))),
    "consolidation_settlement_nc": Formula(
        "civil", "Normally consolidated primary settlement Cc*H/(1+e0)*log10((s0+ds)/s0)",
        {"cc": "", "thickness": "m", "e0": "", "initial_stress": "kPa", "stress_increase": "kPa"}, "m",
        lambda cc, thickness, e0, initial_stress, stress_increase: (
            cc * thickness / (1 + e0) * _positive_log((initial_stress + stress_increase) / initial_stress))),
    "stress_increase_2to1": Formula(
        "civil", "Average stress at depth z under a B x L footing, 2:1 spread: P/((B+z)(L+z))",
        {"load": "kN", "width": "m", "length": "m", "depth": "m"}, "kPa",
        lambda load, width, length, depth: load / ((width + depth) * (length + depth))),
    "manning_flow": Formula(
        "civil", "Open-channel flow 1.49/n*A*R^(2/3)*S^0.5",
        {"n": "", "area": "ft**2", "hydraulic_radius": "ft", "slope": ""}, "ft**3/s",
        lambda n, area, hydraulic_radius, slope: (
            1.49 / n * area * hydraulic_radius ** (2 / 3) * math.sqrt(slope))),
    "weir_flow": Formula(
        "civil", "Weir flow C*L*H^1.5 with C in US units",
        {"coefficient": "", "length": "ft", "head": "ft"}, "ft**3/s",
        lambda coefficient, length, head: coefficient * length * head ** 1.5),
    "diaphragm_unit_shear": Formula(
        "structural", "End unit shear of a simple-span diaphragm under uniform load: w*L/(2*b)",
        {"load": "lbf/ft", "span": "ft", "depth": "ft"}, "lbf/ft",
        lambda load, span, depth: load * span / (2 * depth)),
    "simple_beam_moment": Formula(
        "structural", "Midspan moment w*L^2/8", {"load": "lbf/ft", "span": "ft"}, "lbf*ft",
        lambda load, span: load * span ** 2 / 8),
    "simple_beam_deflection": Formula(
        "structural", "Midspan deflection 5*w*L^4/(384*E*I)",
        {"load": "lbf/inch", "span": "inch", "modulus": "lbf/inch**2", "inertia": "inch**4"}, "inch",
        lambda load, span, modulus, inertia: 5 * load * span ** 4 / (384 * modulus * inertia)),
    "sensible_heat": Formula(
        "mechanical", "Heat carried by a flow rho*Q*cp*dT",
        {"density": "kg/m**3", "flow": "m**3/s", "specific_heat": "J/(kg*K)", "delta_t": "K"}, "W",
        lambda density, flow, specific_heat, delta_t: density * flow * specific_heat * delta_t),
    "pipe_velocity": Formula(
        "mechanical", "Mean velocity 4*Q/(pi*D^2)", {"flow": "ft**3/s", "diameter": "ft"}, "ft/s",
        lambda flow, diameter: 4 * flow / (math.pi * diameter ** 2)),
    "darcy_head_loss": Formula(
        "mechanical", "Friction head f*(L/D)*v^2/(2g)",
        {"friction_factor": "", "length": "m", "diameter": "m", "velocity": "m/s"}, "m",
        lambda friction_factor, length, diameter, velocity: (
            friction_factor * length / diameter * velocity ** 2 / (2 * 9.80665))),
    "uniform_present_worth": Formula(
        "mechanical", "Present worth of an equal yearly amount A*((1+i)^n-1)/(i*(1+i)^n); i as a fraction",
        {"annual": "", "rate": "", "years": ""}, "",
        lambda annual, rate, years: (
            annual * years if rate == 0 else annual * ((1 + rate) ** years - 1) / (rate * (1 + rate) ** years))),
}


def run(name: str, inputs: dict[str, tuple]) -> tuple[float, str]:
  """Runs a named formula on `{param: (value, unit)}`; returns the result and its unit."""
  formula = FORMULAS.get(name)
  if formula is None:
    raise calc.CalcError(f"no formula {name!r}; known: {', '.join(FORMULAS)}")
  if set(inputs) != set(formula.params):
    raise calc.CalcError(f"{name} takes exactly {', '.join(formula.params)}")
  values = {k: calc.convert(v, unit, formula.params[k]) for k, (v, unit) in inputs.items()}
  try:
    result = formula.fn(**values)
  except (ArithmeticError, ValueError) as exc:
    raise calc.CalcError(f"{name}: {exc}") from None
  if isinstance(result, complex) or not math.isfinite(result):
    raise calc.CalcError(f"{name}: the result is not a finite real number")
  return result, formula.unit


def catalog() -> str:
  return "\n".join(
      f"- {n}({', '.join(f'{p} [{u}]' if u else p for p, u in f.params.items())}) -> {f.unit or 'number'}: "
      f"{f.description}" for n, f in FORMULAS.items())
