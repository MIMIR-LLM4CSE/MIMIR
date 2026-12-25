from mimir.servers.hpc import host_probe
from mimir.servers.workspace import bash_exec
from mimir.servers.workspace import bash_validation
import contextlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
import urllib.error
from pathlib import Path
import sys

SERVERS_DIR = Path(__file__).resolve().parents[1] / "servers"
_SHARED_DIR = SERVERS_DIR.parent / "shared"

# Ahead of the first ``import mimir``, and ahead of any installed copy of the package:
# that import binds the package to whichever ``mimir`` is found first, and every later
# ``mimir.*`` resolves through it. Found by the current directory, that is the working
# tree when the suite runs from the repo root and site-packages when it runs from
# anywhere else — so the file would check one build while importing another. Anchored at
# this file, it is always the tree this test belongs to.

from mimir.shared.shell import vocabulary as _shell_vocabulary
from mimir.tests.support.modules import load


# Mapping from logical module name to (subdirectory, filename).
_MODULE_PATHS: dict[str, tuple[str, str]] = {
    "responses":              ("shared",      "responses.py"),
    "text_tools":             ("agent_state",  "text_tools.py"),
    "server_bash":            ("workspace",    "server_bash.py"),
    "server_datetime":        ("utilities",    "server_datetime.py"),
    "server_files":           ("workspace",    "server_files.py"),
    "server_math":            ("utilities",    "server_math.py"),
    "server_platform":        ("hpc",          "server_platform.py"),
    "server_env":             ("hpc",          "server_env.py"),
    "server_search":          ("workspace",    "server_search.py"),
    "server_strings":         ("utilities",    "server_strings.py"),
    "server_symbolic_math":   ("utilities",    "server_symbolic_math.py"),
    "server_system":          ("external",     "server_system.py"),
    "server_web":             ("external",     "server_web.py"),
    "server_todo":            ("agent_state",  "server_todo.py"),
}


def _load_server_module(module_name: str):
    if module_name in _MODULE_PATHS:
        subdir, filename = _MODULE_PATHS[module_name]
        module_path = (_SHARED_DIR if subdir == "shared" else SERVERS_DIR / subdir) / filename
    else:
        module_path = SERVERS_DIR / f"{module_name}.py"
    return load(module_path)


shared_responses = _load_server_module("responses")
server_bash = _load_server_module("server_bash")
server_datetime = _load_server_module("server_datetime")
server_files = _load_server_module("server_files")
server_math = _load_server_module("server_math")
server_platform = _load_server_module("server_platform")
server_env = _load_server_module("server_env")
server_search = _load_server_module("server_search")
server_strings = _load_server_module("server_strings")
server_symbolic_math = _load_server_module("server_symbolic_math")
server_system = _load_server_module("server_system")

try:
    import sympy as _sympy  # noqa: F401
    _HAS_SYMPY = True
except Exception:
    _HAS_SYMPY = False
server_web = _load_server_module("server_web")
server_todo = _load_server_module("server_todo")


class SharedResponsesTests(unittest.TestCase):
    def test_ok_response_shape(self) -> None:
        payload = shared_responses.ok({"value": 3})
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["value"], 3)

    def test_err_response_shape(self) -> None:
        payload = shared_responses.err("boom", hint="retry", code=12)
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["error"], "boom")
        self.assertEqual(payload["hint"], "retry")
        self.assertEqual(payload["code"], 12)

    def test_ok_supports_kwargs(self) -> None:
        payload = shared_responses.ok(result=7, count=1)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["result"], 7)
        self.assertEqual(payload["count"], 1)

    def test_reserved_keys_cannot_override_protocol(self) -> None:
        payload_ok = shared_responses.ok({"status": "error", "error": "x", "value": 3})
        self.assertEqual(payload_ok["status"], "ok")
        self.assertEqual(payload_ok["value"], 3)
        self.assertNotIn("error", payload_ok)

        payload_err = shared_responses.err("boom", status="ok", error="x", hint="h", value=4)
        self.assertEqual(payload_err["status"], "error")
        self.assertEqual(payload_err["error"], "boom")
        self.assertEqual(payload_err["hint"], "h")
        self.assertEqual(payload_err["value"], 4)

    def test_err_adds_auto_hint_when_missing(self) -> None:
        payload = shared_responses.err("File not found: demo.txt")
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["error"], "File not found: demo.txt")
        self.assertIn("Check the path/name", payload["hint"])

    def test_err_normalizes_whitespace(self) -> None:
        payload = shared_responses.err("  Invalid   syntax   in input  ")
        self.assertEqual(payload["error"], "Invalid syntax in input")


def _body_full(page: str) -> str:
    """The whole readable text of *page*, with no ceiling — what a resume walks."""
    body, _note = server_web._readable_body(page, "text/html", raw=False)
    return body


class ReservedHintKeyTests(unittest.TestCase):
    """``hint`` belongs to error payloads: ``ok()`` drops it, so a static check keeps
    success payloads from using it.
    """

    def _server_files(self):
        root = Path(server_web.__file__).resolve().parents[1]
        return sorted(root.rglob("*.py"))

    def test_no_success_payload_carries_a_hint(self) -> None:
        import ast

        offenders: list[str] = []
        for path in self._server_files():
            tree = ast.parse(path.read_text(), filename=str(path))
            for func in [n for n in ast.walk(tree)
                         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                # Names that reach ok(...) somewhere in this function.
                to_ok = {
                    a.args[0].id
                    for a in ast.walk(func)
                    if isinstance(a, ast.Call)
                    and isinstance(a.func, ast.Name) and a.func.id == "ok"
                    and a.args and isinstance(a.args[0], ast.Name)
                }
                for node in ast.walk(func):
                    # payload["hint"] = ... on a dict that is later passed to ok()
                    if isinstance(node, ast.Assign):
                        for tgt in node.targets:
                            if (isinstance(tgt, ast.Subscript)
                                    and isinstance(tgt.value, ast.Name)
                                    and tgt.value.id in to_ok
                                    and isinstance(tgt.slice, ast.Constant)
                                    and tgt.slice.value == "hint"):
                                offenders.append(
                                    f"{path.name}:{node.lineno} {tgt.value.id}['hint']")
                    # ok({..., "hint": ...}) written inline
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                            and node.func.id == "ok" and node.args
                            and isinstance(node.args[0], ast.Dict)):
                        for key in node.args[0].keys:
                            if isinstance(key, ast.Constant) and key.value == "hint":
                                offenders.append(f"{path.name}:{node.lineno} ok({{'hint'}})")
        self.assertEqual(offenders, [], "use 'note'; ok() drops 'hint': " + repr(offenders))

    def test_the_check_would_catch_a_regression(self) -> None:
        """The check is worth only what it detects — so prove it detects."""
        import ast

        tree = ast.parse("def f():\n    p = {}\n    p['hint'] = 'x'\n    return ok(p)\n")
        func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef))
        to_ok = {a.args[0].id for a in ast.walk(func)
                 if isinstance(a, ast.Call) and isinstance(a.func, ast.Name)
                 and a.func.id == "ok" and a.args and isinstance(a.args[0], ast.Name)}
        self.assertEqual(to_ok, {"p"})


class RepresentativeServerContractTests(unittest.TestCase):
    def test_system_get_env_var_invalid_is_structured_error(self) -> None:
        payload = server_system.system("env", name="NOT_ALLOWED")
        self.assertEqual(payload["status"], "error")
        self.assertIn("allowed variable list", payload["error"])

    def test_system_info_ok(self) -> None:
        payload = server_system.system("info")
        self.assertEqual(payload["status"], "ok")
        self.assertIn("os", payload)

    def test_system_unknown_op_is_structured_error(self) -> None:
        payload = server_system.system("nope")
        self.assertEqual(payload["status"], "error")
        self.assertIn("Unknown system op", payload["error"])

    def test_search_outside_root_is_structured_error(self) -> None:
        payload = server_search.list_directory("../../../etc")
        self.assertEqual(payload["status"], "error")

    def test_files_list_files_empty_path_is_treated_as_root(self) -> None:
        payload = server_files.list_files("")
        self.assertEqual(payload["status"], "ok")
        self.assertIn("entries", payload)

    def test_a_large_directory_is_listed_in_part_with_its_total(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory(dir=server_search.SEARCH_ROOT) as d:
            for i in range(server_search.LIST_DIRECTORY_MAX + 7):
                open(os.path.join(d, f"f{i:04d}"), "w").close()
            payload = server_search.list_directory(os.path.relpath(d, server_search.SEARCH_ROOT))
        self.assertEqual(len(payload["entries"]), server_search.LIST_DIRECTORY_MAX)
        self.assertEqual(payload["count"], server_search.LIST_DIRECTORY_MAX + 7)
        self.assertTrue(payload["truncated"])

    def test_search_list_directory_empty_path_is_treated_as_root(self) -> None:
        payload = server_search.list_directory("")
        self.assertEqual(payload["status"], "ok")
        self.assertIn("entries", payload)

    def test_search_tree_summary_workspace_basename_collapses_to_root(self) -> None:
        root_base = Path(server_search.SEARCH_ROOT).name
        payload = server_search.tree_summary(path=root_base, max_depth=1, max_entries=20, use_cache=False)
        self.assertEqual(payload["status"], "ok")
        self.assertIn("tree", payload)

    def test_search_text_finds_a_line_with_each_engine(self) -> None:
        # `grep -rn` over a large tree on a parallel filesystem hits the shell's 60 s
        # timeout. Each engine answers the same way, path:line: text.
        with tempfile.TemporaryDirectory(dir=server_search.SEARCH_ROOT) as d:
            with open(os.path.join(d, "common.h"), "w") as fh:
                fh.write("// x\n#define NUM_SMX 80\n")
            with open(os.path.join(d, "blob.bin"), "wb") as fh:
                fh.write(b"\0NUM_SMX")
            subprocess.run(["git", "init", "-q", d], check=True)
            subprocess.run(["git", "-C", d, "add", "common.h"], check=True)
            want = f"{os.path.realpath(d)}/common.h:2: #define NUM_SMX 80"
            for engine, patches in (("ripgrep", {}), ("git grep", {"_rg_argv": None}),
                                    ("walk", {"_rg_argv": None, "_git_grep_argv": None})):
                with self.subTest(engine=engine), contextlib.ExitStack() as stack:
                    for name in patches:
                        stack.enter_context(mock.patch.object(server_search, name, return_value=None))
                    if engine == "ripgrep" and not shutil.which("rg"):
                        continue
                    payload = server_search.search_text("NUM_SMX [0-9]+", path=d)
                    self.assertEqual(payload["status"], "ok", payload)
                    self.assertEqual(payload["engine"], engine)
                    self.assertEqual([os.path.realpath(m.split(":")[0]) + ":" + m.split(":", 1)[1]
                                      for m in payload["matches"]], [want])
            bad = server_search.search_text("(", path=d)
            self.assertEqual(bad["status"], "error")
            self.assertIn("fixed=True", bad["hint"])
            self.assertEqual(len(server_search.search_text("(", path=d, fixed=True)["matches"]), 0)

    def test_web_parse_json_returns_structured_data(self) -> None:
        payload = server_web.parse_json('{"a": 1, "b": [2, 3]}')
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["data"]["b"], [2, 3])

    def test_web_json_extract_returns_structured_value(self) -> None:
        payload = server_web.json_extract('{"results": [{"title": "x"}]}', "results.0.title")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["value"], "x")

    # ── what a fetch hands back to the model ───────────────────────────────────
    # A fetch is sized against the context window it has to share, not only
    # against the socket. Two 512 KB bodies — a wiki page and a paper — ended
    # session ``7d322a3b`` by themselves, neither call doing anything unusual.

    _PAGE = (
        '<!doctype html><html><head><title>T</title>'
        '<style>.x{color:red}</style><script>var a="lots of javascript";</script>'
        '</head><body><div class="mw-body"><h1>Absorbing boundary condition</h1>'
        '<p>In numerical analysis, an <b>absorbing</b> boundary condition is used.</p>'
        "<p>Mur's condition is first order.</p></div></body></html>"
    )

    def test_web_html_comes_back_as_text_not_markup(self) -> None:
        body, note = server_web._readable_body(self._PAGE, "text/html", raw=False)
        self.assertTrue(note["extracted_text"])
        self.assertIn("Absorbing boundary condition", body)
        self.assertNotIn("javascript", body)   # script dropped
        self.assertNotIn("color:red", body)    # style dropped
        self.assertLess(len(body), len(self._PAGE) // 2)

    def test_web_headings_survive_as_named_regions(self) -> None:
        """h1..h6 are marked in Markdown, which a model reads without being told: a bare
        newline would leave a long document as one wall of prose."""
        page = ("<html><body><h1>Titre</h1><p>intro</p>"
                "<h2>R\u00e9sum\u00e9</h2><p>corps</p>"
                "<h3>Mots cl\u00e9s</h3><p>ondes</p></body></html>")
        body, _note = server_web._readable_body(page, "text/html", raw=False)
        lines = body.splitlines()
        self.assertIn("# Titre", lines)
        self.assertIn("## R\u00e9sum\u00e9", lines)
        self.assertIn("### Mots cl\u00e9s", lines)
        self.assertIn("corps", lines)          # the body text is still there
        self.assertNotIn("# corps", body)      # and is not swallowed by the heading

    def test_web_an_empty_heading_leaves_no_bare_marker(self) -> None:
        body, _note = server_web._readable_body(
            "<html><body><h2></h2><p>texte</p></body></html>", "text/html", raw=False)
        self.assertEqual(body, "texte")

    def test_web_raw_returns_the_markup_untouched(self) -> None:
        body, note = server_web._readable_body(self._PAGE, "text/html", raw=True)
        self.assertEqual(body, self._PAGE)
        self.assertEqual(note, {})

    def test_web_long_document_is_cut_and_says_so(self) -> None:
        # _read_body, not _readable_body: the ceiling is the last step of the
        # pipeline, after targeting. See _fit_body.
        big = "<html><body>" + ("<p>word word word</p>" * 40_000) + "</body></html>"
        body, note = server_web._read_body(big, "text/html", False, "", 0)
        self.assertLessEqual(len(body), server_web._MAX_TEXT_CHARS)
        self.assertTrue(note["truncated"])
        self.assertGreater(note["full_chars"], len(body))
        # body_note, not hint: responses.ok() strips `hint` from success payloads,
        # so guidance written under that key never reaches the model. And it names a
        # parameter the tool actually has — advice a caller cannot act on costs them
        # a step to discover it was empty.
        self.assertIn("offset=<next_offset>", note["body_note"])
        self.assertIn("contains=", note["body_note"])

    def test_web_a_page_with_no_text_falls_back_to_its_own_metadata(self) -> None:
        """A page whose read stops inside a huge inline style falls back to its ``<head>``
        metadata, not its markup.
        """
        page = ('<!doctype html><html><head><title>Catalogue Record 4471</title>'
                '<meta name="description" content="A record held by the registry.">'
                '<style>' + ".x{color:red}" * 2000 + '</style></head><body>')
        body, note = server_web._readable_body(page, "text/html", raw=False)
        self.assertFalse(note["extracted_text"])
        self.assertTrue(note["from_metadata"])
        self.assertIn("Catalogue Record 4471", body)
        self.assertIn("held by the registry", body)
        self.assertNotIn("color:red", body)
        self.assertLess(len(body), 500)

    def test_web_a_script_shell_keeps_the_data_it_carries(self) -> None:
        """The content of a shell page is its embedded JSON, not its markup.

        Answering such a page with `<head>` metadata alone would drop the one part of
        it that held the answer — the opposite mistake to shipping 128 KB of CSS.
        """
        record = '{"title": "Catalogue Record 4471", "abstract": "Held by the registry."}'
        shell = ('<!doctype html><html><head><title>Loading</title>'
                 '<script type="application/ld+json">' + record + '</script>'
                 '<script>var analytics=' + '{"k":1};' * 2000 + '</script>'
                 '</head><body><div id="app"></div></body></html>')
        body, note = server_web._readable_body(shell, "text/html", raw=False)
        self.assertTrue(note["embedded_data"])
        self.assertIn("Held by the registry", body)    # the record survived
        self.assertNotIn("analytics", body)            # the untyped script did not
        self.assertLessEqual(len(body), server_web._MARKUP_FALLBACK_CHARS)

    def test_web_embedded_data_keeps_the_biggest_block_whole(self) -> None:
        """Largest first, because on a shell the big blob is the content and the
        small ones are config — and half a JSON document cannot be parsed."""
        big = '{"a": "' + "x" * 3000 + '"}'
        small = '{"cfg": 1}'
        page = ('<script type="application/json" id="cfg">' + small + '</script>'
                '<script type="application/json" id="data">' + big + '</script>')
        # A budget with room for the big block and nothing after it.
        out = server_web._embedded_data(page, 3020)
        self.assertIn("x" * 3000, out)     # whole, not clipped
        self.assertNotIn('"cfg": 1', out)  # no room left, so absent rather than cut

    def test_web_a_page_with_neither_text_nor_metadata_returns_a_sample(self) -> None:
        """Nothing to summarise, so the markup is only good for showing what it is —
        which costs a sample, not a window."""
        shell = "<html><body><script>" + "var x=1;" * 20_000 + "</script></body></html>"
        body, note = server_web._readable_body(shell, "text/html", raw=False)
        self.assertTrue(note["markup_only"])
        self.assertLessEqual(len(body), server_web._MARKUP_FALLBACK_CHARS)
        self.assertIn("raw=True", note["body_note"])

    def test_web_the_no_prose_fallback_costs_far_less_than_the_text_ceiling(self) -> None:
        """The property the 34k-token fetch violated: a document proven to hold no
        prose must not be allowed to spend what a document full of it may."""
        self.assertLess(server_web._MARKUP_FALLBACK_CHARS,
                        server_web._MAX_TEXT_CHARS // 8)

    def test_web_raw_still_bypasses_every_fallback(self) -> None:
        shell = "<html><body><script>var x=1;</script></body></html>"
        self.assertEqual(server_web._readable_body(shell, "text/html", raw=True),
                         (shell, {}))

    def test_web_a_failed_request_body_is_capped_like_everything_else(self) -> None:
        """A failed request's body is extracted and capped like any other: it is a diagnosis,
        not content.
        """
        class _Err(urllib.error.HTTPError):
            def __init__(self) -> None:
                page = ("<html><body><h1>Access Denied</h1>"
                        + "<p>padding padding padding</p>" * 5000 + "</body></html>")
                super().__init__("http://x", 403, "Forbidden",
                                 {"Content-Type": "text/html"},
                                 io.BytesIO(page.encode()))

        body, note = server_web._error_body(_Err())
        self.assertLessEqual(len(body), server_web._ERROR_BODY_CHARS)
        self.assertTrue(note["body_truncated"])
        self.assertIn("Access Denied", body)   # the one useful sentence survives
        self.assertNotIn("<p>", body)          # markup did not

    def test_web_a_short_error_body_is_left_whole(self) -> None:
        class _Err(urllib.error.HTTPError):
            def __init__(self) -> None:
                super().__init__("http://x", 429, "Too Many Requests",
                                 {"Content-Type": "application/json"},
                                 io.BytesIO(b'{"error":"rate limited"}'))

        body, note = server_web._error_body(_Err())
        self.assertEqual(body, '{"error":"rate limited"}')
        self.assertEqual(note, {})

    def test_web_an_error_costs_far_less_than_a_successful_fetch(self) -> None:
        """Nothing downstream uses an error body, so it may not spend what a page
        full of prose may."""
        self.assertLess(server_web._ERROR_BODY_CHARS,
                        server_web._MARKUP_FALLBACK_CHARS)
        self.assertLess(server_web._ERROR_BODY_READ, server_web._MAX_BYTES)

    def test_web_success_notes_never_use_the_reserved_hint_key(self) -> None:
        """`hint` belongs to error payloads: responses.ok() strips it, so a note written
        under that key is addressed to a model that never receives it."""
        import ast
        tree = ast.parse(Path(server_web.__file__).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
                self.assertNotEqual(getattr(node.slice, "value", None), "hint")
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "setdefault" and node.args):
                self.assertNotEqual(getattr(node.args[0], "value", None), "hint")

    def test_web_may_read_far_more_than_it_will_ever_hand_back(self) -> None:
        """What makes a generous read affordable. The two are different
        numbers: metadata lives in <head>, and a page can put 700 KB of CSS in front
        of it — but none of that reaches the model."""
        self.assertGreater(server_web._MAX_BYTES, server_web._MAX_TEXT_CHARS)
        self.assertGreater(server_web._MAX_BYTES, 1024 * 1024)

    _DOC = (
        "# Titre\n"
        "intro du document\n"
        "## Resume\n"
        "le corps de la premiere section\n"
        "## Mots cles\n"
        "ondes seismique frechet\n"
    )

    def test_web_sections_cover_the_document_without_gaps(self) -> None:
        regions = server_web._sections(self._DOC)
        self.assertEqual([h for h, _s, _e in regions],
                         ["Titre", "Resume", "Mots cles"])
        # Contiguous and complete: an offset always lands in exactly one region.
        self.assertEqual(regions[0][1], 0)
        self.assertEqual(regions[-1][2], len(self._DOC))
        for (_h, _s, end), (_h2, start2, _e2) in zip(regions, regions[1:]):
            self.assertEqual(end, start2)

    def test_web_a_query_naming_a_heading_returns_that_whole_region(self) -> None:
        """Asking a thesis page for its abstract wants the abstract, not six
        sentences that happen to contain the word."""
        matches = server_web._find_matches(self._DOC, "resume")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["heading"], "Resume")
        self.assertIn("le corps de la premiere section", matches[0]["text"])
        self.assertNotIn("seismique", matches[0]["text"])   # the next region is not it

    def test_web_a_query_matching_no_heading_falls_back_to_windows(self) -> None:
        matches = server_web._find_matches(self._DOC, "seismique")
        self.assertEqual(len(matches), 1)
        self.assertIn("seismique", matches[0]["text"])
        self.assertEqual(matches[0]["heading"], "Mots cles")  # says where it sits

    def test_web_neighbouring_occurrences_become_one_window(self) -> None:
        """Two hits a line apart must not be reported as two near-identical
        excerpts — the caller would pay for the same text twice."""
        text = "alpha\n" + ("x" * 20 + "\n") * 3 + "alpha\n"
        self.assertEqual(len(server_web._find_matches(text, "alpha")), 1)

    def test_web_an_unmatched_query_returns_nothing_and_says_what_to_do(self) -> None:
        body, note = server_web._targeted(self._DOC, "kokkos", 0)
        self.assertEqual(body, "")
        self.assertEqual(note["match_count"], 0)
        self.assertEqual(note["total_chars"], len(self._DOC))
        self.assertIn("drop `contains`", note["body_note"])

    def test_web_offset_resumes_where_the_reply_said_to(self) -> None:
        body, note = server_web._targeted(self._DOC, "", 8)
        self.assertEqual(body, self._DOC[8:])
        self.assertEqual(note["offset"], 8)
        self.assertEqual(note["total_chars"], len(self._DOC))

    def test_web_contains_wins_over_offset(self) -> None:
        """Naming what you want is more specific than naming where it starts."""
        body, note = server_web._targeted(self._DOC, "resume", 999)
        self.assertIn("le corps", body)
        self.assertNotIn("offset", note)

    def test_web_an_offset_past_the_end_is_clamped_not_an_error(self) -> None:
        body, note = server_web._targeted(self._DOC, "", 10_000)
        self.assertEqual(body, "")
        self.assertEqual(note["offset"], len(self._DOC))

    def test_web_a_truncated_body_names_where_to_resume(self) -> None:
        """`truncated` alone left the caller with a fragment and no way to continue.
        `next_offset` is the key read_file_lines established and the client already
        turns into a MORE_CONTENT hint."""
        big = "<html><body>" + ("<p>word word word</p>" * 40_000) + "</body></html>"
        _body, note = server_web._read_body(big, "text/html", False, "", 0)
        self.assertTrue(note["truncated"])
        self.assertEqual(note["next_offset"], server_web._MAX_TEXT_CHARS)

        # And the resume actually resumes: the defect this replaced cut the document
        # to 128 KB *before* applying the offset, so page two was always empty.
        page2, note2 = server_web._read_body(
            big, "text/html", False, "", note["next_offset"])
        self.assertTrue(page2)
        self.assertEqual(note2["offset"], note["next_offset"])
        self.assertGreater(note2["total_chars"], note["next_offset"])
        self.assertEqual(page2[:60], _body_full(big)[note["next_offset"]:][:60])

    def test_web_targeting_is_bounded_like_everything_else(self) -> None:
        text = "## Cible\n" + ("mot " * 200_000)
        body, note = server_web._targeted(text, "cible", 0)
        self.assertLessEqual(len(body), server_web._MAX_TEXT_CHARS)
        self.assertTrue(note.get("truncated"))

    def test_web_non_html_under_the_ceiling_is_untouched(self) -> None:
        payload = '{"a": 1}'
        self.assertEqual(
            server_web._readable_body(payload, "application/json", raw=False),
            (payload, {}),
        )

    def test_web_text_ceiling_is_a_fraction_of_a_context_window(self) -> None:
        """The property the old 512 KB ceiling did not have.

        At ~3 chars/token on escape-dense markup, 512 KB is ~170k tokens — most
        of a 256k window in one call. Whatever the ceiling is set to, it has to
        leave room for the conversation around it.
        """
        smallest_window_tokens = 32_000   # CTX_TOTAL_COMPACT
        worst_case_tokens = server_web._MAX_TEXT_CHARS / 3
        self.assertLess(worst_case_tokens, smallest_window_tokens * 1.5)

    def test_files_missing_file_is_structured_error(self) -> None:
        payload = server_search.read_file_lines("does-not-exist.txt")
        self.assertEqual(payload["status"], "error")

    def test_search_read_is_capped_and_says_where_to_resume(self) -> None:
        # No call may return a whole large file: the cap is what keeps reading targeted.
        with tempfile.TemporaryDirectory() as d:
            old_root = server_search.SEARCH_ROOT
            server_search.SEARCH_ROOT = d
            try:
                path = Path(d) / "big.f90"
                path.write_text("".join(f"line {i}\n" for i in range(1, 1001)))
                payload = server_search.read_file_lines(str(path), 1, 0)
                self.assertEqual(payload["status"], "ok")
                self.assertEqual(payload["lines_returned"], server_search._MAX_READ_LINES)
                self.assertEqual(payload["total_lines"], 1000)
                self.assertTrue(payload["truncated"])
                self.assertEqual(
                    payload["next_start_line"], server_search._MAX_READ_LINES + 1
                )
                self.assertEqual(payload["line_cap"], server_search._MAX_READ_LINES)
            finally:
                server_search.SEARCH_ROOT = old_root

    def test_search_read_of_a_short_file_comes_back_whole(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            old_root = server_search.SEARCH_ROOT
            server_search.SEARCH_ROOT = d
            try:
                (Path(d) / "small.py").write_text("x = 1\ny = 2\n")
                payload = server_search.read_file_lines(str(Path(d) / "small.py"), 1, 0)
                self.assertEqual(payload["lines_returned"], 2)
                self.assertNotIn("truncated", payload)
                self.assertNotIn("line_cap", payload)
            finally:
                server_search.SEARCH_ROOT = old_root


class PlatformPortabilityTests(unittest.TestCase):
    """The probe must describe the host it is on, not assume an x86 one.

    MIMIR is meant to run on whatever cluster it is dropped into, and clusters mix
    architectures. Asking an aarch64 host whether it has AVX-512 always answers no,
    which a reader takes as "no vector unit" rather than "a different one".
    """

    def _probe_cpu(self, arch: str, lscpu: str) -> dict:
        host_probe.collect_cpu.cache_clear()
        self.addCleanup(host_probe.collect_cpu.cache_clear)
        reply = {"ok": True, "returncode": 0, "stdout": lscpu, "stderr": ""}
        with mock.patch.object(host_probe, "run", lambda cmd, timeout=8: reply), \
                mock.patch.object(host_probe, "cmd_exists", lambda name: True), \
                mock.patch.object(host_probe.platform, "machine", lambda: arch):
            return host_probe.collect_cpu()

    def test_aarch64_reports_its_own_vector_extensions(self) -> None:
        # aarch64 lscpu prints the extension list under "Features", not "Flags".
        cpu = self._probe_cpu("aarch64", "Architecture: aarch64\nFeatures: fp asimd sve sve2 bf16\n")
        self.assertEqual(cpu["simd"], {"asimd": True, "sve": True, "sve2": True,
                                       "bf16": True, "i8mm": False})
        self.assertNotIn("avx512f", cpu["simd"])

    def test_x86_reports_avx(self) -> None:
        cpu = self._probe_cpu("x86_64", "Architecture: x86_64\nFlags: fma avx2 avx512f\n")
        self.assertTrue(cpu["simd"]["avx2"])
        self.assertTrue(cpu["simd"]["avx512f"])
        self.assertFalse(cpu["simd"]["amx_tile"])

    def test_unknown_architecture_says_so_instead_of_guessing(self) -> None:
        cpu = self._probe_cpu("riscv64", "Architecture: riscv64\nFlags: rv64imafdc\n")
        self.assertEqual(cpu["simd"], {})
        self.assertIn("riscv64", cpu["simd_note"])

    def _probe_gpu(self, replies: dict) -> dict:
        """Run collect_gpu with nvidia-smi present and *replies* keyed by query."""
        host_probe.collect_gpu.cache_clear()
        self.addCleanup(host_probe.collect_gpu.cache_clear)

        def fake_shell(script: str, timeout: int = 10) -> dict:
            for key, reply in replies.items():
                if key in script:
                    return reply
            return {"ok": False, "stdout": "", "stderr": "unknown query"}

        with mock.patch.object(host_probe, "cmd_exists", lambda name: name == "nvidia-smi"), \
                mock.patch.object(host_probe, "run_shell", fake_shell):
            return host_probe.collect_gpu()

    def test_compute_capability_is_reported_not_inferred_from_the_name(self) -> None:
        # The arch flag of a CUDA build comes from compute_cap and from nothing else
        # here. Absent, the model fills the gap from the marketing name, and that is
        # where it breaks: a B300 reads as Blackwell/sm_100 when it is sm_103, and the
        # wrong -arch survives the whole build to fail at the first kernel launch.
        gpu = self._probe_gpu({
            "compute_cap": {"ok": True, "stderr": "",
                            "stdout": "NVIDIA B300 SXM6 AC, 275040 MiB, 595.71.05, 10.3\n"},
        })
        self.assertEqual(gpu["count"], 1)
        self.assertEqual(gpu["devices"][0]["compute_cap"], "10.3")
        self.assertEqual(gpu["devices"][0]["name"], "NVIDIA B300 SXM6 AC")

    def test_old_nvidia_smi_still_enumerates_without_compute_cap(self) -> None:
        # An nvidia-smi that does not know a field rejects the entire query, so the
        # newer field must not cost us the enumeration on an older driver.
        gpu = self._probe_gpu({
            "compute_cap": {"ok": False, "stdout": "",
                            "stderr": "Field 'compute_cap' is not a valid field to query."},
            "driver_version --format": {"ok": True, "stderr": "",
                                        "stdout": "Tesla V100, 32510 MiB, 470.82.01\n"},
        })
        self.assertEqual(gpu["count"], 1)
        self.assertEqual(gpu["devices"][0]["name"], "Tesla V100")
        self.assertNotIn("compute_cap", gpu["devices"][0])

    def test_unanswerable_field_is_omitted_rather_than_reported(self) -> None:
        # nvidia-smi prints '[N/A]' for a field the driver cannot answer; kept, it
        # would read as a real compute capability.
        gpu = self._probe_gpu({
            "compute_cap": {"ok": True, "stderr": "",
                            "stdout": "NVIDIA T4, 15360 MiB, 470.82.01, [N/A]\n"},
        })
        self.assertNotIn("compute_cap", gpu["devices"][0])

    def test_non_nvidia_accelerator_is_not_reported_as_no_gpu(self) -> None:
        """Claiming "no GPU" on a host whose accelerator this probe cannot read is
        worse than saying the probe does not cover it."""
        host_probe.collect_gpu.cache_clear()
        self.addCleanup(host_probe.collect_gpu.cache_clear)
        with mock.patch.object(host_probe, "cmd_exists", lambda name: name == "rocm-smi"):
            gpu = host_probe.collect_gpu()
        self.assertTrue(gpu["available"])
        self.assertEqual(gpu["vendors"], ["amd"])
        self.assertIn("not enumerated", gpu["note"])


class MathServerTests(unittest.TestCase):
    """`evaluate` is now the sole math tool; it subsumes the old arithmetic wrappers."""

    def test_evaluate_addition(self) -> None:
        payload = server_math.evaluate("3 + 4")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["result"], 7.0)
        self.assertEqual(payload["latex"], "3 + 4 = 7")

    def test_evaluate_computes_each_operation(self) -> None:
        for expr, result in (("10 - 3", 7.0), ("6 * 7", 42.0), ("10 / 4", 2.5),
                             ("10 % 3", 1.0), ("2 ** 10", 1024.0), ("sqrt(144)", 12.0),
                             ("(3 + 4) * 2", 14.0), ("sqrt(64)", 8.0)):
            with self.subTest(expr):
                payload = server_math.evaluate(expr)
                self.assertEqual(payload["status"], "ok")
                self.assertAlmostEqual(payload["result"], result)

    def test_evaluate_division_by_zero_is_structured_error(self) -> None:
        payload = server_math.evaluate("5 / 0")
        self.assertEqual(payload["status"], "error")
        self.assertIn("zero", payload["error"].lower())

    def test_evaluate_invalid_expression_is_structured_error(self) -> None:
        payload = server_math.evaluate("__import__('os').system('id')")
        self.assertEqual(payload["status"], "error")

    def test_response_includes_expression_string(self) -> None:
        payload = server_math.evaluate("1 + 2")
        self.assertIn("expression", payload)


class StringsServerTests(unittest.TestCase):
    """All string ops are dispatched through the single `string_op(op, ...)` tool."""

    def test_single_text_ops(self) -> None:
        for op, text, result in (("reverse", "hello", "olleh"), ("uppercase", "hello", "HELLO"),
                                 ("lowercase", "HELLO", "hello"), ("length", "hello", 5),
                                 ("strip", "  hello  ", "hello"),
                                 ("title_case", "hello world", "Hello World")):
            with self.subTest(op):
                payload = server_strings.string_op(op, text)
                self.assertEqual(payload["status"], "ok")
                self.assertEqual(payload["result"], result)

    def test_replace_substitutes_substring(self) -> None:
        payload = server_strings.string_op("replace", "foo bar foo", old="foo", new="baz")
        self.assertEqual(payload["result"], "baz bar baz")
        self.assertEqual(payload["replacements"], 2)

    def test_replace_with_count_limit(self) -> None:
        payload = server_strings.string_op("replace", "aaa", old="a", new="b", count=2)
        self.assertEqual(payload["result"], "bba")

    def test_split_by_separator(self) -> None:
        payload = server_strings.string_op("split", "a,b,c", sep=",")
        self.assertEqual(payload["result"], ["a", "b", "c"])
        self.assertEqual(payload["count"], 3)

    def test_contains_found(self) -> None:
        payload = server_strings.string_op("contains", "hello world", substring="world")
        self.assertTrue(payload["result"])
        self.assertIn(6, payload["positions"])

    def test_contains_not_found(self) -> None:
        payload = server_strings.string_op("contains", "hello", substring="xyz")
        self.assertFalse(payload["result"])
        self.assertEqual(payload["positions"], [])

    def test_contains_case_insensitive(self) -> None:
        payload = server_strings.string_op(
            "contains", "Hello World", substring="world", case_sensitive=False)
        self.assertTrue(payload["result"])

    def test_count_occurrences_returns_count(self) -> None:
        payload = server_strings.string_op("count_occurrences", "banana", substring="an")
        self.assertEqual(payload["result"], 2)

    def test_prefix_and_suffix_checks(self) -> None:
        for op, kw, result in (("starts_with", {"prefix": "hel"}, True),
                               ("starts_with", {"prefix": "world"}, False),
                               ("ends_with", {"suffix": "llo"}, True)):
            with self.subTest(op=op, **kw):
                self.assertIs(server_strings.string_op(op, "hello", **kw)["result"], result)

    def test_unknown_op_is_structured_error(self) -> None:
        payload = server_strings.string_op("nope", "hello")
        self.assertEqual(payload["status"], "error")


class DatetimeServerTests(unittest.TestCase):
    """All date ops are dispatched through the single `date_op(op, ...)` tool."""

    def test_current_datetime_utc_has_required_keys(self) -> None:
        payload = server_datetime.date_op("current_datetime", tz="UTC")
        self.assertEqual(payload["status"], "ok")
        for key in ("datetime", "date", "time", "weekday", "tz"):
            self.assertIn(key, payload)
        self.assertEqual(payload["tz"], "UTC")

    def test_current_datetime_invalid_tz_is_structured_error(self) -> None:
        payload = server_datetime.date_op("current_datetime", tz="Not/ATimezone")
        self.assertEqual(payload["status"], "error")

    def test_days_between_known_dates(self) -> None:
        payload = server_datetime.date_op("days_between", date1="2026-01-01", date2="2026-01-11")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["days"], 10)
        self.assertEqual(payload["direction"], "future")

    def test_days_between_same_date(self) -> None:
        payload = server_datetime.date_op("days_between", date1="2026-06-15", date2="2026-06-15")
        self.assertEqual(payload["days"], 0)
        self.assertEqual(payload["direction"], "same")

    def test_days_between_invalid_format_is_structured_error(self) -> None:
        payload = server_datetime.date_op("days_between", date1="not-a-date", date2="2026-01-01")
        self.assertEqual(payload["status"], "error")

    def test_add_days_forward(self) -> None:
        payload = server_datetime.date_op("add_days", date_str="2026-01-01", n=10)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["result"], "2026-01-11")

    def test_add_days_backwards(self) -> None:
        payload = server_datetime.date_op("add_days", date_str="2026-01-11", n=-10)
        self.assertEqual(payload["result"], "2026-01-01")

    def test_day_of_week_known_date(self) -> None:
        payload = server_datetime.date_op("day_of_week", date_str="2026-03-23")
        self.assertEqual(payload["weekday"], "Monday")
        self.assertFalse(payload["is_weekend"])

    def test_day_of_week_weekend(self) -> None:
        payload = server_datetime.date_op("day_of_week", date_str="2026-03-21")
        self.assertTrue(payload["is_weekend"])

    def test_unix_to_date_epoch(self) -> None:
        payload = server_datetime.date_op("unix_to_date", timestamp=0, tz="UTC")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["date"], "1970-01-01")

    def test_format_date_reformats_correctly(self) -> None:
        payload = server_datetime.date_op(
            "format_date", date_str="14/07/1990", input_fmt="%d/%m/%Y", output_fmt="%Y-%m-%d")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["result"], "1990-07-14")

    def test_format_date_invalid_format_is_structured_error(self) -> None:
        payload = server_datetime.date_op(
            "format_date", date_str="not-a-date", input_fmt="%d/%m/%Y", output_fmt="%Y-%m-%d")
        self.assertEqual(payload["status"], "error")

    def test_unknown_op_is_structured_error(self) -> None:
        payload = server_datetime.date_op("nope")
        self.assertEqual(payload["status"], "error")


@unittest.skipUnless(_HAS_SYMPY, "sympy not installed")
class SymbolicMathServerTests(unittest.TestCase):
    """All SymPy ops are dispatched through the single `symbolic(op, ...)` tool."""

    def test_calculation_is_typeset(self) -> None:
        payload = server_symbolic_math.symbolic("solve_equation", equation="x**2 = 4")
        self.assertEqual(payload["latex"],
                         r"x^{2} = 4 \;\Longrightarrow\; x = -2,\quad x = 2")
        payload = server_symbolic_math.symbolic("differentiate", expression="x**2")
        self.assertEqual(payload["latex"], r"\frac{d}{dx}\left(x^{2}\right) = 2 x")

    def test_an_expression_runs_no_code(self) -> None:
        import tempfile, os
        mark = os.path.join(tempfile.mkdtemp(), "ran")
        for text in (f"__import__('os').system('touch {mark}')",
                     "x.__class__.__mro__", "(lambda: 1)()", "Symbol('y')",
                     "[c for c in range(3)]"):
            payload = server_symbolic_math.symbolic("expand", expression=text)
            self.assertEqual(payload["status"], "error", text)
        self.assertFalse(os.path.exists(mark))
        # Mathematics still reads as it did.
        payload = server_symbolic_math.symbolic("expand", expression="Rational(1, 2)*x^2")
        self.assertEqual(payload["result"], "x**2/2")

    def test_simplify(self) -> None:
        payload = server_symbolic_math.symbolic("simplify", expression="sin(x)**2 + cos(x)**2")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["result"], "1")

    def test_expand(self) -> None:
        payload = server_symbolic_math.symbolic("expand", expression="(x + 1)**2")
        self.assertEqual(payload["status"], "ok")
        self.assertIn("x**2", payload["result"])

    def test_factor(self) -> None:
        payload = server_symbolic_math.symbolic("factor", expression="x**2 - 1")
        self.assertEqual(payload["status"], "ok")

    def test_differentiate(self) -> None:
        payload = server_symbolic_math.symbolic("differentiate", expression="x**2", variable="x")
        self.assertEqual(payload["result"], "2*x")

    def test_integrate(self) -> None:
        payload = server_symbolic_math.symbolic("integrate", expression="2*x", variable="x")
        self.assertEqual(payload["result"], "x**2")

    def test_solve_equation(self) -> None:
        payload = server_symbolic_math.symbolic("solve_equation", equation="x**2 - 4", variable="x")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(sorted(payload["result"]), ["-2", "2"])

    def test_solve_equation_with_equals_sign(self) -> None:
        payload = server_symbolic_math.symbolic("solve_equation", equation="x**2 = 4", variable="x")
        self.assertEqual(sorted(payload["result"]), ["-2", "2"])

    def test_compute_limit_infinity(self) -> None:
        payload = server_symbolic_math.symbolic(
            "compute_limit", expression="1/x", variable="x", point="inf")
        self.assertEqual(payload["result"], "0")

    def test_series_expansion(self) -> None:
        payload = server_symbolic_math.symbolic(
            "series_expansion", expression="exp(x)", variable="x", point="0", n=4)
        self.assertEqual(payload["status"], "ok")

    def test_matrix_determinant(self) -> None:
        payload = server_symbolic_math.symbolic("matrix_determinant", matrix_str="[[1, 2], [3, 4]]")
        self.assertEqual(payload["result"], "-2")

    def test_create_matrix(self) -> None:
        payload = server_symbolic_math.symbolic("create_matrix", matrix_str="[[1, 2], [3, 4]]")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["size"], "2x2")

    def test_solve_system(self) -> None:
        payload = server_symbolic_math.symbolic(
            "solve_system", equations=["x + y - 1", "x - y - 3"], variables=["x", "y"])
        self.assertEqual(payload["status"], "ok")

    def test_unknown_op_is_structured_error(self) -> None:
        payload = server_symbolic_math.symbolic("nope")
        self.assertEqual(payload["status"], "error")


class BashServerTests(unittest.TestCase):
    def test_an_unlisted_command_runs(self) -> None:
        """The default answer is "run it", not "not allowed".

        A refusal by name is a dead end: nothing in the approval layer can grant a
        *command*, only a path, so the agent could only retry spellings of it. The
        gate is now the denylist plus the user's prompt.
        """
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("git status", "awk '{print $1}' notes.txt", "tar -tf a.tar",
                    "rm -rf build", "clang --version", "mpicc -o a.out a.c",
                    "curl -s https://example.com"):
            self.assertEqual(
                bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_bash_run_refuses(self) -> None:
        # Each command of a chain is validated on its own; '&' alone, substitution and
        # heredocs are refused; a path argv0 outside the workspace needs approval; a
        # grep that fails for real (exit 2), or a chain whose last command fails, errors.
        for cmd, needle in (("ls && sh script.sh", "not available here"),
                            ("pwd && eval ls", "not available here"),
                            ("/bin/ls", "not approved"),
                            ("ls & pwd", "not allowed"),
                            ("rg root /etc/passwd", "outside workspace"),
                            ("ls ../../..", ""),
                            ("ls $(echo x)", ""), ("cat `whoami`", ""), ("pwd `whoami`", ""),
                            ("cat > f.txt <<EOF\nhello\nEOF", ""),
                            ("module load ../../etc/passwd", ""),
                            ("grep foo no_such_file_here.txt", ""),
                            ("which zzz-nope-zzz || cat no_such_file.txt", "")):
            with self.subTest(cmd):
                payload = server_bash.bash_run(cmd)
                self.assertEqual(payload["status"], "error")
                self.assertIn(needle, payload["error"])

    def test_bash_run_runs(self) -> None:
        # Globs, a pipe, '&&' chaining, cd then a relative path, python, and a quoted ';'.
        for cmd, needles in ((f"cd {self.FIXTURE_DIR} && ls *.py | head", ("probe.py",)),
                             (f"cd {self.FIXTURE_DIR}/inner && ls deeper.py", ("deeper.py",)),
                             ('python3 -c "print(1)"', ("1",)),
                             ('python3 -c "print(1)" && python3 -c "print(2)"', ("1", "2")),
                             ('python3 -c "print(1);print(2)"', ("1", "2"))):
            with self.subTest(cmd):
                payload = server_bash.bash_run(cmd)
                self.assertEqual(payload["status"], "ok", payload)
                for needle in needles:
                    self.assertIn(needle, payload["stdout"])

    def test_bash_multiline_command_is_validated_per_line(self) -> None:
        # An unquoted newline chains like ';': each line must be validated on its
        # own, so a disallowed command on a later line is rejected instead of
        # being read as an extra argument of the line above.
        cwd = bash_validation.WORKSPACE_ROOT
        payload = bash_validation.validate_command("ls\nsh script.sh", cwd)
        self.assertEqual(payload["status"], "error")
        self.assertIn("not available here", payload["error"])
        # ... and the confinement of every line still applies.
        payload = bash_validation.validate_command("ls\ncat /etc/passwd", cwd)
        self.assertEqual(payload["status"], "error")
        self.assertIn("outside workspace", payload["error"])

    def test_words_bash_would_make_otherwise_are_refused(self) -> None:
        """Each of these runs words the validator never checked."""
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd, needle in (
            ("cat {notes.txt,/etc/passwd}", "Brace expansion"),
            ("cp a{1..3}.txt out/", "Brace expansion"),
            ("if true; then rm -rf /tmp/x; fi", "'if' is not available"),
            ("builtin cd /", "'builtin' is not available"),
            ("env -S 'cat /etc/shadow'", "outside workspace"),
            ("! cat /etc/shadow", "outside workspace"),
            ("setsid cat /etc/shadow", "outside workspace"),
            ("my_tool $HOME/.ssh/id_rsa", "shell expansion"),
            ("rm -rf .*", "outside workspace"),
        ):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn(needle, payload["error"], cmd)

    def test_text_that_only_looks_like_an_expansion_runs(self) -> None:
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("awk '{print $1}' data.txt", "my_tool '$HOME'", "echo '{a,b}'",
                    "time -p make", "ls .*rc"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_find_exec_allows_a_read_only_nested_command(self) -> None:
        # Denying `-exec` on the token alone, without inspecting what is nested, leaves
        # read-only fan-out no spelling at all: the obvious alternative hint is `xargs`,
        # which is itself permanently banned.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in (
            r'find . -name "*.py" -exec grep -l pattern {} \;',
            "find . -type f -exec wc -l {} +",
            r"find . -name x -exec grep q {} \; -print",  # terminator, then more find args
        ):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "ok", f"{cmd} -> {payload}")

    def test_find_exec_still_refuses_anything_not_read_only(self) -> None:
        # The grant must not widen: a nested command's operands include `{}`, whose
        # expansion cannot be resolved here, so a nested write/exec targets unknown
        # paths. `python f.py` is directly invocable anyway, so the allowance reaches
        # nothing that was out of reach.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in (
            r"find . -exec rm {} \;",
            r"find . -exec python evil.py {} \;",
            r"find . -exec chmod 777 {} \;",
            r"find . -exec mv {} /tmp \;",
        ):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", f"{cmd} -> {payload}")

    def test_find_hidden_target_flags_are_still_denied(self) -> None:
        # These hide their target in flag-value position (or prompt on a tty the
        # agent does not have); they were never about nesting and stay denied.
        # ('-delete' is not among them: it deletes the matches, whose paths the
        # confinement check does see, so it runs under the approval prompt.)
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in (r"find . -ok rm {} \;",
                    "find . -fprint /tmp/out", "find . -fls /tmp/out"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", f"{cmd} -> {payload}")

    def test_nested_command_operands_are_still_confined(self) -> None:
        # The nested segment goes through the same path validation as any other, so
        # confinement is inherited rather than re-implemented.
        cwd = bash_validation.WORKSPACE_ROOT
        payload = bash_validation.validate_command(r"find /etc -exec cat {} \;", cwd)
        self.assertEqual(payload["status"], "error")
        self.assertIn("outside workspace", payload["error"])

    def test_unterminated_exec_is_rejected(self) -> None:
        cwd = bash_validation.WORKSPACE_ROOT
        payload = bash_validation.validate_command("find . -exec grep q {}", cwd)
        self.assertEqual(payload["status"], "error")

    def test_bash_run_allows_multiline_command(self) -> None:
        payload = server_bash.bash_run("pwd\necho multiline-ok")
        self.assertEqual(payload["status"], "ok", payload)
        self.assertIn("multiline-ok", payload["stdout"])
        # A newline after a connector continues the chain, and a newline inside
        # quotes is data — a multi-line `-c` body runs as written.
        payload = server_bash.bash_run('pwd &&\npython3 -c "\nprint(\'body-ok\')\n"')
        self.assertEqual(payload["status"], "ok", payload)
        self.assertIn("body-ok", payload["stdout"])

    def test_bash_write_flag_targets_are_confined_in_both_spellings(self) -> None:
        """A file a command *creates* is confined however the flag is spelled.

        The separated form always was (it parses as a positional); the glued one was
        not, so `gcc a.c -o/tmp/x.out` wrote outside the workspace with no prompt while
        `gcc a.c -o /tmp/x.out` was refused. Both must be refused.
        """
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("gcc a.c -o /tmp/x.out", "gcc a.c -o/tmp/x.out",
                    "ruff check --output-file=/tmp/r.txt f.py",
                    "pytest --junitxml=/tmp/j.xml",
                    "sort --output=/tmp/x in.txt", "cmake -B /tmp/build",
                    "javac -d /tmp X.java", "mypy --cache-dir=/tmp/c f.py",
                    "pdflatex -output-directory=/tmp main.tex"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("outside workspace", payload["error"], cmd)
        # In-workspace targets pass, and a `cd` rebases them like any other path.
        for cmd in ("gcc a.c -o out.o", "gcc a.c -oout.o", "sort -o out.txt in.txt",
                    "pytest --junitxml=j.xml", "cd mimir && cmake -B build"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_bash_read_flags_stay_unconfined(self) -> None:
        # Reading system headers/libraries is how any real build works, so read flags
        # are deliberately out of scope — only writes are confined.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("gcc -I/usr/include -L/usr/lib a.c -lm -o a.out",
                    "gcc -Wl,-rpath,/usr/lib a.c -o a.out",
                    "nvcc -L/usr/local/cuda/lib64 k.cu -o k.out"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_bash_env_managers_only_lose_the_sub_command_that_nests(self) -> None:
        """pip/conda run their whole surface; 'conda run' is the one exception.

        Install and uninstall alike are reviewable from the command line, which is
        what the approval prompt is for. 'conda run' is not: it executes a nested
        command this validator never sees, exactly like a shell interpreter.
        """
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("pip install requests", "pip3 install -r requirements.txt",
                    "pip list", "conda create -n myenv python=3.11",
                    "conda env create -f env.yml", "mamba install -y numpy",
                    "conda list", "pip uninstall requests", "conda remove numpy",
                    "conda env remove -n x", "conda clean --all",
                    "pip config set global.index x", "pip wheel ."):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)
        for cmd in ("conda run -n x python a.py", "mamba run -n x ls"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("nested command", payload["hint"], cmd)
        self.assertIn("sub-command", bash_validation.validate_command("pip", cwd)["error"])

    def test_bash_env_manager_file_operands_are_confined(self) -> None:
        # A requirements file / local wheel is a file operand like any other: it can
        # be read from the workspace, not from outside it without approval.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("pip install /tmp/pkg.whl", "pip install -r /etc/req.txt",
                    "conda env create -f /etc/env.yml"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("outside workspace", payload["error"], cmd)
        # A package name, a version pin and a VCS URL are not paths.
        for cmd in ("pip install requests", "pip install 'numpy==1.26.0'",
                    "pip install git+https://github.com/a/b"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_bash_sed_out_of_workspace_path_is_rejected(self) -> None:
        # `sed` reads and (with -i) writes files, so its paths must be confined.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("sed -n '1,5p' /etc/passwd", "sed -i 's/a/b/' /etc/hosts"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("outside workspace", payload["error"], cmd)

    def test_bash_wc_out_of_workspace_path_is_rejected(self) -> None:
        cwd = bash_validation.WORKSPACE_ROOT
        payload = bash_validation.validate_command("wc -l /etc/passwd", cwd)
        self.assertEqual(payload["status"], "error")
        self.assertIn("outside workspace", payload["error"])

    def test_bash_sed_inplace_in_workspace_is_permitted_by_validation(self) -> None:
        # `sed -i` on a workspace-relative file is a legitimate (approval-gated,
        # confined) edit — it must pass command validation, not be denied.
        cwd = bash_validation.WORKSPACE_ROOT
        payload = bash_validation.validate_command("sed -i 's/a/b/' notes.txt", cwd)
        self.assertEqual(payload["status"], "ok", payload)

    def test_bash_tr_character_set_is_not_treated_as_a_path(self) -> None:
        # `tr` reads stdin; its args are character SETs, so a '/' set must not be
        # rejected as an out-of-workspace path.
        cwd = bash_validation.WORKSPACE_ROOT
        payload = bash_validation.validate_command("tr '/' '_'", cwd)
        self.assertEqual(payload["status"], "ok", payload)

    def test_bash_run_allows_workspace_local_compiled_binary(self) -> None:
        # The code-server fallback can compile with custom flags and run the
        # resulting binary, referenced by a workspace-relative path.
        import shutil
        if shutil.which("gcc") is None:
            self.skipTest("gcc not installed in this environment")
        d = self.FIXTURE_DIR
        payload = server_bash.bash_run(
            f'gcc {d}/bin_src.c -O2 -o {d}/bin_out.out && ./{d}/bin_out.out')
        self.assertEqual(payload["status"], "ok", payload)
        self.assertIn("WS-BIN-OK", payload["stdout"])

    # A tree of its own, inside the workspace, for the tests that need files to glob,
    # pipe, cd into or fail to match. Naming the repo's own paths tied them to being run
    # from a checkout of MIMIR — and the workspace is normally the user's project, where
    # ``mimir/servers/workspace`` does not exist and the shell behaviour under test is
    # no different. One per process: parallel workers each set up and remove their own.
    FIXTURE_DIR = f"_contract_fixture_{os.getpid()}"

    @classmethod
    def setUpClass(cls) -> None:
        root = os.path.join(bash_validation.WORKSPACE_ROOT, cls.FIXTURE_DIR)
        os.makedirs(os.path.join(root, "inner"), exist_ok=True)
        for name, body in (("probe.py", "VALUE = 1\n"),
                           ("inner/deeper.py", "VALUE = 2\n"),
                           ("notes.txt", "a line of prose\n"),
                           ("bin_src.c",
                            '#include <stdio.h>\nint main(){printf("WS-BIN-OK\\n");return 0;}')):
            with open(os.path.join(root, name), "w") as fh:
                fh.write(body)
        cls._fixture_root = root

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(getattr(cls, "_fixture_root", ""), ignore_errors=True)

    def setUp(self) -> None:
        # Every bash_run goes through the job launcher, which writes under the state dir.
        # Left at its default that is the state of whoever runs the suite, so a test run
        # would leave job directories in their real sessions.
        import os
        self._state_dir = tempfile.mkdtemp(prefix="mimir-contract-state-")
        self._prior_state = os.environ.get("MIMIR_STATE_DIR")
        os.environ["MIMIR_STATE_DIR"] = self._state_dir
        # And the global tier, for the same reason: it is the memory shared by every
        # workspace, so left at its default a test run writes the real one.
        self._prior_global = os.environ.get("MIMIR_GLOBAL_STATE_DIR")
        os.environ["MIMIR_GLOBAL_STATE_DIR"] = os.path.join(self._state_dir, "global")

    def tearDown(self) -> None:
        import os
        import shutil as _shutil
        for var, prior in (("MIMIR_STATE_DIR", self._prior_state),
                           ("MIMIR_GLOBAL_STATE_DIR", self._prior_global)):
            if prior is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = prior
        _shutil.rmtree(self._state_dir, ignore_errors=True)

    def test_bash_run_rejects_a_denied_command(self) -> None:
        payload = server_bash.bash_run("shred -u notes.txt")
        self.assertEqual(payload["status"], "error")
        self.assertIn("not available here", payload["error"])
        self.assertEqual(payload["denial"], "destructive")

    def test_deletion_is_allowed_but_still_confined(self) -> None:
        # 'rm' is destructive and reviewable, which is exactly what the approval
        # prompt is for; what it may not do is reach outside the workspace.
        cwd = bash_validation.WORKSPACE_ROOT
        self.assertEqual(
            bash_validation.validate_command("rm -rf build", cwd)["status"], "ok")
        payload = server_bash.bash_run("rm -rf /tmp/something")
        self.assertEqual(payload["status"], "error")
        self.assertIn("outside workspace", payload["error"])

    def test_bash_run_confines_file_redirection(self) -> None:
        # Redirecting to a file is allowed, but the target is a path like any
        # other: outside the workspace it needs the user's approval.
        payload = server_bash.bash_run("ls > /tmp/out.txt")
        self.assertEqual(payload["status"], "error")
        self.assertIn("outside workspace", payload["error"])
        # Same for the input side, and for a target reached with '..'.
        for cmd in ("cat < /etc/passwd", "ls >> ../escape.log"):
            payload = bash_validation.validate_command(cmd, bash_validation.WORKSPACE_ROOT)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("outside workspace", payload["error"], cmd)
        # An expanded target cannot be checked (the shell that expands it is not
        # the one validating), so it is refused rather than guessed at.
        payload = bash_validation.validate_command("ls > $HOME/x.log",
                                                bash_validation.WORKSPACE_ROOT)
        self.assertEqual(payload["status"], "error")
        self.assertIn("expansion", payload["error"])

    def test_bash_run_allows_file_redirection_in_workspace(self) -> None:
        # The ordinary shell idiom for keeping a run's output: write it, read it back.
        import os
        log = os.path.join(bash_validation.WORKSPACE_ROOT, "redir_test.log")
        try:
            payload = server_bash.bash_run("echo redirected > redir_test.log")
            self.assertEqual(payload["status"], "ok", payload)
            payload = server_bash.bash_run("cat redir_test.log")
            self.assertIn("redirected", payload["stdout"])
            # Append, a second stream, and a redirect after a 'cd' rebase.
            payload = server_bash.bash_run("echo more >> redir_test.log 2>&1")
            self.assertEqual(payload["status"], "ok", payload)
        finally:
            if os.path.exists(log):
                os.remove(log)

    def test_bash_run_allows_fd_redirection(self) -> None:
        # fd redirection (silencing/merging streams) is now permitted; the '2'
        # source fd must not leak into argv and bash must accept the form.
        for cmd in ("pwd 2>/dev/null", "pwd 2>&1", "pwd 1>&2", "pwd &>/dev/null"):
            payload = server_bash.bash_run(cmd)
            self.assertEqual(payload["status"], "ok", cmd)

    def test_bash_run_accepts_every_module_subcommand(self) -> None:
        # Load, unload, swap and purge all change this one subprocess's environment
        # and nothing else; the approval prompt covers that. What is still checked
        # is the shape of what reaches Lmod, which evaluates modulefiles.
        for cmd in ("module avail", "module list", "module load cuda",
                    "module unload cuda", "module purge",
                    "module load gcc/11.3.0 && gcc --version"):
            self.assertIsNone(
                bash_validation.validate_module_args(cmd.split("&&")[0].split()), cmd)

    def test_every_denied_command_names_the_route_that_replaces_it(self) -> None:
        # A refusal that names no route is one the agent retries variants of. The
        # reply to a *shell* call must not name something to "call" either — that
        # reads as another shell command to try.
        cwd = bash_validation.WORKSPACE_ROOT
        for name in sorted(_shell_vocabulary.DENIED_COMMANDS):
            payload = bash_validation.validate_command(f"{name} x", cwd)
            self.assertEqual(payload["status"], "error", name)
            self.assertIn(name, payload["error"], name)
            self.assertTrue(payload["hint"].strip(), name)
            self.assertNotIn("()", payload["hint"], name)

    def test_a_refusal_names_no_tool_of_another_server(self) -> None:
        # The tool may be off, absent, or another one doing the same under its own name.
        from mimir.servers.workspace.bash_validation import _DENIAL_HINTS, _PARSE_HINTS
        from mimir.shared.cluster.site import unwatched_hint
        from mimir.tests.support.golden_caps import build_declared_registry
        tools = set(build_declared_registry())
        for text in (*_DENIAL_HINTS.values(), *_PARSE_HINTS.values(), unwatched_hint({"": ["1"], "h": ["2"]})):
            self.assertEqual(tools & set(re.findall(r"\w+", text)), set(), text)
        hint = bash_validation.validate_command("sbatch x", bash_validation.WORKSPACE_ROOT)["hint"]
        self.assertIn("If a tool of this session does it", hint)
        self.assertIn("leave it to them", hint)

    def test_a_refusal_suggests_no_way_round_it(self) -> None:
        from mimir.servers.workspace.bash_validation import _DENIAL_HINTS, _PARSE_HINTS
        for kind in ("compound", "destructive", "cluster"):
            self.assertNotIn("script file", _DENIAL_HINTS[kind], kind)
        self.assertNotIn("script", _PARSE_HINTS["substitution"])

    def test_shell_interpreters_are_rejected_with_a_terminal_explanation(self) -> None:
        # 'bash'/'sh'/'eval' would nest a command this validator never sees. The
        # hint must say so, so the agent stops hunting for a wrapper.
        for cmd in ("bash -c 'ls'", "sh script.sh", "eval ls", "sudo ls"):
            payload = server_bash.bash_run(cmd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("never sees", payload["hint"], cmd)

    def test_a_wrapper_that_nests_nothing_unvalidated_runs(self) -> None:
        # 'timeout'/'env'/'xargs' were refused as runners; they are unwrapped now,
        # so what is validated is the command they carry.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("timeout 5 ls", "env ls", "xargs ls", "nohup ls",
                    "env A=B python3 x.py", "timeout 60 pytest -q"):
            self.assertEqual(
                bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_noop_commands_enable_the_capability_probe(self) -> None:
        # `which X || true` is how availability is established; without the
        # no-ops the whole chain is rejected on its last segment.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("true", "false", ":", "which pdflatex || true",
                    "which pdflatex 2>/dev/null || true"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "ok", cmd)

    def test_no_match_is_a_result_not_an_error(self) -> None:
        # grep exit 1 == "no match", which exit 1 == "not installed". Both are
        # conclusive answers; reporting them as failures makes the agent re-run
        # the same command instead of acting on the finding.
        for cmd in (f"grep -r zzz-no-such-token-zzz {self.FIXTURE_DIR}",
                    "which zzz-no-such-binary-zzz",
                    f"ls {self.FIXTURE_DIR} | grep zzz-no-such-token-zzz"):
            payload = server_bash.bash_run(cmd)
            self.assertEqual(payload["status"], "ok", cmd)
            self.assertEqual(payload["returncode"], 1, cmd)
            self.assertEqual(payload["matches"], 0, cmd)

    def test_a_search_ending_the_command_answers_for_it(self) -> None:
        # The status is the last pipeline's: what ran before it may print, the 1 is
        # still the search's. Over ssh it is the remote command's status.
        payload = server_bash.bash_run(
            f"echo built; ls {self.FIXTURE_DIR} | grep zzz-no-such-token-zzz")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["matches"], 0)
        from mimir.servers.workspace.bash_exec import _is_clean_no_match
        remote = "ssh login1 \"./build.sh 2>&1 | tail -3; ldd bin/h | grep -Ei 'cuda|not found'\""
        self.assertTrue(_is_clean_no_match(remote, 1, "BUILD_DONE\n"))
        # After && the 1 may be the build's own: only an empty output settles it.
        self.assertFalse(_is_clean_no_match("make && grep x f", 1, "make: error\n"))
        self.assertFalse(_is_clean_no_match("ssh login1 'make && grep x f'", 1, "error\n"))
        self.assertFalse(_is_clean_no_match(remote, 2, "BUILD_DONE\n"))

    def test_file_management_is_allowed_and_confined(self) -> None:
        # mv/cp/mkdir are available (approval-gated), but both ends of a move or
        # copy must stay inside the workspace — otherwise they would be an
        # exfiltration channel out or an import channel in.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("mv old.py new.py", "cp -r src dst", "mkdir -p build/obj",
                    "mkdir build && cp main.c build/"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)
        for cmd in ("cp /etc/passwd .", "mv secrets.txt /tmp/out",
                    "cp ../../outside.txt here.txt"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("outside workspace", payload["error"], cmd)

    def test_cd_outside_the_workspace_needs_approval(self) -> None:
        # Not forbidden — ungranted. The refusal must name approval as the way
        # forward, since that is an action the agent can actually take.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("cd /etc", "cd ..", "cd ../..", "cd /tmp && ls"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("not approved", payload["error"], cmd)
            self.assertIn("approval", payload["hint"], cmd)

    def test_cd_outside_the_workspace_runs_once_approved(self) -> None:
        # A user grant reaches the server through the shared sidecar, so the same
        # cd that was refused above now validates — and rebases the paths after it.
        import unittest.mock as mock
        cwd = bash_validation.WORKSPACE_ROOT
        with mock.patch.object(bash_validation, "is_within_workspace",
                               side_effect=lambda p: p == "/tmp" or p.startswith("/tmp/")
                               or p == cwd or p.startswith(cwd + "/")):
            for cmd in ("cd /tmp && ls", "cd /tmp && cat data.csv"):
                self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)
            # A grant on one directory does not open a different one.
            self.assertEqual(bash_validation.validate_command("cd /etc", cwd)["status"], "error")

    def test_cd_rebases_the_confinement_of_later_segments(self) -> None:
        # Regression: path confinement is validated against the directory the
        # shell will actually be in. Checking every segment against the *initial*
        # cwd made each half of `cd /etc && cat passwd` look fine on its own while
        # the chain read outside the sandbox.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("cd /etc && cat passwd",
                    "cd mimir && cd ../../etc && cat passwd",
                    "cd .. && cp outside.txt here.txt"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
        # ...and a legitimate in-workspace hop still resolves through the new base.
        # A bare 'cd' is NOT one of these any more: HOME is inherited, so it lands in
        # the user's home and is refused like any outside destination — see
        # test_home_is_reachable_only_with_approval. 'cd -' stays in, since OLDPWD can
        # only be a directory this chain already entered, and so already passed here.
        for cmd in ("cd mimir && ls", "cd mimir && cd .. && ls",
                    "cd mimir/servers && cat workspace/server_bash.py",
                    "cd -"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_deletion_runs_but_only_inside_the_workspace(self) -> None:
        # 'rm' is destructive and reviewable, which is what the approval prompt is
        # for. What it may not do is reach outside the workspace.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("rm f.txt", "rm -rf build", "rmdir build"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)
        for cmd in ("rm /etc/passwd", "rm -rf ../../elsewhere"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("outside workspace", payload["error"], cmd)

    def test_exec_commands_confine_their_file_operands(self) -> None:
        # Regression: confining the readers (`cat`) while leaving the executors
        # free was backwards — an interpreter or compiler takes a file operand the
        # same way, so `python /tmp/evil.py` reached outside the sandbox.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("python /tmp/evil.py", "python ../../evil.py",
                    "gcc /tmp/x.c -o /tmp/x.out", "pytest /etc/",
                    "mypy /etc/x.py", "pdflatex /tmp/a.tex",
                    "./solver.out /etc/passwd"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("outside workspace", payload["error"], cmd)

    def test_exec_confinement_does_not_reject_ordinary_invocations(self) -> None:
        # Flags are skipped by _normalize_path_arg, so the toolchain's usual
        # spellings — include dirs, link flags, -m modules, sub-commands — pass.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("python -m pytest", "python -m py_compile foo.py",
                    "gcc a.c -O3 -march=native -o a.out -lm",
                    "gcc -I/usr/include a.c -o a.out", "pytest -q tests/",
                    "make -j4", "make all", "cmake -S . -B build",
                    'python -c "print(1)"', "java -cp . Main",
                    "ruff check foo.py", "./solver.out 1000 0.5",
                    "python script.py --flag value"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_every_command_that_opens_a_file_is_path_confined(self) -> None:
        # Confinement is the default, exceptions listed — which is what keeps a
        # command nobody classified from escaping it. The exemptions are the words
        # that open nothing: `tr`'s arguments are character sets, and the metadata
        # no-ops (`echo`, `which`, `pwd`, `df`) take words, not paths.
        from mimir.shared.shell.operands import takes_path_operands
        from mimir.shared.shell.vocabulary import PATH_INSENSITIVE_COMMANDS
        self.assertEqual(
            PATH_INSENSITIVE_COMMANDS,
            {"tr", "echo", "which", "pwd", "df", "basename", "dirname",
             "true", "false", ":", "printenv", "export", "printf",
             "nproc", "uname", "arch", "whoami", "id", "seq", "hostname"},
            "a command stopped being path-confined")
        for command in ("cat", "gcc", "python3", "cd", "module", "rm", "git",
                        "a-command-nobody-classified", "./a.out"):
            self.assertTrue(takes_path_operands(command), command)

    def test_printf_arguments_are_text_but_its_redirection_is_confined(self) -> None:
        # A script written line by line with printf had a quoted line starting with
        # '/' judged as a path outside the workspace, and the call was refused.
        cwd = bash_validation.WORKSPACE_ROOT
        cmd = ("printf '%s\\n' 'x = 1' '/ spectrum is band-limited' "
               "'/etc/passwd' > gen.py")
        self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok")
        self.assertEqual(
            bash_validation.validate_command("printf 'x' > /etc/cron.d/x", cwd)["status"],
            "error")

    def test_a_workspace_script_can_be_made_executable_and_run(self) -> None:
        # Running a workspace script by path is already supported, but a script
        # without the x bit (fresh checkout, or one the agent just wrote) is a dead end
        # unless both halves stay available: './build.sh' fails with "Permission denied",
        # 'bash build.sh' is refused by design, so `chmod` is the only way to grant it.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("chmod +x ./build.sh", "chmod 755 tools/run.sh", "./build.sh"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_chmod_stays_confined(self) -> None:
        # chmod is a write like any other: its operand is confined to the workspace.
        # '-R' is allowed: it re-modes a tree whose root is confined, and
        # deletion, which is worse, runs under the prompt.
        cwd = bash_validation.WORKSPACE_ROOT
        self.assertEqual(
            bash_validation.validate_command("chmod +x /etc/passwd", cwd)["status"], "error")
        for cmd in ("chmod -R 777 .", "chmod --recursive 700 src"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_single_quoted_substitution_markers_are_literal(self) -> None:
        # Single quotes make these characters text, and a search pattern is where
        # they legitimately appear. The check reads the command before shlex strips
        # the quotes, which is what tells a backtick bash treats as data from one that
        # executes.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("sed -n '/```mermaid/,/```/p' docs/ARCHITECTURE.md",
                    "grep -n '```mermaid' docs/ARCHITECTURE.md",
                    "grep -n '${HOME}' notes.txt",
                    "grep -rn '$(x)' src"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_double_quoted_process_substitution_is_literal(self) -> None:
        # Bash expands $( ${ and ` inside double quotes, but not <( or >(. C++ passed
        # inline carries them in every template call, and refusing it sent the model
        # to write one throwaway patch script per edit.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ('python3 -c "s = \'allocateArray2D<arrayReal>(1, n)\'"',
                    'grep -n "vector<int>(n)" src/a.cc'):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)
        self.assertEqual(
            bash_validation.validate_command('echo "<(ls)" <(id)', cwd)["status"], "error")

    def test_substitution_the_shell_would_run_is_still_refused(self) -> None:
        # Double quotes do NOT make them literal, so those still count — as does
        # anything unquoted. This is the half that must not regress.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("ls $(echo x)", "cat `whoami`", 'grep -n "`cmd`" f.md',
                    'echo "$(rm x)"', "cat <(ls)", "ls ${HOME}"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "error", cmd)

    def test_which_reports_absence_as_a_conclusive_answer(self) -> None:
        # GNU `which` exits with the number of names it did not find (4 here); the
        # Debian one exits 1. Either way the probe answered, and nothing failed.
        payload = server_bash.bash_run("which nolatex nopdflatex noxelatex nolualatex")
        self.assertEqual(payload["status"], "ok")
        self.assertIn(payload["returncode"], (1, 4))
        self.assertEqual(payload["matches"], 0)
        # grep keeps its stricter rule: 1 is no-match, 2 is a real error.
        self.assertEqual(
            server_bash.bash_run(
                f"grep -n zzzznomatch {self.FIXTURE_DIR}/notes.txt")["status"], "ok")

    def test_outside_executable_is_approvable_not_flatly_refused(self) -> None:
        # An out-of-workspace *file* was refused pending the user's approval while an
        # out-of-workspace *executable* was refused as an unknown command — with a
        # hint telling the agent to stop trying. Same path, same treatment: the
        # program a call runs is judged by confinement, so the user can grant it.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("../outside/x.sh", "/opt/tools/run.sh"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("not approved", payload["error"], cmd)
            self.assertIn("approval", payload["hint"], cmd)
        # ...while a workspace-local one still just runs.
        for cmd in ("./build.sh", "./a.out data.txt"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_shell_interpreter_is_refused_by_path_too(self) -> None:
        # The escape hatch the rule above must not open: an interpreter spelled as a
        # path would otherwise become approvable, and one approved root would restore
        # the arbitrary-nested-command bypass that refusing 'bash' exists to prevent.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("/bin/sh -c 'rm -rf /'", "../outside/bash script.sh", "./sh -c x"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("not available here", payload["error"], cmd)

    def test_program_path_is_an_operand_for_both_sides(self) -> None:
        # The client's gate and the server's guard walk the same extractor, so the
        # program path must appear there or only one side would see it — which is
        # exactly how it ended up unprompted by the client and unapprovable.
        import os
        from mimir.shared.shell.operands import segment_path_operands
        cwd = bash_validation.WORKSPACE_ROOT
        self.assertIn("/opt/tools/run.sh",
                      segment_path_operands(["/opt/tools/run.sh"], cwd))
        self.assertIn(os.path.join(cwd, "a.out"),
                      segment_path_operands(["./a.out", "data.txt"], cwd))
        # A command named plainly is not a path and must not become one.
        self.assertEqual(segment_path_operands(["ls"], cwd), [])

    def test_home_is_inherited_not_pinned_to_the_workspace(self) -> None:
        # Pinning HOME to the workspace detached every tool from the user's own
        # configuration, one silent failure per tool: user site-packages
        # (~/.local/lib) vanished from `python`, pip lost its config and cached into
        # the repo, conda lost ~/.condarc, and TeX stopped finding ~/texmf packages —
        # so a command that works in the user's shell failed under MIMIR. HOME is
        # inherited; what confines a command is the path check on its operands.
        import os
        env = bash_exec.safe_env(bash_validation.WORKSPACE_ROOT)
        self.assertEqual(env["HOME"], os.path.realpath(os.path.expanduser("~")))
        self.assertNotEqual(env["HOME"], bash_validation.WORKSPACE_ROOT)
        # Startup files are what --noprofile/--norc and BASH_ENV are for, and that
        # must not regress now that HOME points at a directory holding real dotfiles.
        self.assertEqual(env["BASH_ENV"], "")

    def test_home_is_reachable_only_with_approval(self) -> None:
        # HOME being inherited must not become a way out of the workspace: a bare
        # 'cd' and 'cd ~' now really do land in the user's home, so they are judged
        # like any other outside destination rather than modelled as a no-op.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("cd", "cd ~", "cd ~ && cat .netrc", "cat ~/.netrc"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "error", cmd)

    def test_there_is_no_working_directory_argument(self) -> None:
        # One way to say "where", not two: every call starts at the workspace root
        # and `cd` moves within it. A second base was only ever a second thing to
        # keep confined.
        import inspect
        params = set(inspect.signature(server_bash.bash_run).parameters)
        # Named for what must stay absent, not for the exact signature: the guarantee
        # is "no second base to confine", which a later parameter (background) does
        # not touch.
        self.assertEqual(params & {"cwd", "chdir", "directory", "workdir", "cd"}, set())
        self.assertIn("command", params)
        self.assertFalse(hasattr(server_bash, "_safe_cwd"))

    def test_search_pattern_is_not_treated_as_a_path(self) -> None:
        # `grep /etc/passwd notes.txt` searches for a *string*; nothing opens
        # /etc/passwd. Treating the pattern as a path refused a legitimate search
        # and (once the client gate existed) asked the user about a file that would
        # never be read. Same for a `sed` script.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("grep /etc/passwd notes.txt", "grep -rn /etc/passwd .",
                    "rg /etc/shadow src", 'sed "s|/etc/passwd|x|" f.txt',
                    "grep -e /etc/passwd notes.txt"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_search_file_operands_are_still_confined(self) -> None:
        # The pattern is skipped, not the files — including the ones that arrive in
        # flag-value position, where the pattern-skipping rule stops looking.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("grep foo /etc/passwd", "rg foo /etc", "sed -n 1p /etc/passwd",
                    "sed -f /etc/s.sed f.txt", "grep -f /etc/patterns f.txt",
                    "rg -f /etc/patterns f.txt"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "error", cmd)

    def test_expanded_path_is_refused_not_guessed(self) -> None:
        # Regression: `module load cuda && cat $CUDA_HOME/version.txt` validated as a
        # harmless relative path (CUDA_HOME unset in the checking process) and then
        # read from the module tree at runtime. The command that runs must be the
        # command that was checked.
        import os
        cwd = bash_validation.WORKSPACE_ROOT
        os.environ.pop("CUDA_HOME", None)
        for cmd in ("module load cuda && cat $CUDA_HOME/version.txt",
                    "cat $HOME/x", "cd $SOMEDIR && ls", "python $X/evil.py",
                    "cp $SRC/a.txt b.txt"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)
            self.assertIn("expansion", payload["error"], cmd)

    def test_expansion_outside_path_position_still_works(self) -> None:
        # The HPC idiom: a module-provided root used as an include/link flag. Nothing
        # is claimed about a flag's value, so there is no divergence to protect from.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("echo $HOME", "gcc -I$CUDA_HOME/include a.c -o a.out",
                    "module load cuda && nvcc -L$CUDA_HOME/lib64 k.cu -o k.out"):
            self.assertEqual(bash_validation.validate_command(cmd, cwd)["status"], "ok", cmd)

    def test_no_classified_command_is_one_the_server_refuses(self) -> None:
        """The classifier's taxonomy and the denylist stay disjoint: no command is both classified
        and refused.
        """
        from mimir.client.guardrails import observations as obs
        from mimir.client.tools.bash_classify import READONLY_KINDS, classify_bash_command
        from mimir.shared.shell.operands import WRITE_VALUE_FLAGS_BY_CMD
        from mimir.shared.shell.vocabulary import (
            DENIED_COMMANDS,
            ENV_MANAGER_COMMANDS,
            EXEC_COMMANDS,
            INSPECT_COMMANDS,
            NEUTRAL_COMMANDS,
            READ_COMMANDS,
            SEARCH_COMMANDS,
            WRITE_COMMANDS,
        )

        categories = {
            **{c: "read" for c in READ_COMMANDS},
            **{c: "search" for c in SEARCH_COMMANDS},
            **{c: "inspect" for c in INSPECT_COMMANDS},
            **{c: "write" for c in WRITE_COMMANDS},
            **{c: "exec" for c in EXEC_COMMANDS},
            **{c: "env" for c in ENV_MANAGER_COMMANDS},
            **{c: "neutral" for c in NEUTRAL_COMMANDS},
            "module": "env",
            "cd": "chdir",
        }
        groups = {
            "EXEC_COMMANDS": set(EXEC_COMMANDS),
            "ENV_MANAGER_COMMANDS": set(ENV_MANAGER_COMMANDS),
            "READ_COMMANDS": set(READ_COMMANDS),
            "SEARCH_COMMANDS": set(SEARCH_COMMANDS),
            "INSPECT_COMMANDS": set(INSPECT_COMMANDS),
            "WRITE_COMMANDS": set(WRITE_COMMANDS),
            "NEUTRAL_COMMANDS": set(NEUTRAL_COMMANDS),
            "WRITE_VALUE_FLAGS_BY_CMD": set(WRITE_VALUE_FLAGS_BY_CMD),
        }
        for name, group in groups.items():
            self.assertEqual(sorted(group & set(DENIED_COMMANDS)), [],
                             f"shell.vocabulary.{name} names commands the bash server "
                             f"refuses to run")
        # The category a command is filed under must agree with how a call to it is
        # actually gated: the side-effect-free categories are exactly the plan-safe ones.
        probe = {"cd": "cd sub", "module": "module avail", "grep": "grep p f.py",
                 "rg": "rg p", "sed": "sed -n 1p f.py", "tr": "tr a b",
                 "mv": "mv a b", "cp": "cp a b", "find": "find . -name x",
                 "date": "date +%F", "hostname": "hostname -f"}
        for command, category in sorted(categories.items()):
            if category == "env":
                continue  # the sub-command decides; covered by its own tests
            cmd = probe.get(command, f"{command} x")
            segments = classify_bash_command(cmd)
            self.assertIsNotNone(segments, f"{cmd!r} classifies as opaque")
            plan_safe = segments[0].kind in READONLY_KINDS
            self.assertEqual(
                plan_safe, category in ("read", "search", "inspect", "neutral", "chdir"),
                f"{command!r} is filed as {category!r} but classifies "
                f"{segments[0].kind!r}")
        # The project-wide validators carry the same invariant, stated in their own
        # comment but never checked: a validator the server refuses (or the
        # classifier cannot tag EXEC) never clears a pending file. `py_compile` runs as
        # `python -m py_compile`, which _exec_head reports as the module name.
        self.assertEqual(
            sorted(obs.shell.PROJECT_VALIDATORS & set(DENIED_COMMANDS)), [],
            "project validators the bash server will not run")
        self.assertEqual(
            sorted(obs.shell.PROJECT_VALIDATORS - set(EXEC_COMMANDS) - {"py_compile"}), [],
            "project validators the classifier does not tag as exec")
        # And the invariant the split into checks-vs-runs added: a head absent from
        # _VALIDATOR_TIER is an execution, for which _bash_validation_scan never reaches
        # the whole-project test — so listing one here is dead weight that reads like a
        # rule. `pytest` and `ctest` sat here unreachable for exactly that reason.
        self.assertEqual(
            sorted(obs.shell.PROJECT_VALIDATORS - set(obs.shell.VALIDATOR_TIER)), [],
            "project checkers absent from _VALIDATOR_TIER are unreachable")

    def test_the_documented_table_is_the_denylist(self) -> None:
        """docs/SERVERS_DETAILED.md's "What is refused" table is the denylist's readable form.

        A denied command missing from it reads as available; prose is not imported, so
        only this keeps it level."""
        doc_path = Path(__file__).resolve().parents[2] / "docs/SERVERS_DETAILED.md"
        text = doc_path.read_text(encoding="utf-8")
        section = text.split("### What is refused, and why", 1)[1].split("\n### ", 1)[0]
        table = "\n".join(line for line in section.splitlines() if line.startswith("|"))
        missing = [
            c for c in sorted(_shell_vocabulary.DENIED_COMMANDS)
            if f"`{c}`" not in table
        ]
        self.assertEqual(missing, [], "denied commands absent from the documented table")

    def test_a_wrapper_is_unwrapped_never_denied(self) -> None:
        """Wrappers are unwrapped, never denied; the wrapper set and the denylist stay disjoint."""
        self.assertEqual(
            sorted(_shell_vocabulary.COMMAND_WRAPPERS & _shell_vocabulary.DENIED_COMMANDS), [],
            "a wrapper is denylisted; it would be refused instead of unwrapped")
        for wrapper in sorted(_shell_vocabulary.COMMAND_WRAPPERS):
            for denied in sorted(_shell_vocabulary.SHELL_INTERPRETERS):
                argv, _ = _shell_vocabulary.unwrap_argv([wrapper, denied, "x"])
                self.assertEqual(argv[0], denied, f"{wrapper} {denied}")

    def test_a_wrapper_cannot_smuggle_a_refused_command(self) -> None:
        """The behaviour the set invariant above protects, spelled out end to end."""
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("timeout 5 bash -c 'echo hi'", "nohup sudo ls",
                    "env A=B sh script.sh", "/usr/bin/timeout 5 /bin/sh -c x",
                    "timeout 5 nohup bash -c x", "xargs -n1 bash",
                    "nice -n 10 sbatch job.sh"):
            with self.subTest(command=cmd):
                self.assertEqual(bash_validation.validate_command(cmd, cwd).get("status"),
                                 "error", f"{cmd!r} smuggled a denied command through")
        # …without costing the ordinary run its own timeout, which is the tool's to set.
        self.assertEqual(
            bash_validation.validate_command("python solver.py", cwd).get("status"), "ok")

    def test_unwrapping_terminates(self) -> None:
        # A chain deeper than the bound stops unwrapping rather than looping, and
        # never loses the head — what is left is still validated.
        argv, wrappers = _shell_vocabulary.unwrap_argv(["timeout", "5"] * 10 + ["ls"])
        self.assertLessEqual(len(wrappers), 4)
        self.assertTrue(argv)

    def test_every_refused_path_is_one_the_user_can_be_asked_about(self) -> None:
        """Every path the guard refuses is one the gate would surface, so the user can grant it."""
        from mimir.client.tools.bash_classify import shell_segments
        from mimir.shared.shell.operands import (
            cd_destination,
            normalize_path_arg,
            segment_path_operands,
        )

        cwd = bash_validation.WORKSPACE_ROOT
        corpus = [
            "ls > /tmp/out.txt",
            "cat < /etc/passwd",
            "cd sub && ls >> /tmp/out.txt",
            "cat /etc/passwd",
            "python /tmp/evil.py",
            "gcc /tmp/x.c -o out.o",
            "cp /etc/hosts here.txt",
            "mv notes.txt /tmp/out.txt",
            "cd /etc && cat passwd",
            "cd .. && ls",
            "./solver.out /etc/secrets",
            "pdflatex /tmp/a.tex",
            "grep foo /etc/passwd",
            "wc -l /etc/passwd",
            "gcc -I$CUDA_HOME/include /tmp/x.c -o a.out",
            "ls && cat /etc/passwd",
            "git config --global user.name x",
            "env A=1 git config --global user.name x",
            "git config --system user.name x",
        ]
        for cmd in corpus:
            payload = bash_validation.validate_command(cmd, cwd)
            if payload["status"] == "ok" or "not approved" not in payload["error"]:
                continue
            refused = payload["error"].split(": ", 1)[1]

            # What the client gate would collect for the same command.
            offered: set[str] = set()
            cursor = cwd
            for segment in shell_segments(cmd, allow_expansion=True) or []:
                argv = segment.argv
                for target in segment.redirect_targets:
                    resolved = normalize_path_arg(target, cursor)
                    if resolved is not None:
                        offered.add(resolved)
                if argv and argv[0] == "cd":
                    cursor = cd_destination(argv, cursor, cwd)
                    offered.add(cursor)
                    continue
                offered.update(segment_path_operands(argv, cursor))
            self.assertIn(refused, offered,
                          f"{cmd!r}: guard refuses {refused} but the gate never offers it")

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_git_config_global_names_the_file_it_writes(self) -> None:
        # Against git itself: the user's file is named when git changes it, and only then.
        from mimir.shared.shell.operands import shared_git_config_written

        commands = [
            "git config --global user.name x", "git config user.name x --global",
            "git config --global --add user.name x", "git -C . config --global user.name x",
            "git config --type bool --global core.bare false",
            "git config --global --unset user.name",
            "git config user.name x", "git config --local user.name x",
            "git config -f own.cfg user.name x", "git config user.name", "git config -l",
            "git config --global user.name", "git config --global --get user.name x",
            "git config --global -l", "git status",
        ]
        for xdg in (False, True):
            for command in commands:
                with self.subTest(command, xdg=xdg), tempfile.TemporaryDirectory() as tmp:
                    tmp = os.path.realpath(tmp)
                    home, repo = os.path.join(tmp, "home"), os.path.join(tmp, "repo")
                    path = os.path.join(home, ".config/git/config" if xdg else ".gitconfig")
                    os.makedirs(os.path.dirname(path))
                    env = {k: v for k, v in os.environ.items()
                           if k != "XDG_CONFIG_HOME" and not k.startswith("GIT_")}
                    env["HOME"] = home
                    subprocess.run(["git", "init", "-q", repo], env=env, check=True)
                    before = "[user]\n\tname = before\n"
                    Path(path).write_text(before, encoding="utf-8")
                    argv = command.split()
                    with mock.patch.dict(os.environ, env, clear=True):
                        named = shared_git_config_written(argv)
                    subprocess.run(argv, cwd=repo, env=env, capture_output=True, check=False)
                    changed = Path(path).read_text(encoding="utf-8") != before
                    self.assertEqual(named, path if changed else None)
        # The verbs of a newer git than the one at hand may be.
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": "/h/cfg"}):
            for command, named in (("git config set --global user.name x", "/h/cfg"),
                                   ("git config unset --global user.name", "/h/cfg"),
                                   ("git config get --global user.name", None),
                                   ("git config set user.name x", None)):
                self.assertEqual(shared_git_config_written(command.split()), named, command)

    def test_tex_toolchain_is_classified_as_a_build(self) -> None:
        # It runs, like anything else; what matters is that it is not read-only, so
        # a document compile is approval-gated and owes a verdict.
        for tool in ("pdflatex", "xelatex", "lualatex", "latexmk", "bibtex",
                     "biber", "makeindex"):
            self.assertEqual(_shell_vocabulary.EXEC_EFFECTS.get(tool), "build", tool)

    def test_tex_shell_escape_is_rejected(self) -> None:
        # \write18 is arbitrary execution outside the validator; every spelling
        # of the flag that re-enables it must be refused.
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("pdflatex -shell-escape main.tex",
                    "pdflatex --shell-escape main.tex",
                    "lualatex -enable-write18 main.tex",
                    "latexmk -pdf -shell-escape main.tex"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "error", cmd)

    def test_tex_normal_invocation_validates(self) -> None:
        cwd = bash_validation.WORKSPACE_ROOT
        for cmd in ("pdflatex main.tex",
                    "pdflatex -interaction=nonstopmode report.tex",
                    "pdflatex main.tex && pdflatex main.tex"):
            payload = bash_validation.validate_command(cmd, cwd)
            self.assertEqual(payload["status"], "ok", cmd)

    def test_tex_source_outside_workspace_is_rejected(self) -> None:
        cwd = bash_validation.WORKSPACE_ROOT
        payload = bash_validation.validate_command("pdflatex /etc/passwd", cwd)
        self.assertEqual(payload["status"], "error")
        self.assertIn("outside workspace", payload["error"])

    def test_proxy_is_passed_through_to_commands(self) -> None:
        # Outbound HTTP here goes through a corporate proxy that curl/wget/pip/git read
        # from the environment. Absent from the minimal env, a network command does not
        # fail — it hangs until its timeout, which cost one install session 180s and any
        # signal about why. Passed through from the ambient env, never synthesized.
        import os
        import unittest.mock
        ambient = {
            "http_proxy": "http://proxy.example:8080",
            "HTTPS_PROXY": "http://proxy.example:8080",
            "no_proxy": "localhost,10.0.0.1",
        }
        with unittest.mock.patch.dict(os.environ, ambient):
            env = bash_exec.safe_env(bash_validation.WORKSPACE_ROOT)
        for name, value in ambient.items():
            self.assertEqual(env[name], value)
        # An unset var stays unset rather than being handed over as an empty string,
        # which curl reads as "no proxy" and would mask the site's own configuration.
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            env = bash_exec.safe_env(bash_validation.WORKSPACE_ROOT)
        self.assertNotIn("http_proxy", env)

    def test_tex_sandbox_is_pinned_in_the_environment(self) -> None:
        # Backstop for the denylisted flags: kpathsea reads these from the env,
        # so \write18 stays off even if the site's texmf.cnf enables it.
        env = bash_exec.safe_env(bash_validation.WORKSPACE_ROOT)
        self.assertEqual(env["shell_escape"], "f")
        self.assertEqual(env["openout_any"], "p")

    @unittest.skipUnless(shutil.which("git"), "git not available on this host")
    def test_bash_run_runs_git(self) -> None:
        # git ran through a dedicated server only because bash refused it; that
        # server is gone, and git is an ordinary approval-gated command here.
        #
        # ``--version`` rather than ``status``: what is under test is that the call is not
        # refused and actually runs, and ``git status`` answers 128 wherever the workspace
        # is not a repository — which failed the test for a reason it does not test. That
        # the validator allows ``git status`` in particular is pinned by
        # test_an_unlisted_command_runs.
        payload = server_bash.bash_run("git --version")
        self.assertEqual(payload["status"], "ok", payload)
        self.assertIn("git version", payload["stdout"])
        self.assertNotIn("refused", payload)
        # And a repository is not required for the command to be allowed through: in a
        # workspace without one, git's own non-zero status is the only thing that differs.
        payload = server_bash.bash_run("git status --short")
        self.assertNotIn("refused", payload)
        self.assertIn(payload.get("returncode"), (0, 128), payload)

    def test_the_timeout_is_clamped_and_the_clamp_is_reported(self) -> None:
        # The ceiling is a real limit the model must be able to see it hit: a silently
        # shortened run reads as a hang. Below it, the call's own value is honoured.
        payload = server_bash.bash_run("pwd", timeout=server_bash._MAX_TIMEOUT + 60)
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(payload["timeout_clamped"])
        self.assertEqual(payload["requested_timeout"], server_bash._MAX_TIMEOUT + 60)
        self.assertNotIn("timeout_clamped", server_bash.bash_run("pwd", timeout=120))
        # And the default is sized for a build or a suite, not for a `ls`.
        self.assertGreaterEqual(server_bash._DEFAULT_TIMEOUT, 30)
        self.assertLessEqual(server_bash._DEFAULT_TIMEOUT, server_bash._MAX_TIMEOUT)


class ReportVerdictTests(unittest.TestCase):
    def test_a_verdict_word_outside_the_three_is_refused(self) -> None:
        payload = server_bash.report_verdict("probably", "residual 3e-4 under the bound")
        self.assertEqual(payload["status"], "error")

    def test_an_empty_reason_is_refused(self) -> None:
        payload = server_bash.report_verdict("pass", "   ")
        self.assertEqual(payload["status"], "error")

    def test_a_reason_naming_what_was_read_is_accepted(self) -> None:
        for reason in (
            "l2_rel=3.1e-4 against the analytic solution, under the 1e-3 bound",
            "energy grows from 1.56 to 4.02 — the absorbing layer reflects",
            "only prints 'Simulation completed.', nothing about correctness",
            "the pulse leaves the domain and the field near the boundary stays flat",
        ):
            payload = server_bash.report_verdict("pass", reason)
            self.assertEqual(payload["status"], "ok", reason)
            self.assertEqual(payload["reason"], reason)

    def test_scope_is_carried_through_verbatim(self) -> None:
        payload = server_bash.report_verdict(
            "fail", "the residual plateaus at 1e-1 instead of falling", " solver.py "
        )
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["run"], "solver.py")

    def test_the_verdict_is_still_case_and_space_tolerant(self) -> None:
        # Declaring the closed set in the schema must not tighten what the body accepts:
        # the enum is a hint the model reads, not a second validator.
        payload = server_bash.report_verdict("  PASS ", "l2_rel=3e-4")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["verdict"], "pass")


class ToolSchemaContractTests(unittest.IsolatedAsyncioTestCase):
    """What a tool promises is declared in its schema, where the model reads it.

    FastMCP builds the schema from the signature alone, so a contract reaches the model
    only through ``Field(...)``.
    """

    async def _schema(self, name: str) -> dict:
        for t in await server_bash.mcp.list_tools():
            if t.name == name:
                return t.inputSchema or {}
        self.fail(f"tool {name} not found")

    async def test_the_verdict_enum_reaches_the_model(self) -> None:
        prop = (await self._schema("report_verdict"))["properties"]["verdict"]
        self.assertEqual(prop.get("enum"), list(server_bash._VERDICT_VALUES))

    async def test_the_enum_is_the_same_list_the_body_enforces(self) -> None:
        # One source: a schema advertising a value the body refuses is worse than none.
        prop = (await self._schema("report_verdict"))["properties"]["verdict"]
        for value in prop["enum"]:
            self.assertEqual(
                server_bash.report_verdict(value, "l2_rel=3e-4")["status"], "ok", value
            )

    async def test_every_parameter_carries_a_description(self) -> None:
        props = (await self._schema("report_verdict"))["properties"]
        for name, prop in props.items():
            self.assertTrue(prop.get("description"), f"{name} has no description")

    async def test_every_op_enum_is_the_list_its_body_enforces(self) -> None:
        """A schema advertising a value the body refuses is worse than no schema.

        Each of these tools dispatches on `op` against a module-level tuple and already
        rejects anything outside it. The tuple is the contract; the
        schema only declares it, so the two can never be allowed to drift.
        """
        import importlib
        cases = [
            ("mimir.servers.external.server_system", {"system": "_SYSTEM_OPS"}),
            ("mimir.servers.utilities.server_strings", {"string_op": "_STRING_OPS"}),
        ]
        checked = 0
        for modname, mapping in cases:
            mod = importlib.import_module(modname)
            for tool in await mod.mcp.list_tools():
                if tool.name not in mapping:
                    continue
                prop = (tool.inputSchema or {})["properties"]["op"]
                self.assertEqual(
                    prop.get("enum"), list(getattr(mod, mapping[tool.name])), tool.name
                )
                self.assertTrue(prop.get("description"), tool.name)
                checked += 1
        self.assertEqual(checked, sum(len(m) for _, m in cases))

    async def test_the_examples_use_the_form_the_interface_accepts(self) -> None:
        # A model emitting JSON arguments cannot use a positional form,
        # `report_verdict("pass", "...")`: it would have to invent the key names.
        doc = server_bash.report_verdict.__doc__ or ""
        self.assertNotIn('report_verdict("', doc)
        self.assertIn('verdict="pass"', doc)


class EveryToolDescribesItsParametersTests(unittest.IsolatedAsyncioTestCase):
    """No tool ships a parameter the model is left to guess at: ``_schema_for_model`` lifts
    each ``Args:`` block into the schema, and every parameter must have one.
    """

    async def test_no_parameter_reaches_the_model_undescribed(self) -> None:
        import glob
        import importlib
        import os
        from mimir.client.integration.server_manager import _schema_for_model

        undescribed, total = [], 0
        # Anchored at this file, not at the current directory: globbing "mimir/servers/…"
        # from anywhere else finds nothing, and resolves ``import mimir.*`` against an
        # installed copy of the package rather than the tree under test.
        repo_root = Path(__file__).resolve().parents[2]
        for path in sorted(glob.glob(str(repo_root / "mimir/servers/*/server_*.py"))):
            modname = str(Path(path).relative_to(repo_root))[:-3].replace(os.sep, ".")
            try:
                mod = importlib.import_module(modname)
            except Exception:
                continue  # a server whose deps are absent here is not this test's subject
            mcp = getattr(mod, "mcp", None)
            if mcp is None:
                continue
            for tool in await mcp.list_tools():
                props = _schema_for_model(tool).get("properties") or {}
                for name, prop in props.items():
                    total += 1
                    if not prop.get("description"):
                        undescribed.append(f"{tool.name}.{name}")
        self.assertGreater(total, 200, "the servers did not load; the sweep proved nothing")
        self.assertEqual(
            undescribed, [],
            "these parameters reach the model with no description — add them to the "
            "tool's Args: block (or a Field(description=...)):\n  "
            + "\n  ".join(undescribed),
        )


class TodoServerTests(unittest.TestCase):
    def setUp(self) -> None:
        # server_todo resolves its file dynamically via _get_todo_file() (session
        # aware), so redirect that rather than a module-level path constant.
        self._orig = server_todo._get_todo_file
        import tempfile, os
        self._tmpdir = tempfile.mkdtemp()
        todo_path = os.path.join(self._tmpdir, "todo_list.md")
        server_todo._get_todo_file = lambda: todo_path

    def tearDown(self) -> None:
        server_todo._get_todo_file = self._orig
        import shutil
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_todo_write_replaces_list(self) -> None:
        payload = server_todo.todo_write(["step one", "step two"])
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["count"], 2)

    def test_todo_read_returns_all_items_as_undone(self) -> None:
        server_todo.todo_write(["a", "b", "c"])
        payload = server_todo.todo_read()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(len(payload["items"]), 3)
        self.assertEqual(payload["pending"], 3)
        self.assertEqual(payload["done"], 0)
        self.assertFalse(payload["items"][0]["done"])

    def test_todo_update_marks_item_done(self) -> None:
        server_todo.todo_write(["x", "y"])
        payload = server_todo.todo_update(0, True)
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(payload["item"]["done"])
        self.assertEqual(payload["pending"], 1)

    def test_todo_update_out_of_range_is_error(self) -> None:
        server_todo.todo_write(["only one"])
        payload = server_todo.todo_update(5, True)
        self.assertEqual(payload["status"], "error")

    def test_todo_update_rewords_item_keeping_its_tick(self) -> None:
        server_todo.todo_write(["x", "y"])
        server_todo.todo_update(0, True)
        payload = server_todo.todo_update(0, text="x, narrowed")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["item"]["text"], "x, narrowed")
        self.assertTrue(payload["item"]["done"])
        self.assertEqual(server_todo.todo_read()["items"][1]["text"], "y")

    def test_todo_update_with_neither_field_is_error(self) -> None:
        server_todo.todo_write(["x"])
        self.assertEqual(server_todo.todo_update(0)["status"], "error")

    def test_todo_update_empty_text_is_error(self) -> None:
        server_todo.todo_write(["x"])
        self.assertEqual(server_todo.todo_update(0, text="  ")["status"], "error")

    def test_todo_write_carries_over_ticks_of_unchanged_steps(self) -> None:
        server_todo.todo_write(["a", "b", "c"])
        server_todo.todo_update(0, True)
        server_todo.todo_update(1, True)
        payload = server_todo.todo_write(["a", "b", "b2 discovered", "c"])
        self.assertEqual(payload["kept_done"], 2)
        items = server_todo.todo_read()["items"]
        self.assertEqual([it["done"] for it in items], [True, True, False, False])
        self.assertEqual(server_todo.todo_read()["pending"], 2)

    def test_todo_write_carries_over_one_tick_per_done_duplicate(self) -> None:
        server_todo.todo_write(["same", "same"])
        server_todo.todo_update(0, True)
        server_todo.todo_write(["same", "same"])
        items = server_todo.todo_read()["items"]
        self.assertEqual([it["done"] for it in items], [True, False])

    def test_todo_write_reworded_step_starts_pending(self) -> None:
        server_todo.todo_write(["a"])
        server_todo.todo_update(0, True)
        server_todo.todo_write(["a, revised"])
        self.assertFalse(server_todo.todo_read()["items"][0]["done"])

    def test_todo_write_empty_clears_list(self) -> None:
        server_todo.todo_write(["old step"])
        server_todo.todo_write([])
        payload = server_todo.todo_read()
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["pending"], 0)


class EnvServerTests(unittest.TestCase):
    """Input-validation contracts for the env-management server.

    These exercise only the rejection/validation paths so the suite never installs
    packages, reaches the network, or creates/destroys real environments.
    """

    def test_pip_install_rejects_illegal_package(self) -> None:
        payload = server_env.env_pip_install("numpy; rm -rf /")
        self.assertEqual(payload["status"], "error")

    def test_pip_install_rejects_empty_packages(self) -> None:
        payload = server_env.env_pip_install("   ")
        self.assertEqual(payload["status"], "error")

    def test_resolve_python_rejects_relative_path(self) -> None:
        _, error = server_env._resolve_python("./bin/python")
        self.assertIsNotNone(error)
        self.assertEqual(error["status"], "error")

    def test_resolve_python_rejects_missing_absolute(self) -> None:
        _, error = server_env._resolve_python("/no/such/python")
        self.assertIsNotNone(error)

    def test_resolve_python_bare_name_uses_server_interpreter(self) -> None:
        exe, error = server_env._resolve_python("python3")
        self.assertIsNone(error)
        self.assertEqual(exe, sys.executable)

    def test_env_create_rejects_name_with_separator(self) -> None:
        payload = server_env.env_create("../escape", kind="venv")
        self.assertEqual(payload["status"], "error")

    def test_env_create_rejects_unknown_kind(self) -> None:
        payload = server_env.env_create("good_name", kind="pipenv")
        self.assertEqual(payload["status"], "error")

    def test_env_delete_refuses_non_venv_directory(self) -> None:
        # A real, existing directory that is not a virtualenv (no pyvenv.cfg).
        payload = server_env.env_delete(str(SERVERS_DIR), kind="venv")
        self.assertEqual(payload["status"], "error")

    def test_looks_like_venv_false_for_plain_dir(self) -> None:
        self.assertFalse(server_env._looks_like_venv(str(SERVERS_DIR)))

class ToolSchemaHonestyTests(unittest.TestCase):
    """A tool's schema advertises only policies that exist."""

    def test_write_file_advertises_no_line_threshold_policy(self) -> None:
        import inspect
        sig = inspect.signature(server_files.write_file)
        self.assertEqual(
            list(sig.parameters), ["path", "content", "overwrite"]
        )
        self.assertNotIn("150", server_files.write_file.__doc__ or "")


class BinaryBodyTests(unittest.TestCase):
    """A fetch that lands on binary bytes does not spend the window on them."""

    def _read(self, decoded: str, content_type: str):
        return server_web._read_body(decoded, content_type, False, "", 0)

    def test_a_pdf_returns_no_body(self) -> None:
        body, note = self._read("%PDF-1.4\n%���\n1 0 obj\n", "application/pdf")
        self.assertEqual(body, "")
        self.assertTrue(note["binary"])
        self.assertIn("binary", note["hint"])

    def test_mislabelled_bytes_are_caught_too(self) -> None:
        _body, note = self._read("MZ\x00\x00\x90\x00", "")
        self.assertTrue(note["binary"])

    def test_a_non_textual_type_is_enough_on_its_own(self) -> None:
        for ctype in ("application/zip", "image/png", "audio/mpeg", "font/woff2"):
            with self.subTest(content_type=ctype):
                _body, note = self._read("whatever the first bytes look like", ctype)
                self.assertTrue(note["binary"])

    def test_textual_application_types_are_not_binary(self) -> None:
        for ctype in ("application/json", "application/xml", "application/ld+json",
                      "application/yaml", "text/csv"):
            with self.subTest(content_type=ctype):
                body, note = self._read('{"a": 1}', ctype)
                self.assertNotIn("binary", note)
                self.assertEqual(body, '{"a": 1}')

    def test_prose_is_untouched(self) -> None:
        text = "Ce rapport présente demo-solver, une méthode de réduction d'ordre."
        body, note = self._read(text, "text/plain")
        self.assertEqual(body, text)
        self.assertNotIn("binary", note)

    def test_a_page_is_still_extracted(self) -> None:
        body, note = self._read("<html><body><p>hello</p></body></html>", "text/html")
        self.assertIn("hello", body)
        self.assertNotIn("binary", note)


if __name__ == "__main__":
    unittest.main()


class NoNetworkTests(unittest.TestCase):
    """A request that reached no server says retrying will not help."""

    def test_a_name_that_does_not_resolve_says_so(self) -> None:
        import socket
        from unittest import mock
        with mock.patch.object(server_web, "_resolve_all_ips",
                               side_effect=socket.gaierror(-3, "Temporary failure")):
            payload = server_web.http_get("https://example.org/page")
        self.assertEqual(payload["status"], "error")
        self.assertIn("retrying will not help", payload["hint"])

    def test_a_refused_address_keeps_its_own_advice(self) -> None:
        payload = server_web.http_get("http://127.0.0.1:9/x")
        self.assertEqual(payload["status"], "error")
        self.assertNotIn("retrying will not help", payload.get("hint", ""))
