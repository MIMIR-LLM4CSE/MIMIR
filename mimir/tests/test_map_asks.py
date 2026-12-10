"""What the code map asks the model: the lab server words it as MCP prompts, the bench.map
state offers them as actions, and the harness asks only what was offered."""
from __future__ import annotations

import asyncio
import json
import tempfile
import types
import unittest

from mcp.shared.memory import create_connected_server_and_client_session as connected

from mimir.client.ui.ws.connection.panel_actions import offered_calls, offered_prompts, prompt_offered
from mimir.client.ui.ws.worker.panel import get_prompt
from mimir.servers.lab import asks
from mimir.shared import state
from mimir.shared.bench import lab, mapview
from mimir.shared.bench.store import BenchStore


def _draft(**over) -> dict:
    return {"token": "tok123", "mode": "try", "kind": "method", "idea": " multigrid instead of Jacobi ",
            "targets": [{"file": "pkg/solver.py", "function": "relax", "line": 12, "share": 0.3}],
            "variants": ["V-cycle", "W-cycle"], "bench": "kern", **over}


class WordingTests(unittest.TestCase):
    def test_a_request_names_its_targets_its_variants_and_the_call_that_records_it(self) -> None:
        text = asks.open_request(**_draft())
        self.assertIn("Request from the code map (token tok123): try — numerical method.", text)
        self.assertIn("- pkg/solver.py: relax (line 12), 30% of the baseline's time", text)
        self.assertIn("1. V-cycle\n2. W-cycle", text)
        # The share is the map's, not the request's.
        self.assertIn("lab_map(op='open', name=\"kern\", token=\"tok123\", mode=\"try\", kind=\"method\", "
                      "targets=[{\"file\":\"pkg/solver.py\",\"function\":\"relax\",\"line\":12}], "
                      "idea=\"multigrid instead of Jacobi\", variants=[\"V-cycle\",\"W-cycle\"])", text)
        self.assertNotIn("External code", text)
        self.assertIn("set one up first", asks.open_request(**_draft(bench="")))

    def test_the_source_only_for_external_code_and_a_study_changes_no_file(self) -> None:
        ext = asks.open_request(**_draft(kind="external", source="petsc4py", mode="study"))
        self.assertIn("External code: petsc4py", ext)
        self.assertIn("Study only: change no file.", ext)
        self.assertNotIn("petsc4py", asks.open_request(**_draft(source="petsc4py")))

    def test_what_the_map_found_for_a_refactor(self) -> None:
        text = asks.open_request(**_draft(kind="refactor", targets=[{"all": True}],
                                          findings=["module cycle: a → b → a"]))
        self.assertIn("- the whole code", text)
        self.assertIn("What the map finds there:\n- module cycle: a → b → a", text)
        self.assertNotIn("What the map finds", asks.open_request(**_draft(findings=["x"])))

    def test_text_as_typed_in_the_call(self) -> None:
        self.assertIn('idea="multigrille à Jacobi"', asks.open_request(**_draft(idea="multigrille à Jacobi")))

    def test_merge_try_drop_and_profile(self) -> None:
        self.assertIn("benches=['ka', 'kb']", asks.merge_benches(["ka", "kb"]))
        self.assertIn("bench_decide(name='kern', action='revert')", asks.try_request("kern", "R3"))
        self.assertIn("lab_map(op='update', name='kern', request='R3', status='dropped'",
                      asks.drop_request("kern", "R3"))
        self.assertIn("name='mesh'", asks.profile_bench("mesh"))

    def test_every_kind_has_its_words(self) -> None:
        self.assertEqual(set(asks.KIND_WORDS), set(lab.KINDS))


class PublishedTests(unittest.TestCase):
    def test_the_server_publishes_them_and_words_them_from_strings(self) -> None:
        from mimir.servers.lab.server_lab import mcp

        async def run() -> tuple[set[str], str]:
            async with connected(mcp._mcp_server) as client:
                names = {p.name for p in (await client.list_prompts()).prompts}
                got = await client.get_prompt("open_request", {
                    k: v if isinstance(v, str) else json.dumps(v) for k, v in _draft().items()})
                return names, got.messages[0].content.text
        names, text = asyncio.run(run())
        self.assertEqual(names, {f.__name__ for f in asks.PROMPTS})
        self.assertEqual(text, asks.open_request(**_draft()))


class OfferTests(unittest.TestCase):
    def test_a_request_is_offered_even_with_no_bench(self) -> None:
        store = BenchStore(tempfile.mkdtemp())
        self.assertEqual(mapview.answer(store)["actions"], [mapview.offer("request", "open_request")])
        self.assertEqual([a["id"] for a in mapview.asks_for(["ka"])], ["request", "profile"])
        self.assertEqual([a["id"] for a in mapview.asks_for(["ka", "kb"])], ["request", "profile", "merge"])

    def test_every_prompt_offered_is_one_the_lab_publishes(self) -> None:
        offered = {a["prompt"] for a in mapview.asks_for(["ka", "kb"])} | {"try_request", "drop_request"}
        self.assertLessEqual(offered, {f.__name__ for f in asks.PROMPTS})

    def test_a_prompt_is_no_call(self) -> None:
        tree = {"actions": [mapview.offer("drop", "drop_request", bench="kern", request_id="R3")]}
        self.assertEqual(offered_calls(tree), set())
        self.assertEqual(offered_prompts([tree]),
                         [{"prompt": "drop_request", "args": {"bench": "kern", "request_id": "R3"}}])


class HarnessTests(unittest.TestCase):
    def test_the_reader_fills_what_the_state_left_open(self) -> None:
        offers = [{"prompt": "drop_request", "args": {"request_id": "R3"}}, {"prompt": "open_request", "args": {}}]
        self.assertTrue(prompt_offered(offers, "drop_request", {"request_id": "R3"}))
        self.assertFalse(prompt_offered(offers, "drop_request", {"request_id": "R4"}))
        self.assertTrue(prompt_offered(offers, "open_request", {"idea": "anything"}))
        self.assertFalse(prompt_offered(offers, "merge_benches", {}))

    def test_it_asks_the_server_publishing_the_state_and_sends_structure_as_json(self) -> None:
        got: list = []

        async def get(name, args):
            got.append((name, args))
            text = types.SimpleNamespace(text="the ask")
            return types.SimpleNamespace(messages=[types.SimpleNamespace(content=text)])
        agent = types.SimpleNamespace(
            resources={state.uri("bench.map"): {"state": "mimir.bench.map/1", "session": "lab"}},
            sessions={"lab": types.SimpleNamespace(get_prompt=get)})
        text = asyncio.run(get_prompt(agent, "bench.map", "merge_benches",
                                      {"benches": ["ka", "kb"], "note": "x", "gone": None}))
        self.assertEqual(text, "the ask")
        self.assertEqual(got, [("merge_benches", {"benches": '["ka", "kb"]', "note": "x"})])
        self.assertIsNone(asyncio.run(get_prompt(agent, "cluster", "merge_benches", {})))


if __name__ == "__main__":
    unittest.main()
