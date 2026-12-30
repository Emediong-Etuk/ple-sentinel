"""Deterministic calculation engine: a whitelisted expression evaluator with units.

Nothing here calls a model, `eval`, or the network. Expressions are parsed to an AST and only the node types and
functions listed below are evaluated.
"""

from __future__ import annotations

import ast
import math
import operator
from typing import Any

import pint

ureg = pint.UnitRegistry(autoconvert_offset_to_baseunit=False)
ureg.define("kcmil = 0.5067074790974977 * millimeter ** 2")
Q = ureg.Quantity


class CalcError(ValueError):
  """An expression, a unit or an input that cannot be evaluated."""


BINARY = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv,
}
COMPARE = {
    ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
    ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne,
}
OPS = {"<=": operator.le, "<": operator.lt, ">=": operator.ge, ">": operator.gt}


def _plain(value: Any) -> Any:
  """Returns a dimensionless quantity as a float; other quantities are refused."""
  if isinstance(value, pint.Quantity):
    try:
      return value.to("dimensionless").magnitude
    except pint.PintError as exc:
      raise CalcError(f"expected a dimensionless value, got {value.units}") from exc
  return value


def _math(fn):
  return lambda *args: fn(*(_plain(a) for a in args))


def _sqrt(x):
  return x ** 0.5 if isinstance(x, pint.Quantity) else math.sqrt(x)


FUNCTIONS = {
    "sqrt": _sqrt, "abs": abs, "min": min, "max": max,
    "round": lambda x, n=0: round(x, int(n)),
    "ceil": _math(math.ceil), "floor": _math(math.floor),
    "sin": _math(math.sin), "cos": _math(math.cos), "tan": _math(math.tan),
    "asin": _math(math.asin), "acos": _math(math.acos), "atan": _math(math.atan),
    "exp": _math(math.exp), "ln": _math(math.log), "log10": _math(math.log10),
    "radians": _math(math.radians),
}
CONSTANTS = {"pi": math.pi}


def evaluate(expression: str, names: dict[str, Any]) -> Any:
  """Evaluates `expression` over `names` (numbers, strings or quantities).

  Raises:
    CalcError: On syntax outside the whitelist, an unknown name, or a math or dimension error.
  """
  if not isinstance(expression, str) or not expression.strip() or len(expression) > 2000:
    raise CalcError("the expression is empty or longer than 2000 characters")
  try:
    tree = ast.parse(expression.strip().replace("^", "**"), mode="eval")
  except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
    raise CalcError(f"cannot parse {expression!r}: {exc}") from None

  def walk(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str)):
      return node.value
    if isinstance(node, ast.Name):
      if node.id in names:
        return names[node.id]
      if node.id in CONSTANTS:
        return CONSTANTS[node.id]
      raise CalcError(f"unknown name {node.id!r}; known: {', '.join(sorted(names)[:60])}")
    if isinstance(node, ast.UnaryOp):
      value = walk(node.operand)
      if isinstance(node.op, ast.USub):
        return -value
      if isinstance(node.op, ast.UAdd):
        return value
      if isinstance(node.op, ast.Not):
        return not value
    if isinstance(node, ast.BinOp):
      left, right = walk(node.left), walk(node.right)
      if isinstance(left, str) or isinstance(right, str):
        raise CalcError("arithmetic on text")
      if isinstance(node.op, ast.Pow):
        right = _plain(right)
        if abs(right) > 64:
          raise CalcError("exponent too large")
        return left ** (float(right) if not isinstance(left, pint.Quantity) else right) \
            if not isinstance(left, int) else float(left) ** right
      if type(node.op) in BINARY:
        return BINARY[type(node.op)](left, right)
    if isinstance(node, ast.BoolOp):
      if isinstance(node.op, ast.And):
        return all(walk(v) for v in node.values)
      return any(walk(v) for v in node.values)
    if isinstance(node, ast.Compare):
      left = walk(node.left)
      for op, right_node in zip(node.ops, node.comparators):
        right = walk(right_node)
        if type(op) not in COMPARE:
          raise CalcError("unsupported comparison")
        if not COMPARE[type(op)](left, right):
          return False
        left = right
      return True
    if isinstance(node, ast.IfExp):
      return walk(node.body) if walk(node.test) else walk(node.orelse)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id in FUNCTIONS and not node.keywords):
      return FUNCTIONS[node.func.id](*(walk(a) for a in node.args))
    raise CalcError(f"{type(node).__name__} is not allowed in an expression")

  try:
    result = walk(tree.body)
  except CalcError:
    raise
  except pint.PintError as exc:
    raise CalcError(f"units do not agree: {exc}") from None
  except (ArithmeticError, ValueError, TypeError, AttributeError, RecursionError) as exc:
    raise CalcError(f"{type(exc).__name__}: {exc}") from None
  if isinstance(result, complex) or (isinstance(result, float) and not math.isfinite(result)):
    raise CalcError("the result is not a finite real number")
  return result


def number(value: Any) -> float:
  """Reads a finite number; booleans and text that is not a number are refused."""
  if isinstance(value, bool) or value is None:
    raise CalcError(f"{value!r} is not a number")
  try:
    out = float(str(value).replace(",", "").strip())
  except ValueError:
    raise CalcError(f"{value!r} is not a number") from None
  if not math.isfinite(out):
    raise CalcError(f"{value!r} is not finite")
  return out


def quantity(value: Any, unit: str | None) -> pint.Quantity:
  """Builds a quantity; an empty unit is dimensionless."""
  unit = (unit or "").strip()
  if len(unit) > 80:
    raise CalcError("the unit is too long")
  try:
    return Q(number(value), ureg.parse_units("percent" if unit == "%" else unit))
  except CalcError:
    raise
  except Exception as exc:  # pint raises several unrelated types on a bad unit string
    raise CalcError(f"unknown unit {unit!r}: {exc}") from None


def convert(value: Any, unit: str, to: str) -> float:
  """Converts `value` from `unit` to `to`."""
  try:
    return float(quantity(value, unit).to(quantity(1, to).units).magnitude)
  except pint.PintError as exc:
    raise CalcError(f"cannot convert {unit!r} to {to!r}: {exc}") from None


def compare(actual: float, op: str, limit: float, tolerance: float = 0.0) -> bool:
  """Compares with an explicit absolute tolerance in the limit's own unit."""
  if op == "==":
    return abs(actual - limit) <= max(tolerance, 1e-9 * max(abs(actual), abs(limit)))
  if op not in OPS:
    raise CalcError(f"unknown comparison {op!r}; use <=, <, >=, > or ==")
  slack = tolerance if op in ("<=", "<") else -tolerance
  return bool(OPS[op](actual, limit + slack))
