"""What the engine and the harness tell the user of: facts, worded by each frontend.

A notice carries an id and its fields, never a sentence. The vocabulary is
``protocol.notices.NOTICES``; the terminal words it in ``ui/cli/notices`` and the VS Code
extension in ``webview/src/notices.ts``.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from mimir.client.protocol.notices import NOTICES, notice
from mimir.client.ui.cli.notices import _WORDS, words

ROOT = Path(__file__).resolve().parents[1]
WEBVIEW_NOTICES = ROOT / "vscode-extension" / "webview" / "src" / "notices.ts"


def _emitted() -> set[tuple[str, str]]:
    """Every ``notice("<id>", ...)`` written in MIMIR's Python, as (file, id)."""
    found = set()
    for path in [*(ROOT / "client").rglob("*.py"), *(ROOT / "servers").rglob("*.py")]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "notice"
                    and node.args and isinstance(node.args[0], ast.Constant)):
                found.add((str(path.relative_to(ROOT)), node.args[0].value))
    return found


def test_every_notice_emitted_is_of_the_vocabulary():
    unknown = sorted((f, n) for f, n in _emitted() if n not in NOTICES)
    assert unknown == []
    assert {n for _, n in _emitted()} == set(NOTICES)


def test_no_status_line_is_worded_for_a_screen_any_more():
    """The engine says what happened; the frontends say it."""
    pattern = re.compile(r"""["']type["']\s*:\s*["'](status)["']""")
    hits = [str(p.relative_to(ROOT)) for p in (ROOT / "client").rglob("*.py")
            if pattern.search(p.read_text(encoding="utf-8"))]
    assert hits == []


def test_the_terminal_words_every_notice():
    assert set(_WORDS) == set(NOTICES)
    listed = {"rows", "uris", "files", "runs", "reminders", "outstanding"}
    for name, fields in NOTICES.items():
        lines = words(notice(name, **{f: ["x"] if f in listed else 1 for f in fields}))
        assert lines and not lines[0].startswith("ⓘ " + name + ":"), name
    # Fields of another shape are said by their values, never a crash.
    assert words(notice("interrupted", summary="s", rows=3))[0].startswith("ⓘ interrupted:")


def test_the_terminal_keeps_its_sentences():
    assert words(notice("blocked", tool="bash_run", mode="plan", why="tool")) == [
        "  ⚠ Blocked 'bash_run' in plan mode"]
    assert words(notice("interrupted", summary="1 file edited", rows=["a.c"])) == [
        "  ⚠ Query ended early — state left behind: 1 file edited", "    · a.c"]
    assert words(notice("context", kind="compact", before=12000, after=3000, summarised=True)) == [
        "  ⚡ Context: 12,000 → 3,000 after the summary."]
    assert words({"type": "notice", "notice": "newer", "x": 1}) == ["ⓘ newer: x=1"]


def test_a_refused_or_blocked_call_says_what_it_was():
    assert words(notice("blocked", tool="bash_run", mode="plan", why="exec",
                        detail="ssh login1 nvidia-smi")) == [
        "  ⚠ Blocked exec command in plan mode: bash_run — ssh login1 nvidia-smi"]
    assert words(notice("call_refused", tool="proxy_manage", why="unknown_args",
                        args=["python_executable"], detail="update")) == [
        "  ⛔ Not running proxy_manage: it has no parameter python_executable (update)"]
    assert words(notice("verdict_scope", scope="build", why="not_completed", named="ssh x",
                        outstanding=[]))[0].endswith("which did not complete — no run credited.")


def test_the_extension_words_every_notice():
    text = WEBVIEW_NOTICES.read_text(encoding="utf-8")
    table = text[text.index("const WORDING"):text.index("/** The ids worded here")]
    keys = set(re.findall(r"^\s{2}(\w+):", table, re.M))
    assert keys == set(NOTICES)


def test_a_notice_drops_what_it_does_not_know():
    assert notice("output_truncated", step=None) == {"type": "notice", "notice": "output_truncated"}
