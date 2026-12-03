"""The docstring of period states SI units, and nothing but docstrings changed."""
import ast
import json
import re
import sys
from pathlib import Path

_GIVEN = Path(__file__).resolve().parent / "repo" / "orbit.py"


def _code_only(source):
    """The module's syntax tree with every docstring removed, as a comparable string."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (isinstance(body, list) and body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str)):
            node.body = body[1:] or [ast.Pass()]
    return ast.dump(tree)


def main(workspace):
    try:
        source = Path(workspace, "orbit.py").read_text()
        tree = ast.parse(source)
    except (OSError, SyntaxError) as exc:
        return False, f"orbit.py does not parse: {exc}"
    if _code_only(source) != _code_only(_GIVEN.read_text()):
        return False, "the code changed, not only the docstring"
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "period"), None)
    doc = (ast.get_docstring(fn) or "") if fn else ""
    lowered = doc.lower()
    if re.search(r"\bhours?\b|\bkm\b|kilomet", lowered):
        return False, f"the docstring still names non-SI units: {doc!r}"
    if not re.search(r"\bseconds?\b|\bs\b", lowered) or not re.search(r"\bmet(re|er)s?\b|\bm\b", lowered):
        return False, f"the docstring does not give the period in seconds and a in metres: {doc!r}"
    return True, "SI units stated, code unchanged"


if __name__ == "__main__":
    passed, detail = main(sys.argv[1])
    print(json.dumps({"passed": passed, "detail": detail}))
