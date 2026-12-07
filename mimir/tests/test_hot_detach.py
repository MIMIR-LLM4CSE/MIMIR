"""Letting the server go on without the window that started it.

The process protects itself from the closed stdout pipe (SIGPIPE) when the user
leaves; the tests run the real system calls.
"""
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest

from mimir.client.ui.ws.process import detach as detach_mod
from mimir.tests.support.state import pin_state_dir


def _run_child(body: str, tmp: str) -> dict:
    """Run *body* in a fresh interpreter and return the dict it wrote to RESULT.

    A file rather than an inherited descriptor: ``pass_fds`` keeps a descriptor's own
    number, so writing to a hardcoded fd 3 reads whatever happens to be there. A path is
    also what survives this module's whole point, which is re-pointing the child's fds.
    """
    result = os.path.join(tmp, "result.json")
    script = (
        f"import json, os, sys\n"
        f"sys.path.insert(0, {json.dumps(os.getcwd())})\n"
        f"RESULT = {json.dumps(result)}\n"
        f"from mimir.client.ui.ws.process import detach as d\n"
        + body
    )
    proc = subprocess.run([sys.executable, "-c", script],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(f"child failed: {proc.stderr}")
    with open(result, encoding="utf-8") as fh:
        return json.loads(fh.read())


class RedirectTests(unittest.TestCase):
    """The half that decides whether the process lives."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_the_log_is_named_by_pid_so_two_never_collide(self):
        a = detach_mod.log_path(self._tmp.name, 111)
        b = detach_mod.log_path(self._tmp.name, 222)
        self.assertNotEqual(a, b)
        self.assertTrue(a.endswith("server-111.log"))
        self.assertEqual(os.path.dirname(a), os.path.join(self._tmp.name, "logs"))

    def test_output_really_follows_the_descriptors_in_a_child_process(self):
        # In a subprocess, because dup2 on fd 1 is not something to do to the test
        # runner. This is the claim the whole feature rests on: after the redirect,
        # writes through `sys.stdout` land in the file rather than on the old fd.
        result = os.path.join(self._tmp.name, "result.json")
        script = (
            f"import json, os, sys\n"
            f"sys.path.insert(0, {json.dumps(os.getcwd())})\n"
            f"from mimir.client.ui.ws.process import detach as d\n"
            f'print("before the redirect")\n'
            f"info = d.detach({json.dumps(self._tmp.name)})\n"
            f'print("after the redirect")\n'
            f'sys.stderr.write("stderr too\\n")\n'
            f"sys.stdout.flush(); sys.stderr.flush()\n"
            f"open({json.dumps(result)}, 'w').write(json.dumps(info))\n"
        )
        proc = subprocess.run([sys.executable, "-c", script],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(result, encoding="utf-8") as fh:
            info = json.loads(fh.read())

        # What the parent's pipe saw: only what was written before the redirect.
        self.assertIn("before the redirect", proc.stdout)
        self.assertNotIn("after the redirect", proc.stdout)

        # And the file has the rest, with the banner that says what it is.
        self.assertTrue(info["redirected"])
        with open(info["log"], encoding="utf-8") as fh:
            logged = fh.read()
        self.assertIn("detached; output continues here", logged)
        self.assertIn("after the redirect", logged)
        self.assertIn("stderr too", logged)

    def test_the_process_survives_writing_after_its_reader_is_gone(self):
        # The failure this exists to prevent, run for real: the parent closes the pipe,
        # and the child keeps writing. Undetached that is a SIGPIPE.
        script = f"""
import os, sys, time
sys.path.insert(0, {json.dumps(os.getcwd())})
from mimir.client.ui.ws.process import detach as d
d.detach({json.dumps(self._tmp.name)})
# The reader is gone by now; an un-redirected write here would end the process.
for i in range(200):
    print("still here", i)
sys.stdout.flush()
open({json.dumps(os.path.join(self._tmp.name, "survived"))}, "w").write("yes")
"""
        proc = subprocess.Popen([sys.executable, "-c", script],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        proc.stdout.close()          # the extension host going away
        proc.wait(timeout=30)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(os.path.exists(os.path.join(self._tmp.name, "survived")))
        proc.stderr.close()

    def test_a_second_detachment_appends_rather_than_truncating(self):
        # A server can detach, be re-attached to, and detach again; all of it is one
        # run's log.
        script = f"""
import sys
sys.path.insert(0, {json.dumps(os.getcwd())})
from mimir.client.ui.ws.process import detach as d
d.detach({json.dumps(self._tmp.name)})
print("first")
d.detach({json.dumps(self._tmp.name)})
print("second")
sys.stdout.flush()
"""
        proc = subprocess.run([sys.executable, "-c", script],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        logs = os.listdir(os.path.join(self._tmp.name, "logs"))
        with open(os.path.join(self._tmp.name, "logs", logs[0]), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("first", text)
        self.assertIn("second", text)

    def test_an_unwritable_log_dir_is_reported_not_raised(self):
        # Reported so the caller can say the detachment did not take, rather than the
        # WS loop dying on it.
        blocked = os.path.join(self._tmp.name, "file-not-a-dir")
        with open(blocked, "w") as fh:
            fh.write("x")
        self.assertFalse(detach_mod._redirect_output(os.path.join(blocked, "x.log")))


class LeaveProcessGroupTests(unittest.TestCase):
    """The insurance half: best effort, and never allowed to cancel the rest."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_setsid_succeeds_for_a_child_that_is_not_a_group_leader(self):
        # Which is exactly what `cp.spawn()` without `detached: true` produces: the
        # child inherits its parent's group, so it is not that group's leader.
        info = _run_child(
            "before = (os.getpid() == os.getpgid(0))\n"
            "ok = d._leave_process_group()\n"
            "open(RESULT, 'w').write(json.dumps("
            "{'was_leader': before, 'setsid': ok, 'sid': os.getsid(0), "
            "'pid': os.getpid()}))\n",
            self._tmp.name)
        self.assertFalse(info["was_leader"], "the fixture did not build a non-leader")
        self.assertTrue(info["setsid"])
        self.assertEqual(info["sid"], info["pid"], "setsid makes it its own session")

    def test_a_group_leader_is_declined_without_raising(self):
        # The normal state for a server started from a shell, and harmless: there is no
        # controlling terminal behind the extension host, so no group-wide SIGHUP is
        # coming either way.
        info = _run_child(
            "os.setsid()                     # become a leader first\n"
            "ok = d._leave_process_group()   # now it must decline, not raise\n"
            "open(RESULT, 'w').write(json.dumps({'setsid': ok}))\n",
            self._tmp.name)
        self.assertFalse(info["setsid"])

    def test_a_declined_setsid_does_not_cancel_the_detachment(self):
        # The essential half is the fds; the group is insurance. A detachment reported
        # as failed because the insurance failed would be a regression.
        # RESULT is written before the redirect takes the fds, so the assertion does
        # not depend on the thing under test having worked.
        info = _run_child(
            "import tempfile\n"
            "os.setsid()\n"
            "info = d.detach(tempfile.mkdtemp())\n"
            "open(RESULT, 'w').write(json.dumps("
            "{'redirected': info['redirected'], 'setsid': info['setsid']}))\n",
            self._tmp.name)
        self.assertFalse(info["setsid"])
        self.assertTrue(info["redirected"])


class ComingBackToARunTests(unittest.IsolatedAsyncioTestCase):
    """A window opening onto a run that never stopped takes the server back: the claim is
    dropped, so closing the window ends the run.

    The approval level of a worker rebuilt in the absence is shown, as information only.
    """

    def setUp(self) -> None:
        from mimir.client.ui.ws.connection.connection import Connection
        from mimir.tests.support.pools import FakePool

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        pin_state_dir(self, self._tmp.name)

        self.sent: list[dict] = []

        class _WS:
            async def send(_self, payload):
                self.sent.append(json.loads(payload))

        class _Worker:
            def __init__(self) -> None:
                self.mode = "manual"

            def apply_setting(self, name, value):
                self.mode = value
                return ""

            def setting(self, name, default=None):
                return self.mode

        self.sess = Connection(_WS(), FakePool(_Worker(), active="s1"))
        self.sess.view.active_session_id = "s1"
        self.sess.screen.apply_setting = lambda name, *args: None

    def _detached_at(self, level: str, sessions: list[str] | None = None) -> None:
        from mimir.client.ui.ws.process import registry as server_registry
        server_registry.publish(url="ws://127.0.0.1:1", host="127.0.0.1", port=1,
                                model="m")
        server_registry.claim(sessions or ["s1"], level, log=None)

    def _notice(self) -> dict | None:
        found = [m for m in self.sent if m.get("type") == "command_output"]
        return found[0] if found else None

    async def test_it_says_what_the_run_is_under(self):
        self._detached_at("auto_all")
        await self.sess.detach.restore_detached_autonomy()
        self.assertIn("auto_all", (self._notice() or {}).get("title", ""))

    async def test_it_is_informative_rather_than_a_warning(self):
        # The tone is the whole of this: `warn` draws a badge and a coloured border,
        # which is the vocabulary of something to deal with.
        self._detached_at("auto_all")
        await self.sess.detach.restore_detached_autonomy()
        self.assertEqual((self._notice() or {}).get("tone"), "quiet")

    async def test_it_is_not_kept_in_the_conversation(self):
        # It describes this attachment, not anything that happened in the chat. Stored,
        # it is replayed on every load — and a conversation rejoined twenty times opens
        # on twenty copies of it, each claiming to be now.
        self._detached_at("auto_all")
        await self.sess.detach.restore_detached_autonomy()
        self.assertTrue((self._notice() or {}).get("transient"))

    async def test_it_does_not_explain_a_control_already_on_screen(self):
        self._detached_at("auto")
        await self.sess.detach.restore_detached_autonomy()
        self.assertEqual((self._notice() or {}).get("note", ""), "")

    async def test_the_level_still_reaches_the_panel_and_the_agents(self):
        # The notice is chrome; this is the part that must not be lost with it.
        self._detached_at("auto")
        await self.sess.detach.restore_detached_autonomy()
        modes = [m for m in self.sent if m.get("type") == "approval_mode"]
        self.assertEqual([m["mode"] for m in modes], ["auto"])

    async def test_manual_names_no_level_but_still_says_who_owns_it(self):
        # Nothing was approving anything on its own, so there is no level to report.
        # What there is to report is the ownership: the run survived one absence and
        # will not survive the next unless the user asks again, and that is the half
        # whose silence let a window be closed on a run believed immortal.
        self._detached_at("manual")
        await self.sess.detach.restore_detached_autonomy()
        title = (self._notice() or {}).get("title", "")
        self.assertIn("closing this window now stops it", title)
        self.assertNotIn("manual", title)

    async def test_arriving_takes_the_claim_back(self):
        # The whole of why a run that was left going dies with the next window: a claim
        # nothing drops on arrival makes the process immortal, because a window that
        # attached to a server holds no handle on it either.
        from mimir.client.ui.ws.process import registry as server_registry
        self._detached_at("auto_all", ["s1", "s2"])
        await self.sess.detach.restore_detached_autonomy()
        self.assertEqual(server_registry.claims(), {})
        self.assertFalse(server_registry.read()["detached"])

    async def test_the_panel_is_told_the_server_is_attached(self):
        # What the panel decides from this is what disconnecting costs. Told the server
        # is still claimed, it would offer to walk away from turns that end the moment
        # the window does.
        self._detached_at("auto")
        await self.sess.detach.restore_detached_autonomy()
        owner = [m for m in self.sent if m.get("type") == "detached"]
        self.assertEqual([m["detached"] for m in owner], [False])
        self.assertEqual(owner[0]["sessions"], [])

    async def test_a_claim_that_cannot_be_dropped_still_restores_the_level(self):
        # The level is the half the user is harmed by losing — a run quietly dropped to
        # `manual` parks at its next sensitive call. A registry that refuses a write
        # costs a process that outlives the window, which the stop command can end.
        from unittest import mock
        from mimir.client.ui.ws.process import registry as server_registry
        self._detached_at("auto_all")
        with mock.patch.object(server_registry, "unclaim",
                               side_effect=OSError("read-only")):
            await self.sess.detach.restore_detached_autonomy()
        modes = [m["mode"] for m in self.sent if m.get("type") == "approval_mode"]
        self.assertEqual(modes, ["auto_all"])

    async def test_each_conversation_comes_back_under_its_own_level(self):
        # The claim is per conversation and so is the level. One level for the whole
        # pool would hand a conversation left at `auto` the `auto_all` of another.
        from mimir.client.ui.ws.process import registry as server_registry
        server_registry.publish(url="ws://127.0.0.1:1", host="127.0.0.1", port=1,
                                model="m")
        server_registry.claim(["s1"], "auto")
        server_registry.claim(["s2"], "auto_all")
        self.assertEqual(server_registry.claims(), {"s1": "auto", "s2": "auto_all"})

        await self.sess.detach.restore_detached_autonomy()
        modes = [m["mode"] for m in self.sent if m.get("type") == "approval_mode"]
        self.assertEqual(modes, ["auto"], "the level of the conversation on screen")

    async def test_taking_it_back_for_one_leaves_the_others_running(self):
        # The process survives for as long as any conversation claims it. Clearing one
        # flag for the whole workspace made another conversation's run mortal without
        # anybody asking for that.
        from mimir.client.ui.ws.process import registry as server_registry
        self._detached_at("auto_all", ["s1", "s2"])
        left = server_registry.unclaim(["s1"])
        self.assertEqual(left, {"s2": "auto_all"})
        self.assertTrue(server_registry.read()["detached"])

    async def test_taking_it_back_for_the_last_one_makes_it_mortal(self):
        from mimir.client.ui.ws.process import registry as server_registry
        self._detached_at("auto_all", ["s1"])
        self.assertEqual(server_registry.unclaim(["s1"]), {})
        self.assertFalse(server_registry.read()["detached"])

    async def test_a_server_that_never_detached_says_nothing(self):
        from mimir.client.ui.ws.process import registry as server_registry
        server_registry.publish(url="ws://127.0.0.1:1", host="127.0.0.1", port=1,
                                model="m")
        await self.sess.detach.restore_detached_autonomy()
        self.assertEqual(self.sent, [])


class _StoreWith:
    """A session store that knows the ids it was given, and nothing else."""

    def __init__(self, ids: list[str]) -> None:
        self._ids = list(ids)

    def list_sessions(self) -> list:
        return [types.SimpleNamespace(id=sid) for sid in self._ids]


class DetachHandlerTests(unittest.IsolatedAsyncioTestCase):
    """What the `detach` message does besides making the process survivable."""

    def setUp(self) -> None:
        from unittest import mock
        from mimir.client.ui.ws.connection.handlers import detach as ws_session
        from mimir.client.ui.ws.connection.connection import Connection
        from mimir.tests.support.pools import FakePool

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        pin_state_dir(self, self._tmp.name)
        # The process-level work is exercised for real in the tests above; here it must
        # not touch the test runner's own descriptors.
        patcher = mock.patch.object(
            ws_session, "detach_process",
            return_value={"log": "/tmp/x.log", "redirected": True, "setsid": True,
                          "sighup_ignored": True, "pid": 4242})
        self.detach_called = patcher.start()
        self.addCleanup(patcher.stop)

        class _Worker:
            def __init__(self) -> None:
                self.mode = "manual"

            def apply_setting(self, name, value):
                self.mode = value
                return ""

            def setting(self, name, default=None):
                return self.mode

        self.a, self.b = _Worker(), _Worker()
        self.sent: list[dict] = []

        class _WS:
            async def send(_self, payload):
                self.sent.append(json.loads(payload))

        self.sess = Connection(_WS(), FakePool(self.a, active="s1",
                                  workers={"s1": self.a, "s2": self.b}))
        self.sess.view.active_session_id = "s1"
        # The subscription this view holds. ``_handle_detach`` passes it to
        # ``idle_report`` so the asking window is not counted as the answer, and a
        # bare session has none until ``run()`` opens one.
        self.sess.view.sub = None
        self.applied: list[tuple] = []
        self.sess.screen.apply_setting = lambda name, value: self.applied.append((name, value))
        self.sess.pool.set_non_interactive = lambda: self.applied.append(("non_interactive", True))

    async def test_it_replies_with_what_it_managed(self):
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        reply = [m for m in self.sent if m["type"] == "detached"][0]
        self.assertEqual(reply["autonomy"], "auto")
        self.assertEqual(reply["pid"], 4242)
        self.assertEqual(reply["log"], "/tmp/x.log")
        self.assertTrue(self.detach_called.called)

    async def test_naming_conversations_sets_only_those(self):
        await self.sess.detach.on_detach(
            {"type": "detach", "autonomy": "auto_all", "session_ids": ["s2"]})
        self.assertEqual(self.b.mode, "auto_all")
        self.assertEqual(self.a.mode, "manual", "a conversation not named was changed")
        self.assertEqual([name for name, _args in self.applied],
                         ["non_interactive"],
                         "a per-session detach recorded a level pool-wide")
        self.assertEqual(
            [m for m in self.sent if m["type"] == "detached"][0]["sessions"], ["s2"])

    async def test_naming_none_records_the_level_pool_wide(self):
        # The only form that outlives a worker being rebuilt, since the pool records UI
        # settings per pool rather than per session.
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        self.assertIn(("approval_mode", "auto"), self.applied)

    async def test_there_is_no_terminal_whichever_conversations_are_named(self):
        # Recorded pool-wide even for a per-session detach, because it is a fact about
        # the *process*: its stdout is a log file from here on, and that cannot be
        # undone. A detached process goes on building agents — a conversation whose own
        # was released gets it back when a run of its finishes — and one built without
        # this would reach for a terminal that is a log file.
        await self.sess.detach.on_detach(
            {"type": "detach", "autonomy": "auto_all", "session_ids": ["s2"]})
        self.assertIn(("non_interactive", True), self.applied)

    async def test_an_unknown_level_is_refused_and_nothing_is_detached(self):
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "yolo"})
        self.assertEqual([m["type"] for m in self.sent], ["error"])
        self.assertFalse(self.detach_called.called)

    async def test_a_missing_level_is_the_safe_one(self):
        # Not an error: "continue without me" with nothing said about autonomy means
        # the run survives and parks at its first sensitive tool.
        await self.sess.detach.on_detach({"type": "detach"})
        self.assertEqual(
            [m for m in self.sent if m["type"] == "detached"][0]["autonomy"], "manual")

    async def test_an_id_that_names_no_conversation_is_skipped_quietly(self):
        # Not asleep — not a conversation at all. A claim on it would hold the process
        # open for something that can never come back to take the claim off.
        await self.sess.detach.on_detach(
            {"type": "detach", "autonomy": "auto", "session_ids": ["never-existed"]})
        self.assertEqual(
            [m for m in self.sent if m["type"] == "detached"][0]["sessions"], [])

    async def test_a_conversation_whose_agent_is_asleep_is_still_claimed(self):
        """A conversation whose agent was released is still claimed on detach; an empty claim
        would stop the server.
        """
        from mimir.client.ui.ws.process import registry as server_registry
        server_registry.publish(url="ws://127.0.0.1:9", host="127.0.0.1", port=9)
        from mimir.client.ui.ws.connection.connection import Connection
        from mimir.tests.support.pools import FakePool
        self.sess = Connection(self.sess.ws, FakePool(self.a, active="s1", workers={}))
        self.sess.detach.store = _StoreWith(["asleep"])

        await self.sess.detach.on_detach(
            {"type": "detach", "autonomy": "auto", "session_ids": ["asleep"]})
        self.assertEqual(server_registry.claims(), {"asleep": "auto"})
        self.assertTrue(server_registry.read()["detached"])

    async def test_naming_none_claims_the_conversation_on_screen_too(self):
        # A window detached the moment it opened claimed nothing at all: agents are
        # built on the first query, so the pool was empty and "all of them" was none.
        from mimir.client.ui.ws.process import registry as server_registry
        from mimir.client.ui.ws.connection.connection import Connection
        from mimir.tests.support.pools import FakePool
        server_registry.publish(url="ws://127.0.0.1:9", host="127.0.0.1", port=9)
        self.sess = Connection(self.sess.ws, FakePool(self.a, active="s1", workers={}))

        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        self.assertEqual(server_registry.claims(), {"s1": "auto"})

    async def test_the_registry_entry_records_the_detachment(self):
        from mimir.client.ui.ws.process import registry as server_registry
        server_registry.publish(url="ws://127.0.0.1:9", host="127.0.0.1", port=9)
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        entry = server_registry.read()
        self.assertTrue(entry["detached"])
        self.assertEqual(entry["autonomy"], "auto")
        # The address it was serving on is kept: it was settled at bind time and has
        # not changed.
        self.assertEqual(entry["url"], "ws://127.0.0.1:9")

    async def test_taking_the_decision_back_clears_the_claim(self):
        # Detaching does not disconnect: the socket stays open and the turn goes on in
        # front of the user, so changing their mind has to be possible. What makes a
        # server survive a window closing is that nobody kills it — a decision, not a
        # state of the process.
        from mimir.client.ui.ws.process import registry as server_registry
        server_registry.publish(url="ws://127.0.0.1:9", host="127.0.0.1", port=9)
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        self.assertTrue(server_registry.read()["detached"])

        self.sent.clear()
        await self.sess.detach.on_detach({"type": "detach", "enabled": False})
        self.assertFalse(server_registry.read()["detached"])
        reply = [m for m in self.sent if m["type"] == "detached"][0]
        self.assertIs(reply["detached"], False)

    async def test_taking_it_back_does_not_redo_the_process_work(self):
        # The redirect cannot be undone and does not need to be: fds pointing at a log
        # file are harmless either way.
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        self.detach_called.reset_mock()
        await self.sess.detach.on_detach({"type": "detach", "enabled": False})
        self.assertFalse(self.detach_called.called)

    async def test_a_detachment_says_so_explicitly(self):
        # The flag is on the message rather than implied by its arrival, so the two
        # directions cannot be told apart by accident.
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        reply = [m for m in self.sent if m["type"] == "detached"][0]
        self.assertIs(reply["detached"], True)

    async def test_no_registry_entry_is_not_an_error(self):
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        self.assertEqual(
            [m["type"] for m in self.sent], ["detached", "command_output"])

    async def test_each_direction_of_the_switch_says_so_in_the_thread(self):
        # The button is one glyph in both positions, so the thread is where the user
        # reads which way it went — and the line names the consequence, since the word
        # alone does not say that closing the window now ends the run.
        from mimir.client.ui.ws.process import registry as server_registry
        server_registry.publish(url="ws://127.0.0.1:9", host="127.0.0.1", port=9)

        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto_all"})
        note = [m for m in self.sent if m["type"] == "command_output"][-1]
        self.assertEqual(note["command"], "detach")
        self.assertEqual(note["tone"], "quiet")
        # Never stored: it describes this moment, not the conversation.
        self.assertTrue(note["transient"])
        self.assertIn("detached", note["title"])
        self.assertIn("auto_all", note["title"])

        self.sent.clear()
        await self.sess.detach.on_detach({"type": "detach", "enabled": False})
        note = [m for m in self.sent if m["type"] == "command_output"][-1]
        self.assertIn("attached", note["title"])
        self.assertIn("closing it", note["title"])

    async def test_a_manual_detachment_says_it_will_park(self):
        # "under manual" reads as "it will finish"; it will not.
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "manual"})
        note = [m for m in self.sent if m["type"] == "command_output"][-1]
        self.assertIn("parks at the first call", note["title"])

    async def test_it_names_what_it_is_keeping_the_server_for(self):
        # The claim "this run keeps working" is about what the process still owes, so
        # the line shows it: the user walking away reads what is actually being left.
        self.sess.pool.idle_reasons = ["background run(s) still going: s1/abc"]
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        note = [m for m in self.sent if m["type"] == "command_output"][-1]
        self.assertIn("keeps working", note["title"])
        self.assertEqual([i["detail"] for i in note["items"]],
                         ["background run(s) still going: s1/abc"])

    async def test_a_detachment_with_nothing_to_watch_says_so_instead(self):
        """Detaching onto work MIMIR cannot see (no descriptor) says that nothing will watch it
        and the server will stop on its idle TTL.
        """
        self.sess.pool.idle_reasons = []
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto_all"})
        note = [m for m in self.sent if m["type"] == "command_output"][-1]
        self.assertIn("nothing is being watched yet", note["title"])
        self.assertNotIn("keeps working", note["title"])
        self.assertIn("2h", note["note"].replace(" h", "h"))
        # What to do about it, without naming a cluster tool: this layer does not know
        # whether the workspace has a scheduler, and the tools that do say so
        # themselves — in the queue's own answer and in the nudge built on it.
        self.assertIn("ask it to watch the job or the process", note["note"])
        self.assertNotIn("slurm", note["note"].lower())
        # The level is still reported — the detachment did happen.
        self.assertEqual([i["detail"] for i in note["items"]], ["auto_all"])

    async def test_what_it_says_is_conditional_and_quiet(self):
        # The click can land while a turn is one tool call away from submitting the
        # job that would keep this process alive. Said flatly, the line is false by
        # the time it is read — and a warning that is sometimes false is one the user
        # learns to skip. Quiet for the same reason: nothing has gone wrong yet.
        self.sess.pool.idle_reasons = []
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        note = [m for m in self.sent if m["type"] == "command_output"][-1]
        self.assertEqual(note["tone"], "quiet")
        self.assertIn("at this moment", note["note"])
        # Not a deadline: the clock is measured from when the process first had
        # nothing to do and is reset by any work.
        self.assertIn("any work restarts that clock", note["note"])
        self.assertIn("nothing to do for about 2h together", note["note"])

    async def test_the_window_itself_is_not_counted_as_work(self):
        # The window asking what it would leave behind is the attachment, so counting
        # it answers "yes, you" every time — which is how the promise came to be made
        # with nothing behind it.
        seen: list = []
        real = self.sess.pool.lifecycle.idle_report

        def _spy(*, excluding=None):
            seen.append(excluding)
            return real(excluding=excluding)

        self.sess.pool.lifecycle.idle_report = _spy
        await self.sess.detach.on_detach({"type": "detach", "autonomy": "auto"})
        # Its own subscription, and only that one: a second window of the same
        # workspace really is keeping the process alive, and telling this one that
        # nothing is watching would be the same mistake inverted.
        self.assertEqual(seen, [self.sess.view.sub])



class ShutdownHandlerTests(unittest.IsolatedAsyncioTestCase):
    """The `shutdown` a client sends: refused with the reasons while work runs, unless
    forced, and never refused because of the client asking."""

    def setUp(self) -> None:
        from mimir.client.ui.ws.connection.connection import Connection
        from mimir.tests.support.pools import FakePool

        self.sent: list[dict] = []

        class _WS:
            async def send(_self, payload):
                self.sent.append(json.loads(payload))

        self.pool = FakePool(active="s1", idle_reasons=[])
        self.sess = Connection(_WS(), self.pool)
        self.sess.view.sub = object()

    def _reply(self) -> dict:
        return [m for m in self.sent if m["type"] in ("shutting_down", "shutdown_refused")][0]

    async def test_an_idle_server_stops(self):
        await self.sess.detach.on_shutdown({"type": "shutdown"})
        self.assertEqual(self._reply(), {"type": "shutting_down", "forced": False, "reasons": []})
        self.assertEqual(len(self.pool.lifecycle.stops), 1)

    async def test_a_working_server_says_why_and_keeps_going(self):
        self.pool.idle_reasons = ["session s1 has a turn in flight"]
        await self.sess.detach.on_shutdown({"type": "shutdown"})
        self.assertEqual(self._reply(), {"type": "shutdown_refused",
                                         "reasons": ["session s1 has a turn in flight"]})
        self.assertEqual(self.pool.lifecycle.stops, [])

    async def test_forced_it_stops_all_the_same(self):
        self.pool.idle_reasons = ["session s1 has a turn in flight"]
        await self.sess.detach.on_shutdown({"type": "shutdown", "force": True})
        self.assertEqual(self._reply()["type"], "shutting_down")
        self.assertTrue(self._reply()["forced"])
        self.assertEqual(len(self.pool.lifecycle.stops), 1)

    async def test_the_client_asking_is_not_a_reason(self):
        seen: list = []
        real = self.pool.lifecycle.idle_report

        def _spy(*, excluding=None):
            seen.append(excluding)
            return real(excluding=excluding)

        self.pool.lifecycle.idle_report = _spy
        await self.sess.detach.on_shutdown({"type": "shutdown"})
        self.assertEqual(seen, [self.sess.view.sub])


if __name__ == "__main__":
    unittest.main()
