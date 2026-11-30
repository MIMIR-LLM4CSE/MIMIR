"""MCP Symbolic Math Server: SymPy simplification, calculus, equation solving, matrices, series."""

import ast

from mcp.server.fastmcp import FastMCP
from ...shared.responses import err, ok
from ...shared.capabilities import tool_caps
from .latex_display import sympy_latex

mcp = FastMCP(
    "SymbolicMathServer",
    debug=False,
    log_level="ERROR",
)


_SYMBOLIC_OPS = (
    "simplify", "expand", "factor", "differentiate", "integrate",
    "solve_equation", "compute_limit", "series_expansion",
    "create_matrix", "matrix_determinant", "solve_system",
)


# The syntax an expression may use: arithmetic, comparisons, names and calls. SymPy's
# parser evaluates the text as Python, so anything else (attributes, subscripts,
# lambdas, comprehensions, strings) could reach any object in the process.
_EXPR_NODES = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.Compare, ast.Call, ast.Name, ast.Load,
    ast.Constant, ast.Tuple, ast.List,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.BitXor,
    ast.UAdd, ast.USub,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
)

# Callables of SymPy that are plain functions rather than expression classes.
_PLAIN_FUNCTIONS = frozenset({"sqrt", "root", "cbrt", "real_root"})


def _callable(sp, name: str) -> bool:
    """Whether *name* is a mathematical function or expression class of SymPy."""
    if name.startswith("_"):
        return False
    obj = getattr(sp, name, None)
    if isinstance(obj, type) and issubclass(obj, sp.Basic):
        return True
    return name in _PLAIN_FUNCTIONS


def _expr(sp, text: str):
    """*text* as a SymPy expression, once its syntax is shown to be mathematics alone."""
    try:
        tree = ast.parse(str(text).replace("^", "**").strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"not an expression: {text!r}") from exc
    for node in ast.walk(tree):
        if not isinstance(node, _EXPR_NODES):
            raise ValueError(f"{type(node).__name__} is not allowed in an expression")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float, complex)):
            raise ValueError("only numbers may be written as constants")
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise ValueError(f"the name {node.id!r} is not allowed")
        if isinstance(node, ast.Call):
            if node.keywords or not (isinstance(node.func, ast.Name)
                                     and _callable(sp, node.func.id)):
                raise ValueError("only SymPy's mathematical functions may be called")
    return sp.sympify(text)


def _equation_to_expr(sp, equation: str):
    """Parse 'expr1 = expr2' (or a bare expression) into a single SymPy expr = 0."""
    if "=" in equation:
        parts = equation.split("=")
        if len(parts) == 2:
            return _expr(sp, parts[0]) - _expr(sp, parts[1])
    return _expr(sp, equation)


def _parse_matrix(sp, matrix_str: str):
    """Parse '[[a, b], [c, d]]' into a SymPy Matrix and its (rows, cols).

    Each cell is read by ``_expr`` so numeric ('1', '2.5') and symbolic ('x')
    entries are both supported, returning a proper ``Expr``-valued matrix.
    """
    s = matrix_str.strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1].strip()  # drop the outer brackets, leaving '[a, b], [c, d]'
    rows = []
    for part in s.split("]"):
        part = part.strip().lstrip(",").strip()
        if part.startswith("["):
            part = part[1:].strip()
        if not part:
            continue
        entries = [e.strip() for e in part.split(",") if e.strip()]
        rows.append([_expr(sp, e) for e in entries])
    n_rows = len(rows)
    n_cols = len(rows[0]) if rows else 0
    return sp.Matrix(rows), n_rows, n_cols


@mcp.tool(**tool_caps(kind="symbolic", label="Symbolic {op}"))
def symbolic(
    op: str,
    expression: str = "",
    variable: str = "x",
    point: str = "0",
    n: int = 6,
    equation: str = "",
    matrix_str: str = "",
    equations: list | None = None,
    variables: list | None = None,
) -> dict:
    """Apply a single symbolic-mathematics (SymPy) operation, selected by ``op``.

    Operations (set ``op`` to one of these):
      simplify          -> simplify `expression`               -> {result, input}
      expand            -> expand products/powers in `expression`
      factor            -> factor `expression` into irreducibles
      differentiate     -> d/d`variable` of `expression`       -> {result, variable}
      integrate         -> indefinite integral of `expression` wrt `variable`
      solve_equation    -> solve `equation` (=0) for `variable` -> {result: [solutions]}
      compute_limit     -> limit of `expression` as `variable` -> `point` ('inf'/'-inf' allowed)
      series_expansion  -> series of `expression` around `point`, `n` terms
      create_matrix     -> build matrix from `matrix_str` '[[x,1],[0,x]]' -> {result, size}
      matrix_determinant-> determinant of `matrix_str`
      solve_system      -> solve `equations` (list) for `variables` (list)

    Args:
        op:         The operation to perform (see list above).
        expression: The symbolic expression for most ops, e.g. 'sin(x)**2 + cos(x)**2'.
        variable:   Variable to act on (default 'x').
        point:      Point for compute_limit / series_expansion ('inf', '-inf', or a number).
        n:          Number of series terms (series_expansion, default 6).
        equation:   Single equation for solve_equation, e.g. 'x**2 - 4' or 'x**2 = 4'.
        matrix_str: Matrix literal for create_matrix / matrix_determinant.
        equations:  List of equation strings for solve_system.
        variables:  List of variable names for solve_system.
    """
    try:
        import sympy as sp

        def tex(obj) -> str:
            return sp.latex(obj)

        def done(fields: dict, build) -> dict:
            # Display copy for the chat, which renders the calculation as an equation.
            latex = sympy_latex(build)
            if latex:
                fields["latex"] = latex
            return ok(fields)

        def equation_tex(eq: str) -> str:
            if "=" in eq and len(eq.split("=")) == 2:
                lhs, rhs = eq.split("=")
                return f"{tex(_expr(sp, lhs))} = {tex(_expr(sp, rhs))}"
            return f"{tex(_expr(sp, eq))} = 0"

        if op in ("simplify", "expand", "factor"):
            expr = _expr(sp, expression)
            value = {"simplify": sp.simplify, "expand": sp.expand, "factor": sp.factor}[op](expr)
            r = str(value)
            key = {"simplify": "simplified", "expand": "expanded", "factor": "factored"}[op]
            return done({"result": r, "input": expression, key: r},
                        lambda: f"{tex(expr)} = {tex(value)}")
        if op == "differentiate":
            expr, x = _expr(sp, expression), sp.Symbol(variable)
            value = sp.diff(expr, x)
            r = str(value)
            return done({"result": r, "input": expression, "variable": variable, "derivative": r},
                        lambda: rf"\frac{{d}}{{d{tex(x)}}}\left({tex(expr)}\right) = {tex(value)}")
        if op == "integrate":
            expr, x = _expr(sp, expression), sp.Symbol(variable)
            value = sp.integrate(expr, x)
            r = str(value)
            return done({"result": r, "input": expression, "variable": variable, "integral": r},
                        lambda: f"{tex(sp.Integral(expr, x))} = {tex(value)} + C")
        if op == "solve_equation":
            x = sp.Symbol(variable)
            sols = sp.solve(_equation_to_expr(sp, equation), x)
            roots = [str(s) for s in sols]

            def build() -> str:
                if not sols:
                    found = r"\text{no solution}"
                else:
                    found = r",\quad ".join(f"{tex(x)} = {tex(v)}" for v in sols)
                return rf"{equation_tex(equation)} \;\Longrightarrow\; {found}"
            return done({"result": roots, "equation": equation, "variable": variable, "solutions": roots},
                        build)
        if op == "compute_limit":
            x = sp.Symbol(variable)
            expr = _expr(sp, expression)
            if point in ("inf", "infinity"):
                pt = sp.oo
            elif point in ("-inf", "-infinity"):
                pt = -sp.oo
            else:
                pt = float(point)
            limit_val = sp.limit(expr, x, pt)
            r = str(limit_val)
            # The typed point, not its float: a limit at 0 reads "x → 0", not "x → 0.0".
            shown_pt = pt if pt in (sp.oo, -sp.oo) else sp.nsimplify(point)
            return done({"result": r, "expression": expression, "variable": variable,
                         "point": str(point), "limit": r},
                        lambda: f"{tex(sp.Limit(expr, x, shown_pt))} = {tex(limit_val)}")
        if op == "series_expansion":
            x = sp.Symbol(variable)
            expr = _expr(sp, expression)
            pt = sp.oo if point in ("inf", "infinity") else (
                -sp.oo if point in ("-inf", "-infinity") else float(point))
            value = sp.series(expr, x, pt, n)
            r = str(value)
            return done({"result": r, "expression": expression, "variable": variable,
                         "point": str(point), "n": n, "series": r},
                        lambda: f"{tex(expr)} = {tex(value)}")
        if op == "create_matrix":
            sym_matrix, n_rows, n_cols = _parse_matrix(sp, matrix_str)
            r = str(sym_matrix)
            return done({"result": r, "matrix_str": matrix_str,
                         "size": f"{n_rows}x{n_cols}", "matrix": r},
                        lambda: tex(sym_matrix))
        if op == "matrix_determinant":
            sym_matrix, _, _ = _parse_matrix(sp, matrix_str)
            det_val = sym_matrix.det()
            det = str(det_val)
            return done({"result": det, "matrix_str": matrix_str, "determinant": det},
                        lambda: rf"\det {tex(sym_matrix)} = {tex(det_val)}")
        if op == "solve_system":
            sym_vars = [sp.Symbol(v) for v in (variables or [])]
            exprs = [_equation_to_expr(sp, eq) for eq in (equations or [])]
            value = sp.solve(exprs, sym_vars)
            r = str(value)

            def build() -> str:
                system = r" \\ ".join(equation_tex(eq) for eq in (equations or []))
                if isinstance(value, dict):
                    found = r",\quad ".join(f"{tex(k)} = {tex(v)}" for k, v in value.items())
                elif not value:
                    found = r"\text{no solution}"
                elif all(isinstance(t, tuple) for t in value):
                    names = ", ".join(tex(v) for v in sym_vars)
                    found = r",\quad ".join(
                        rf"\left({names}\right) = \left({', '.join(tex(c) for c in t)}\right)"
                        for t in value)
                else:
                    found = tex(value)
                return rf"\begin{{cases}} {system} \end{{cases}} \;\Longrightarrow\; {found}"
            return done({"result": r, "equations": equations, "variables": variables, "solutions": r},
                        build)
        return err(
            f"Unknown symbolic op '{op}'.",
            hint=f"Use one of: {', '.join(_SYMBOLIC_OPS)}.",
        )
    except Exception as e:
        return err(
            f"Could not perform symbolic op '{op}': {e}",
            hint="Ensure the expression/matrix uses valid SymPy syntax.",
        )


@mcp.prompt()
def explain_symbolic_operation(operation: str) -> str:
    """Explain a symbolic mathematical operation."""
    return f"Explain the symbolic math operation: {operation}"


if __name__ == "__main__":
    mcp.run()
