import math

import pytest

from sentinel import calc
from sentinel import formulas


@pytest.mark.parametrize("value,unit,to,expected", [
    (1, "ft", "m", 0.3048), (1, "psi", "kPa", 6.894757), (1000, "kcmil", "mm**2", 506.7075),
    (50, "%", "", 0.5), (1, "kW", "W", 1000), (1, "gallon/minute", "ft**3/s", 0.00222801),
])
def test_unit_conversion(value, unit, to, expected):
  assert calc.convert(value, unit, to) == pytest.approx(expected, rel=1e-5)


def test_dimensions_are_enforced():
  with pytest.raises(calc.CalcError):
    calc.convert(1, "ft", "A")
  with pytest.raises(calc.CalcError, match="units do not agree"):
    calc.evaluate("a + b", {"a": calc.quantity(1, "ft"), "b": calc.quantity(1, "A")})


def test_expression_with_units():
  out = calc.evaluate("p / (sqrt(3) * v)", {"p": calc.quantity(100, "kVA"), "v": calc.quantity(480, "V")})
  assert out.to("A").magnitude == pytest.approx(120.281, rel=1e-4)


@pytest.mark.parametrize("bad", [
    "__import__('os').system('id')", "a.__class__", "(lambda: 1)()", "[x for x in (1,)]", "open('/etc/passwd')",
    "9**9**9", "1/0", "sqrt(-1)", "", "x" * 3000, "'a' * 9", "nope + 1", "(-8)**0.5", "1e308*1e308",
])
def test_hostile_or_undefined_expressions_are_refused(bad):
  with pytest.raises(calc.CalcError):
    calc.evaluate(bad, {"a": 1.0})


@pytest.mark.parametrize("bad", [None, True, "abc", float("nan"), "inf"])
def test_numbers(bad):
  with pytest.raises(calc.CalcError):
    calc.number(bad)


def test_compare_boundaries():
  assert calc.compare(3.0, "<=", 3.0) and not calc.compare(3.0001, "<=", 3.0)
  assert calc.compare(3.01, "<=", 3.0, 0.02) and not calc.compare(3.03, "<=", 3.0, 0.02)
  assert calc.compare(2.99, ">=", 3.0, 0.02) and not calc.compare(2.9, ">=", 3.0, 0.02)
  assert not calc.compare(3.0, "<", 3.0)


F = formulas.FORMULAS


@pytest.mark.parametrize("name,inputs,expected", [
    ("voltage_drop_3ph", dict(current=(100, "A"), length=(200, "ft"), r=(0.1, "ohm"), x=(0.05, "ohm"),
                              pf=(0.8, ""), sets=(1, "")), math.sqrt(3) * 100 * 0.2 * (0.08 + 0.03)),
    ("voltage_drop_1ph", dict(current=(10, "A"), length=(100, "ft"), r=(1, "ohm"), x=(0, "ohm"),
                              pf=(1, ""), sets=(1, "")), 2.0),
    ("full_load_current_3ph", dict(power=(100, "kVA"), voltage=(480, "V")), 120.281),
    ("ampacity_temperature_correction", dict(ampacity=(100, "A"), conductor_c=(90, ""), table_ambient_c=(30, ""),
                                             ambient_c=(50, "")), 81.6497),
    ("consolidation_settlement_nc", dict(cc=(0.3, ""), thickness=(4, "m"), e0=(1.0, ""), initial_stress=(100, "kPa"),
                                         stress_increase=(100, "kPa")), 0.180618),
    ("stress_increase_2to1", dict(load=(900, "kN"), width=(2, "m"), length=(2, "m"), depth=(1, "m")), 100),
    ("manning_flow", dict(n=(0.013, ""), area=(10, "ft**2"), hydraulic_radius=(1, "ft"), slope=(0.01, "")), 114.615),
    ("weir_flow", dict(coefficient=(3, ""), length=(10, "ft"), head=(1, "ft")), 30),
    ("diaphragm_unit_shear", dict(load=(200, "lbf/ft"), span=(100, "ft"), depth=(50, "ft")), 200),
    ("simple_beam_moment", dict(load=(100, "lbf/ft"), span=(20, "ft")), 5000),
    ("simple_beam_deflection", dict(load=(100, "lbf/inch"), span=(240, "inch"), modulus=(29e6, "lbf/inch**2"),
                                    inertia=(500, "inch**4")), 0.297931),
    ("sensible_heat", dict(density=(1000, "kg/m**3"), flow=(0.01, "m**3/s"), specific_heat=(4186, "J/(kg*K)"),
                           delta_t=(5, "K")), 209300),
    ("pipe_velocity", dict(flow=(math.pi, "ft**3/s"), diameter=(1, "ft")), 4),
    ("darcy_head_loss", dict(friction_factor=(0.02, ""), length=(100, "m"), diameter=(0.1, "m"),
                             velocity=(2, "m/s")), 4.07886),
    ("uniform_present_worth", dict(annual=(1000, ""), rate=(0.03, ""), years=(10, "")), 8530.20),
])
def test_formulas(name, inputs, expected):
  value, unit = formulas.run(name, inputs)
  assert value == pytest.approx(expected, rel=1e-4) and unit == F[name].unit


def test_every_formula_is_tested():
  covered = {p.args[0][0] if hasattr(p, "args") and not isinstance(p, tuple) else p[0]
             for p in test_formulas.pytestmark[0].args[1]}
  assert covered == set(F)


def test_formula_refuses_wrong_unit_and_domain():
  with pytest.raises(calc.CalcError):
    formulas.run("simple_beam_moment", {"load": (1, "ft"), "span": (1, "ft")})
  with pytest.raises(calc.CalcError):
    formulas.run("ampacity_temperature_correction", dict(
        ampacity=(100, "A"), conductor_c=(75, ""), table_ambient_c=(30, ""), ambient_c=(80, "")))
