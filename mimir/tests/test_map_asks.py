"""What the code map asks the model: the proxy server words it as MCP prompts, its state
offers them as actions, and the harness asks only what was offered."""
from __future__ import annotations

import asyncio
import json
import tempfile
import types
import unittest
from unittest import mock

from mcp.shared.memory import create_connected_server_and_client_session as connected

from mimir.client.ui.ws.connection.panel_actions import offered_calls, offered_prompts, prompt_offered
from mimir.client.ui.ws.worker.panel import get_prompt
from mimir.servers.proxy._lib import requests
from mimir.servers.proxy._lib.store import Store
from mimir.servers.proxy._ops import asks
from mimir.servers.proxy._ops.code_map import tab
from mimir.shared import state


def _draft(**over) -> dict:
    return {"token": "tok123", "mode": "try", "kind": "method", "idea": " multigrid instead of Jacobi ",
            "targets": [{"file": "pkg/solver.py", "function": "relax", "line": 12, "share": 0.3}],
            "variants": ["V-cycle", "W-cycle"], **over}


class WordingTests(unittest.TestCase):
    def test_a_request_names_its_targets_its_variants_and_the_call_that_records_it(self) -> None:
        text = asks.open_request(**_draft())
        self.assertIn("Request from the code map (token tok123): try — numerical method.", text)
        self.assertIn("- pkg/solver.py: relax (line 12), 30% of the baseline's time", text)
        self.assertIn("1. V-cycle\n2. W-cycle", text)
        # The share is the map's, not the request's.
        self.assertIn("proxy_request(op='open', token=\"tok123\", mode=\"try\", kind=\"method\", "
                      "targets=[{\"file\":\"pkg/solver.py\",\"function\":\"relax\",\"line\":12}], "
                      "idea=\"multigrid instead of Jacobi\", variants=[\"V-cycle\",\"W-cycle\"])", text)
        self.assertNotIn("External code", text)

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
        self.assertIn("proxy_merge(op='plan', proxies=['pa', 'pb'])", asks.merge_proxies(["pa", "pb"]))
        self.assertIn("proxy_eval(op='reset_to_request', request_id='R3')", asks.try_request("R3"))
        self.assertIn("proxy_request(op='update', request_id='R3', status='dropped'", asks.drop_request("R3"))
        self.assertIn("proxy_name='mesh'", asks.profile_session("mesh"))
        self.assertNotIn("proxy_name", asks.profile_session())

    def test_every_kind_has_its_words(self) -> None:
        self.assertEqual(set(asks.KIND_WORDS), set(requests.KINDS))


class PublishedTests(unittest.TestCase):
    def test_the_server_publishes_them_and_words_them_from_strings(self) -> None:
        from mimir.servers.proxy.server_proxy import mcp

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
    def setUp(self) -> None:
        self.st = Store.at(tempfile.mkdtemp())

    def test_a_request_is_offered_even_with_no_session(self) -> None:
        with mock.patch.object(tab, "proxies", return_value=[]), mock.patch.object(tab, "trees", return_value=[]):
            self.assertEqual(tab.answer(self.st), {"actions": [asks.offer("request", "open_request")]})
        self.assertEqual([a["id"] for a in tab.asks_for(["pa"])], ["request", "profile"])
        self.assertEqual([a["id"] for a in tab.asks_for(["pa", "pb"])], ["request", "profile", "merge"])

    def test_a_request_offers_what_its_status_allows(self) -> None:
        def ids(**row) -> list:
            return [(a["id"], a["args"]) for a in tab.request_actions({"id": "R3", **row})]
        self.assertEqual(ids(mode="study", status="proposed"),
                         [("try", {"request_id": "R3"}), ("drop", {"request_id": "R3"})])
        self.assertEqual(ids(mode="try", status="trying"), [("drop", {"request_id": "R3"})])
        self.assertEqual(ids(mode="try", status="done"), [])

    def test_a_forecast_offers_to_merge_every_proxy_ticked_even_one_refused(self) -> None:
        told = {"sources": [{"proxy": "pa"}], "refused": [{"proxy": "pz", "why": "no run accepted"}], "pairs": []}
        with mock.patch.object(tab, "proxies", return_value=["pa", "pz"]), \
             mock.patch.object(tab, "_line", side_effect=lambda st, n: {"name": n}), \
             mock.patch.object(tab, "merged", return_value={"steps": []}), \
             mock.patch.object(tab.merge_sources, "forecast", return_value=told):
            out = tab.answer(self.st, selected=["pa", "pz"])
        self.assertEqual(out["forecast"]["actions"],
                         [asks.offer("merge", "merge_proxies", proxies=["pa", "pz"])])

    def test_a_prompt_is_no_call(self) -> None:
        tree = {"actions": [asks.offer("drop", "drop_request", request_id="R3")]}
        self.assertEqual(offered_calls(tree), set())
        self.assertEqual(offered_prompts([tree]), [{"prompt": "drop_request", "args": {"request_id": "R3"}}])


class HarnessTests(unittest.TestCase):
    def test_the_reader_fills_what_the_state_left_open(self) -> None:
        offers = [{"prompt": "drop_request", "args": {"request_id": "R3"}}, {"prompt": "open_request", "args": {}}]
        self.assertTrue(prompt_offered(offers, "drop_request", {"request_id": "R3"}))
        self.assertFalse(prompt_offered(offers, "drop_request", {"request_id": "R4"}))
        self.assertTrue(prompt_offered(offers, "open_request", {"idea": "anything"}))
        self.assertFalse(prompt_offered(offers, "merge_proxies", {}))

    def test_it_asks_the_server_publishing_the_state_and_sends_structure_as_json(self) -> None:
        got: list = []

        async def get(name, args):
            got.append((name, args))
            text = types.SimpleNamespace(text="the ask")
            return types.SimpleNamespace(messages=[types.SimpleNamespace(content=text)])
        agent = types.SimpleNamespace(
            resources={state.uri("optimisation.steps"): {"state": "mimir.optimisation.steps/1", "session": "proxy"}},
            sessions={"proxy": types.SimpleNamespace(get_prompt=get)})
        text = asyncio.run(get_prompt(agent, "optimisation.steps", "merge_proxies",
                                      {"proxies": ["pa", "pb"], "note": "x", "gone": None}))
        self.assertEqual(text, "the ask")
        self.assertEqual(got, [("merge_proxies", {"proxies": '["pa", "pb"]', "note": "x"})])
        self.assertIsNone(asyncio.run(get_prompt(agent, "cluster", "merge_proxies", {})))


if __name__ == "__main__":
    unittest.main()
