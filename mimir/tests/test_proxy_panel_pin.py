"""The optimisation state follows the proxy the reader pinned, else the only one; no run
moves it."""

import os
import tempfile
import unittest
from unittest import mock

from mimir.servers.proxy._lib.procs import new_run_dir, update_opt_active_link
from mimir.servers.proxy._lib.store import Store
from mimir.servers.proxy._ops import panel
from mimir.shared.atomic import write_json


class _Store(unittest.TestCase):
    """A proxy_bench of its own, with two proxies initialised in it."""

    NAMES = ("a", "b")

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.st = Store.at(tmp.name)
        for name in self.NAMES:
            write_json(self.st.opt_config_file(name), {"proxy_name": name, "benchmark_name": "bench"})

    def launch(self, name: str, at: float, by: str = "conv") -> None:
        """A run of *name* started at *at* by session *by*."""
        with mock.patch.dict(os.environ, {"MIMIR_SESSION_ID": by}):
            run_dir = new_run_dir(self.st.opt_session_runs_dir(name))
        with open(os.path.join(run_dir, "start_time"), "w") as fh:
            fh.write(str(at))
        update_opt_active_link(self.st, name, run_dir)

    def shown(self, picked: str = "") -> dict:
        return panel.report(self.st, picked)


class PinTests(_Store):
    def test_without_a_pin_none_is_followed(self) -> None:
        out = self.shown()
        self.assertEqual((out["selected"], out["pinned"]), ("", False))
        self.assertNotIn("session", out)

    def test_runs_do_not_pick_for_the_reader(self) -> None:
        """Whichever session launched them: what is followed changes when the reader pins."""
        self.launch("b", 1200)
        self.launch("b", 1300, by="conv/subagents/c1")
        self.assertNotIn("session", self.shown())

    def test_a_pinned_proxy_stays_whatever_runs(self) -> None:
        self.launch("a", 1200)
        out = self.shown("b")
        self.assertEqual((out["selected"], out["session"]["name"]), ("b", "b"))
        self.assertIn("state", out["session"])


class ChoiceTests(_Store):
    def test_every_session_may_be_followed_and_the_pick_is_echoed(self) -> None:
        out = self.shown("b")
        self.assertEqual([x["pick"] for x in out["sessions"]], ["a", "b"])
        self.assertEqual((out["selected"], out["pinned"]), ("b", True))

    def test_a_pick_that_is_no_session_follows_none(self) -> None:
        out = self.shown("gone")
        self.assertEqual((out["selected"], out["pinned"]), ("", False))


class OneSessionTests(_Store):
    NAMES = ("a",)

    def test_one_session_is_followed_without_a_pin(self) -> None:
        out = self.shown()
        self.assertEqual((out["selected"], out["pinned"]), ("a", False))
        self.assertEqual(out["session"]["name"], "a")


if __name__ == "__main__":
    unittest.main()
