"""Exact arithmetic for the model: a formula in, a number out, nothing else.

E.V. step 4 (approved 2026-12-03): physics with the working shown. The model
says the formula and the numbers going in; THIS does the arithmetic, so the
result he hears is computed rather than recalled. gpt-oss is good at setting a
problem up and unreliable at the multiplication at the end of it.

Safe by construction: the expression is parsed with `ast` and only numbers,
the four operations, powers, brackets and a fixed list of maths functions and
constants are evaluated. No names, attributes, calls or anything else reach
Python. Powers are capped so "9**9**9" is refused instead of eating the box.
"""
from __future__ import annotations

import ast
import math
import operator
import re

MAX_LEN = 300
MAX_EXP = 1000

_FUNCS = {
    "sqrt": math.sqrt, "cbrt": lambda x: math.copysign(abs(x) ** (1 / 3), x),
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan, "atan2": math.atan2,
    "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "radians": math.radians, "degrees": math.degrees,
    "log": math.log, "ln": math.log, "log10": math.log10, "log2": math.log2,
    "exp": math.exp, "abs": abs, "round": round, "floor": math.floor, "ceil": math.ceil,
    "hypot": math.hypot, "min": min, "max": max,
}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau,
           "g": 9.80665,            # standard gravity, m/s^2
           "c": 299_792_458.0}      # speed of light, m/s
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
        ast.Pow: operator.pow}
_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}


class CalcError(ValueError):
    pass


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
            and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UN:
        return _UN[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) > MAX_EXP or (abs(left) > 1e6 and abs(right) > 50):
                raise CalcError("that power is too large")
        return _BIN[type(node.op)](left, right)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCS and not node.keywords):
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])
    raise CalcError(f"not allowed in a formula: {type(node).__name__}")


def evaluate(expression: str) -> float:
    expr = (expression or "").strip()
    if not expr:
        raise CalcError("empty formula")
    if len(expr) > MAX_LEN:
        raise CalcError("formula too long")
    expr = expr.replace("^", "**").replace("×", "*").replace("÷", "/").replace("−", "-")
    expr = re.sub(r"(?<=\d),(?=\d{3}\b)", "", expr)          # 1,000 -> 1000
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise CalcError(f"could not read the formula: {e.msg}") from None
    try:
        value = _eval(tree)
    except CalcError:
        raise
    except (ZeroDivisionError, OverflowError, ValueError, TypeError) as e:
        raise CalcError(str(e) or type(e).__name__) from None
    if isinstance(value, complex):
        raise CalcError("the result is not a real number")
    return value


def tidy(value: float) -> str:
    """Six significant figures, no trailing zeros, no scientific notation for ordinary sizes."""
    if isinstance(value, int) and abs(value) >= 10**15:
        return f"{float(value):.6g}" if abs(value) < 10**308 else f"a {len(str(abs(value)))}-digit number"
    if isinstance(value, int) or (value.is_integer() and abs(value) < 1e15):
        return f"{int(value):,}"
    if value != 0 and (abs(value) >= 1e9 or abs(value) < 1e-4):
        return f"{value:.6g}"
    return f"{value:,.6g}" if abs(value) >= 1000 else f"{value:.6g}"


async def calculate(expression: str = "", **_kw) -> dict:
    try:
        v = evaluate(expression)
    except CalcError as e:
        return {"error": str(e), "expression": expression}
    huge = isinstance(v, int) and abs(v) >= 10**15
    return {"expression": expression, "result": tidy(v) if huge else v, "result_text": tidy(v)}


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="calculate",
        description=("Exact arithmetic for a formula, e.g. '0.5 * 9.81 * 3**2'. Use it for the "
                     "numbers in any physics or maths answer. Supports + - * / ** (or ^), brackets, "
                     "sqrt, sin/cos/tan (radians), radians(), degrees(), log/ln, log10, exp, abs, "
                     "and the constants pi, e, g (9.80665) and c (speed of light)."),
        parameters={"type": "object",
                    "properties": {"expression": {"type": "string",
                                                  "description": "the formula, numbers only"}},
                    "required": ["expression"]},
        risk=Risk.SAFE, handler=calculate, timeout=5))
