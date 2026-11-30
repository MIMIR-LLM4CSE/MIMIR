"""The divert channel: the server's announcement and the client's request, one pair of files.

A request reaches its own run only, channels are per tool, and a missing, stale or
corrupt sidecar leaves a blocking run unchanged.
"""
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

SERVERS_DIR = Path(__file__).resolve().parents[1] / "servers"

from mimir.shared import run_channel as channel

_KEY = "20260101T120000Z-ab12"
# Every case runs against both real channels: the properties below are about the
# mechanism, and a channel that only ever held one tool would not prove it.
_CHANNELS = ("bash_run", "proxy_eval")


class _ChannelFixture(unittest.TestCase):
    """One temp state dir, which the server's end resolves from its environment."""

    def setUp(self) -> None:
        self._state = tempfile.mkdtemp(prefix="mimir-divert-")
        self._orig = os.environ.get("MIMIR_STATE_DIR")
        os.environ["MIMIR_STATE_DIR"] = self._state

    def tearDown(self) -> None:
        if self._orig is None:
            os.environ.pop("MIMIR_STATE_DIR", None)
        else:
            os.environ["MIMIR_STATE_DIR"] = self._orig
        shutil.rmtree(self._state, ignore_errors=True)


class DivertSeamTests(_ChannelFixture):
    """A request reaches its own run, and every failure mode is silent."""

    def test_a_request_reaches_the_run_the_server_announced(self) -> None:
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 4242, "make -j8", "/w", 60.0)
                run = channel.request_divert(ch)
                self.assertIsNotNone(run)
                self.assertEqual(run["job_key"], _KEY)
                self.assertEqual(run["pid"], 4242)
                self.assertTrue(channel.requested(ch, _KEY))

    def test_a_request_is_consumed_once(self) -> None:
        # A second read must not detach whatever runs next.
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                channel.request_divert(ch)
                self.assertTrue(channel.requested(ch, _KEY))
                self.assertFalse(channel.requested(ch, _KEY))

    def test_a_request_naming_another_run_is_left_alone(self) -> None:
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                channel.request_divert(ch)
                self.assertFalse(channel.requested(ch, "20260101T120000Z-ffff"))

    def test_nothing_to_divert_says_so_rather_than_pretending(self) -> None:
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                self.assertIsNone(channel.current_run(ch))
                self.assertIsNone(channel.request_divert(ch))
                self.assertFalse(channel.requested(ch, _KEY))

    def test_publishing_clears_a_request_left_by_an_earlier_run(self) -> None:
        # The race this exists for: the click lands just after its target finished.
        # Left in place, the request would detach the next command the agent ran.
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                channel.request_divert(ch)
                channel.clear(ch, _KEY)
                other = "20260101T120001Z-cd34"
                channel.publish(ch, other, 2, "y", "/w", 60.0)
                self.assertFalse(channel.requested(ch, other))

    def test_a_stale_request_is_not_honoured(self) -> None:
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                channel.request_divert(ch)
                path = os.path.join(channel._dir(ch), "divert")
                old = time.time() - channel._STALE_S - 30
                os.utime(path, (old, old))
                self.assertFalse(channel.requested(ch, _KEY))
                self.assertFalse(os.path.exists(path))

    def test_clear_leaves_another_run_s_announcement_standing(self) -> None:
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                channel.clear(ch, "20260101T120000Z-ffff")
                self.assertIsNotNone(channel.current_run(ch))

    def test_every_read_is_fail_open_on_a_corrupt_sidecar(self) -> None:
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                os.makedirs(channel._dir(ch), exist_ok=True)
                with open(os.path.join(channel._dir(ch), "current.json"), "w") as fh:
                    fh.write("{not json")
                self.assertIsNone(channel.current_run(ch))
                self.assertIsNone(channel.request_divert(ch))
                self.assertFalse(channel.requested(ch, _KEY))
                channel.clear(ch, _KEY)  # must not raise


class ChannelIsolationTests(_ChannelFixture):
    """One tool's channel must be invisible to another's.

    The whole point of keying by tool: sharing one channel has a click on a proxy row
    write into the shell's channel and detach whatever the shell happens to be running.
    """

    def test_a_request_on_one_channel_does_not_reach_another(self) -> None:
        a, b = _CHANNELS
        channel.publish(a, _KEY, 1, "x", "/w", 60.0)
        channel.publish(b, _KEY, 2, "y", "/w", 60.0)
        channel.request_divert(a)
        self.assertFalse(channel.requested(b, _KEY))
        self.assertTrue(channel.requested(a, _KEY))

    def test_publishing_on_one_channel_does_not_clear_another_s_request(self) -> None:
        a, b = _CHANNELS
        channel.publish(a, _KEY, 1, "x", "/w", 60.0)
        channel.request_divert(a)
        channel.publish(b, "other", 2, "y", "/w", 60.0)
        self.assertTrue(channel.requested(a, _KEY))

    def test_one_channel_s_announcement_is_not_the_other_s(self) -> None:
        a, b = _CHANNELS
        channel.publish(a, _KEY, 1, "x", "/w", 60.0)
        self.assertIsNotNone(channel.current_run(a))
        self.assertIsNone(channel.current_run(b))


class PhaseUpdateTests(_ChannelFixture):
    """``update`` refreshes what the run is doing, and nothing else."""

    def test_a_phase_reaches_the_client(self) -> None:
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                channel.update(ch, _KEY, phase="building (1/2)", percent=34.0)
                run = channel.current_run(ch)
                self.assertEqual(run["phase"], "building (1/2)")
                self.assertEqual(run["percent"], 34.0)

    def test_a_phase_for_another_run_is_ignored(self) -> None:
        # A late tick from a wait loop whose run already ended must not relabel the
        # run that took its place.
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                channel.update(ch, "someone-else", phase="wrong")
                self.assertEqual(channel.current_run(ch)["phase"], "")

    def test_updating_does_not_consume_a_pending_divert(self) -> None:
        # The click lands between two ticks of the wait loop. If `update` cleared the
        # request the way `publish` does, the divert would be silently dropped.
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                channel.request_divert(ch)
                channel.update(ch, _KEY, phase="still going", percent=50.0)
                self.assertTrue(channel.requested(ch, _KEY))

    def test_updating_an_absent_channel_is_silent(self) -> None:
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.update(ch, _KEY, phase="nobody is listening")
                self.assertIsNone(channel.current_run(ch))

    def test_percent_is_dropped_when_a_tick_no_longer_has_one(self) -> None:
        # Build ends, measurement begins: the bar must go away rather than freeze at
        # whatever the compiler last said.
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                channel.update(ch, _KEY, phase="building", percent=80.0)
                channel.update(ch, _KEY, phase="case a (1/2)")
                run = channel.current_run(ch)
                self.assertEqual(run["phase"], "case a (1/2)")
                self.assertIsNone(run["percent"])


class DeadServerTests(_ChannelFixture):
    """An announcement outlives the server that made it; the client must notice."""

    def test_an_announcement_from_a_dead_server_reads_as_absent(self) -> None:
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                channel.publish(ch, _KEY, 1, "x", "/w", 60.0)
                path = os.path.join(channel._dir(ch), "current.json")
                import json
                run = json.load(open(path))
                # A pid that cannot be running: above the kernel's own ceiling.
                run["server_pid"] = 4_294_967_294
                with open(path, "w") as fh:
                    json.dump(run, fh)
                self.assertIsNone(channel.current_run(ch))
                self.assertIsNone(channel.request_divert(ch))

    def test_an_announcement_with_no_server_pid_is_accepted(self) -> None:
        # Fail-open: the field is the improvement, not the precondition.
        for ch in _CHANNELS:
            with self.subTest(channel=ch):
                os.makedirs(channel._dir(ch), exist_ok=True)
                import json
                with open(os.path.join(channel._dir(ch), "current.json"), "w") as fh:
                    json.dump({"job_key": _KEY, "pid": 1}, fh)
                self.assertIsNotNone(channel.current_run(ch))


if __name__ == "__main__":
    unittest.main()


class StopTests(_ChannelFixture):
    """A Stop travels the same channel as a divert, and says which it is."""

    def test_the_request_says_what_is_asked(self) -> None:
        channel.publish("bash_run", _KEY, 4242, "make", "/w", 60.0)
        channel.request_divert("bash_run", ask="cancel")
        self.assertEqual(channel.requested("bash_run", _KEY), "cancel")
        channel.request_divert("bash_run")
        self.assertEqual(channel.requested("bash_run", _KEY), "divert")
        self.assertIsNone(channel.requested("bash_run", _KEY))

    def test_a_sub_agent_stopped_has_its_command_stopped_too(self) -> None:
        import types
        from mimir.servers.agent_state.subagent.outcome import abandon_child
        import threading

        os.environ["MIMIR_SESSION_ID"] = "child-1"
        self.addCleanup(os.environ.pop, "MIMIR_SESSION_ID", None)
        channel.publish("bash_run", _KEY, 4242, "make", "/w", 60.0)
        agent = types.SimpleNamespace(session_id="child-1",
                                      turn=types.SimpleNamespace(cancel_flag=threading.Event()))
        child = {"agent": agent}
        abandon_child(child, stopped=True)
        self.assertTrue(agent.turn.cancel_flag.is_set())
        self.assertEqual(channel.requested("bash_run", _KEY), "cancel")
