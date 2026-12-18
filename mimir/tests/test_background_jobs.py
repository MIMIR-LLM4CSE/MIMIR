"""Background jobs: the server descriptor, client detection, and the worker's watcher,
each tested in isolation.
"""

import asyncio
import json
import os
import queue
import types
import unittest

from mimir.tests.support.agents import FakeAgent, lent
from mimir.client.ui.ws.worker.human import HumanBridge
from mimir.client.ui.ws.worker.jobs import JobWatcher
from mimir.client.query_engine.jobs import Watch as _Watch
from unittest import mock

from mimir.tests.support.pools import FakePool

from mimir.client.tools.capabilities import BACKGROUNDABLE, ToolCaps
from mimir.client.query_engine.jobs import poll as job_poll
from mimir.client.query_engine.jobs.background import (
    maybe_register_background_job,
    maybe_rewatch_background_jobs,
)
from mimir.tests.support.state import pin_state_dir
from mimir.client.core.turn_state import TurnState
from mimir.tests.support.agents import fake_agent
from mimir.shared import jobs as shared_jobs




# ── 2. Client: dispatch detects the descriptor and registers a watcher ─────────

class _FakeAgent(FakeAgent):
    def __init__(self, cap: bool, with_hook: bool, outcome: object = True) -> None:
        super().__init__()
        self.turn = TurnState()
        caps = frozenset({BACKGROUNDABLE}) if cap else frozenset()
        self.tool_caps = {"bench_try": ToolCaps(name="bench_try", capabilities=caps)}
        self.registered: list[dict] = []
        # What the front-end hook does: True registers, False declines, an Exception
        # instance is raised. The last two are the paths the field failure took.
        self._outcome = outcome
        if with_hook:
            self.host = lent(register=self._hook)

    def _hook(self, descriptor: dict) -> bool:
        self.registered.append(descriptor)
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return bool(self._outcome)


class RegisterBackgroundJobTests(unittest.TestCase):
    _RESULT = json.dumps({
        "status": "ok", "run_dir": "/x", "name": "fast",
        "background_job": {"server": "bench", "job_key": "fast",
                           "status_op": {"tool": "bench_status", "args": {}}},
    })

    def test_registers_and_augments_when_hook_present(self) -> None:
        agent = _FakeAgent(cap=True, with_hook=True)
        out, registered = maybe_register_background_job("bench_try", self._RESULT, agent)
        self.assertEqual(len(agent.registered), 1)
        self.assertTrue(registered)
        self.assertIn("background job", out)
        self.assertIn("end your turn", out)

    def test_no_hook_leaves_result_unchanged(self) -> None:
        # CLI path: no register_background_job hook → normal poll contract kept.
        agent = _FakeAgent(cap=True, with_hook=False)
        out, registered = maybe_register_background_job("bench_try", self._RESULT, agent)
        self.assertEqual(out, self._RESULT)
        self.assertFalse(registered)

    def test_without_capability_is_noop(self) -> None:
        agent = _FakeAgent(cap=False, with_hook=True)
        out, registered = maybe_register_background_job("bench_try", self._RESULT, agent)
        self.assertEqual(out, self._RESULT)
        self.assertFalse(registered)
        self.assertEqual(agent.registered, [])

    def test_no_descriptor_is_noop(self) -> None:
        agent = _FakeAgent(cap=True, with_hook=True)
        plain = json.dumps({"status": "ok", "note": "no job here"})
        out, registered = maybe_register_background_job("bench_try", plain, agent)
        self.assertEqual(out, plain)
        self.assertFalse(registered)
        self.assertEqual(agent.registered, [])

    def test_malformed_result_is_noop(self) -> None:
        agent = _FakeAgent(cap=True, with_hook=True)
        out, registered = maybe_register_background_job("bench_try", "not json", agent)
        self.assertEqual(out, "not json")
        self.assertFalse(registered)

    # ── The three ways registration fails, each of which must be distinguishable ──
    # from success: reported as success, it promises the model a resume nobody holds.

    def test_declined_registration_promises_nothing(self) -> None:
        agent = _FakeAgent(cap=True, with_hook=True, outcome=False)
        with self.assertLogs("mimir.client.query_engine.jobs.background", "WARNING") as log:
            out, registered = maybe_register_background_job(
                "bench_try", self._RESULT, agent)
        self.assertFalse(registered)
        # The note is the promise of a resume. A declined registration must not carry
        # it: that is exactly what let the model end its turn on a wake that never came.
        self.assertEqual(out, self._RESULT)
        self.assertIn("declined", "\n".join(log.output))

    def test_raising_hook_promises_nothing(self) -> None:
        agent = _FakeAgent(cap=True, with_hook=True, outcome=RuntimeError("no loop"))
        with self.assertLogs("mimir.client.query_engine.jobs.background", "WARNING") as log:
            out, registered = maybe_register_background_job(
                "bench_try", self._RESULT, agent)
        self.assertFalse(registered)
        self.assertEqual(out, self._RESULT)
        self.assertIn("raised", "\n".join(log.output))

    def test_annotated_result_still_finds_its_descriptor(self) -> None:
        """A post-tool annotation cannot hide a launched run: detection goes through
        ``parse_tool_payload``.
        """
        from mimir.client.query_engine.jobs.background import detect_background_job
        agent = _FakeAgent(cap=True, with_hook=True)
        annotated = self._RESULT + "\n\nAUTO_VALIDATION\nlooks fine"
        self.assertIsNotNone(detect_background_job("bench_try", annotated, agent))
        out, registered = maybe_register_background_job("bench_try", annotated, agent)
        self.assertTrue(registered)
        self.assertIn("[background]", out)

    def test_annotated_result_still_opens_the_editor(self) -> None:
        """Same defect, same fix, on the sibling that opens a written plan."""
        from mimir.client.query_engine.jobs import background as bg
        payload = json.dumps({"status": "ok", "name": "p",
                              "path": "/tmp/plan.md", "open_in_editor": True})
        seen: list[dict] = []
        orig, bg.emit = bg.emit, seen.append
        try:
            bg.maybe_emit_open_editor(payload + "\n\nAUTO_VALIDATION\nlooks fine")
        finally:
            bg.emit = orig
        self.assertEqual(seen, [{"type": "open_editor", "path": "/tmp/plan.md"}])


# ── 2b. The joint: a real launch result, read through the real live registry ────

class LiveRegistrySeamTests(unittest.TestCase):
    """End to end on the client's side: the ``_meta`` a server advertises, decoded by
    ``infer_tool_caps``, against a real launch result, so a launch is always watched.
    """

    def setUp(self) -> None:
        import shutil
        import tempfile
        from mimir.tests.test_bash_background import server_bash, bash_jobs
        self.server_bash, self.bash_jobs = server_bash, bash_jobs
        # Jobs live under the session's state dir now, so pointing the state dir at a
        # temp tree is what sandboxes them (state_paths.session_state_dir).
        self._tmp = tempfile.mkdtemp(prefix="mimir-seam-state-")
        self._orig_state = os.environ.get("MIMIR_STATE_DIR")
        os.environ["MIMIR_STATE_DIR"] = self._tmp
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self.addCleanup(
            lambda: os.environ.pop("MIMIR_STATE_DIR", None) if self._orig_state is None
            else os.environ.__setitem__("MIMIR_STATE_DIR", self._orig_state))

    def _live_registry(self, tool_name: str) -> dict:
        """The capabilities the client would resolve for *tool_name*, over the wire."""
        from mimir.client.tools.capabilities import infer_tool_caps
        tools = asyncio.run(self.server_bash.mcp.list_tools())
        tool = (tools[tool_name] if isinstance(tools, dict)
                else next(t for t in tools if t.name == tool_name))
        return {tool_name: infer_tool_caps(tool)}

    def test_a_backgroundable_launch_is_detected_and_the_watcher_promised(self) -> None:
        registry = self._live_registry("bash_run")
        self.assertIn(BACKGROUNDABLE, registry["bash_run"].capabilities,
                      "bash_run must advertise 'backgroundable' in the _meta it sends: "
                      "without it the client never looks for the descriptor")

        result = self.server_bash.bash_run("sleep 5", background=True)
        job_key = result["background_job"]["job_key"]
        self.addCleanup(self.bash_jobs.stop, job_key)

        registered: list[dict] = []
        agent = fake_agent(
            tool_caps=registry,
            host=lent(register=lambda d: bool(registered.append(d) or True)),turn=TurnState())
        out, was_registered = maybe_register_background_job(
            "bash_run", json.dumps(result), agent)

        self.assertEqual(len(registered), 1)
        self.assertEqual(registered[0]["job_key"], job_key)
        self.assertTrue(was_registered)
        # The note is the only promise of a resume the model should ever see, and the
        # only proof a watcher exists. Its absence is what the field failure looked like.
        self.assertIn("[background]", out)
        self.assertIn(job_key, out)

    def test_an_adopted_run_is_handed_over_without_the_launch_cap(self) -> None:
        """An adopter (``cluster_watch``, ``bash_watch``) answers with the plural key, which is
        read with no capability gate: it hands over a run already going.
        """
        import subprocess
        import sys
        registry = self._live_registry("bash_watch")
        self.assertNotIn(
            BACKGROUNDABLE, registry["bash_watch"].capabilities,
            "an adopter must not claim a launch capability: it is the plural key, "
            "read ungated, that gets a watcher onto work this call did not start")

        # Its own session, and killed here rather than through the job manager: a stop
        # signals the process *group*, and a child of the test runner shares that group.
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                start_new_session=True)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        result = self.server_bash.bash_watch(pid=proc.pid, what="the overnight solver")
        self.assertEqual(result["status"], "ok")
        job_key = result["background_jobs"][0]["job_key"]

        registered: list[dict] = []
        agent = fake_agent(
            tool_caps=registry,
            host=lent(watched=lambda: [],
                      register=lambda d: bool(registered.append(d) or True)),turn=TurnState())
        out = maybe_rewatch_background_jobs("bash_watch", json.dumps(result), agent)

        self.assertEqual([d["job_key"] for d in registered], [job_key])
        # The note is the only proof a watcher exists. Its absence is exactly what the
        # field failure looked like from the model's side: a promise nobody held.
        self.assertIn("[background]", out)
        self.assertIn(job_key, out)

    def test_a_launcher_still_needs_the_cap_it_declares(self) -> None:
        """The singular key stays gated, and nothing may ship carrying it ungated.

        Swept over the servers rather than asserted of one tool: the cap is the only
        thing that makes the client look for a ``background_job``, so a tool returning
        one without declaring it promises a wake nobody is holding.
        """
        import ast
        import pathlib
        servers = pathlib.Path(__file__).resolve().parents[1] / "servers"
        offenders = []
        for path in sorted(servers.rglob("*.py")):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                decorators = [d for d in node.decorator_list
                              if isinstance(d, ast.Call)
                              and isinstance(d.func, ast.Attribute)
                              and d.func.attr == "tool"]
                if not decorators:
                    continue
                if not any(isinstance(n, ast.Constant) and n.value == "background_job"
                           for n in ast.walk(node)):
                    continue
                if not any(isinstance(n, ast.Name) and n.id == "BACKGROUNDABLE"
                           for d in decorators for n in ast.walk(d)):
                    offenders.append(f"{path.name}:{node.name}")
        self.assertEqual(offenders, [],
                         "these tools return a singular 'background_job' the client "
                         "will never look for; an adopter wants the plural key "
                         "instead: " + ", ".join(offenders))

    def test_the_server_does_not_promise_a_resume_on_its_own(self) -> None:
        # The launch note describes what was started. Whether anything is watching is
        # the client's to say — a server that guarantees it produces a model that ends
        # its turn on a promise nobody is holding.
        result = self.server_bash.bash_run("sleep 5", background=True)
        self.addCleanup(self.bash_jobs.stop, result["background_job"]["job_key"])
        note = result.get("note", "")
        self.assertNotIn("resumed", note)
        self.assertIn("background", note)


# ── 3. Worker: _watch_job polls to completion and emits job_complete ───────────

class _ScriptedAgent:
    """Returns scripted status states, then a summary, via run_tool.

    Records the ``record_observations`` each probe was made with: a watcher tick is
    the client asking a question on its own account, and crediting it to the agent
    would put a step it never took into what the guardrails have seen.
    """

    def __init__(self, states: list[str], summary: dict) -> None:
        self.turn = TurnState()
        self._states = list(states)
        self._summary = summary
        self.status_calls = 0
        self.observed: list[bool] = []

    async def run_tool(self, tool: str, args: dict, execution_context=None,
                        record_observations: bool = True) -> str:
        self.observed.append(record_observations)
        if args.get("op") == "results":
            return json.dumps(self._summary)
        self.status_calls += 1
        state = self._states.pop(0) if self._states else "done"
        return json.dumps({"state": state})


class _MuteAgent:
    """An agent whose status op answers, but never with a state anyone can act on.

    The shape of a probe that stopped working: a policy violation, a dead server, a
    renamed op. Indistinguishable from a running job if a watcher only looks for a
    terminal state — which is how a wake that can never come stays invisible.
    """

    def __init__(self, payload: dict | None = None, raises: bool = False) -> None:
        self.turn = TurnState()
        self._payload = payload if payload is not None else {"status": "error",
                                                             "error": "policy: refused"}
        self._raises = raises
        self.status_calls = 0

    async def run_tool(self, tool: str, args: dict, execution_context=None,
                        record_observations: bool = True) -> str:
        self.status_calls += 1
        if self._raises:
            raise RuntimeError("server is gone")
        return json.dumps(self._payload)


class _HangingAgent:
    """An agent whose tool call never answers, like a wedged server.

    *hang_on* names the op that hangs, so the status poll and the summary call are tested
    apart.
    """

    def __init__(self, hang_on: str = "status", states: list[str] | None = None,
                 summary: dict | None = None) -> None:
        self._hang_on = hang_on
        self._states = list(states or ["done"])
        self._summary = summary if summary is not None else {"verdict": "accept"}
        self.status_calls = 0
        self.summary_calls = 0

    async def run_tool(self, tool: str, args: dict, execution_context=None,
                        record_observations: bool = True) -> str:
        summary_call = args.get("op") == "results"
        if summary_call:
            self.summary_calls += 1
        else:
            self.status_calls += 1
        if self._hang_on == ("summary" if summary_call else "status"):
            # Never fires. Deliberately not asyncio.sleep: the harness replaces that
            # with a no-op to keep the poll interval out of the test's runtime, and a
            # hang built on it would not hang.
            await asyncio.Event().wait()
        if summary_call:
            return json.dumps(self._summary)
        state = self._states.pop(0) if self._states else "done"
        return json.dumps({"state": state})


class WatchJobTests(unittest.TestCase):
    def _make_worker(self, agent) -> object:
        from mimir.client.ui.ws.worker.worker import AgentWorker
        w = AgentWorker("test-model", start=False)
        w._agent = agent
        return w

    def _descriptor(self) -> dict:
        return {
            "server": "bench", "job_key": "fast", "kind": "bench-trial",
            "status_op":  {"tool": "bench_status", "args": {"name": "fast"}},
            "summary_op": {"tool": "bench_status",
                           "args": {"op": "results", "name": "fast"}},
        }

    def _run(self, worker, descriptor, session_id=None):
        async def _drive():
            # Zero the poll interval so the test doesn't wait 5s per tick. `ws.asyncio`
            # is the asyncio module itself, so this reaches the shared poll loop too —
            # which is where the waiting actually happens.
            import mimir.client.ui.ws.worker.worker as ws
            orig_sleep = asyncio.sleep

            async def _fast_sleep(_):
                await orig_sleep(0)
            ws.asyncio.sleep = _fast_sleep
            try:
                await worker.jobs._watch_job("fast", descriptor, session_id)
            finally:
                ws.asyncio.sleep = orig_sleep
        asyncio.run(_drive())

    def test_emits_job_complete_after_done(self) -> None:
        agent = _ScriptedAgent(states=["running", "running", "done"],
                               summary={"verdict": "accept",
                                        "best": {"primary_value": 0.007},
                                        "primary_metric": "time_s"})
        worker = self._make_worker(agent)
        self._run(worker, self._descriptor())
        ev = worker.out_q.get_nowait()
        self.assertEqual(ev["type"], "job_complete")
        self.assertEqual(ev["state"], "done")
        self.assertEqual(ev["summary"]["verdict"], "accept")
        self.assertNotIn("fast", worker.jobs.watches)  # cleaned up
        self.assertGreaterEqual(agent.status_calls, 3)

    def test_a_run_the_agent_stopped_ends_as_stopped_not_crashed(self) -> None:
        # Pangea3: two jobs the agent cancelled woke it as "crashed", and it had to say so.
        from mimir.client.query_engine.jobs import wakes
        agent = _ScriptedAgent(states=["crashed"], summary={})
        worker = self._make_worker(agent)

        async def _drive():
            held = asyncio.get_running_loop().create_task(asyncio.Event().wait())
            worker.jobs.watches["fast"] = _Watch(held, self._descriptor())
            self.assertTrue(worker.jobs.note_stopped("fast"))
            self.assertFalse(worker.jobs.note_stopped("other"))
            try:
                await worker.jobs._watch_job("fast", self._descriptor(), "s")
            finally:
                held.cancel()
        asyncio.run(_drive())
        ev = worker.out_q.get_nowait()
        self.assertTrue(wakes.stopped_as_asked(ev))
        self.assertIn("ended after you stopped it", wakes.wake_text(ev))
        self.assertNotIn("crashed", wakes.wake_text(ev))

    def test_a_handed_over_run_is_settled_where_its_files_are(self) -> None:
        # Woken in the parent, marked in the child's session, where a later scan looks.
        agent = _ScriptedAgent(states=["done"], summary={})
        worker = self._make_worker(agent)
        descriptor = {**self._descriptor(),
                      "origin": {"kind": "subagent", "session": "p/subagents/sub-1"}}
        self._run(worker, descriptor, session_id="p")
        ev = worker.out_q.get_nowait()
        self.assertEqual((ev["session_id"], ev["run_session"]), ("p", "p/subagents/sub-1"))

    def test_the_event_carries_the_launching_session_and_the_descriptor_ops(self) -> None:
        # Both are what the session layer needs and cannot reconstruct: which
        # conversation to wake, and — for a job with no summary — the only op it may
        # name, because it came from the descriptor rather than from the client.
        agent = _ScriptedAgent(states=["done"], summary={})
        worker = self._make_worker(agent)
        self._run(worker, self._descriptor(), session_id="sess-A")
        ev = worker.out_q.get_nowait()
        self.assertEqual(ev["session_id"], "sess-A")
        self.assertEqual(ev["status_op"]["tool"], "bench_status")
        self.assertEqual(ev["kind"], "bench-trial")

    def test_probes_are_not_recorded_as_steps_the_model_took(self) -> None:
        agent = _ScriptedAgent(states=["running", "done"], summary={"verdict": "accept"})
        worker = self._make_worker(agent)
        self._run(worker, self._descriptor())
        self.assertTrue(agent.observed)                    # it was asked
        self.assertNotIn(True, agent.observed)             # never on the agent's record

    def test_an_unreadable_probe_ends_as_unknown_rather_than_polling_forever(self) -> None:
        # The failure this guard exists for: a status op that answers but never with a
        # state, so no terminal state is ever reached, the watcher spins, and the wake
        # it promised never arrives — silently, which is the worst part.
        agent = _MuteAgent()
        worker = self._make_worker(agent)
        self._run(worker, self._descriptor())
        ev = worker.out_q.get_nowait()
        self.assertEqual(ev["state"], "unknown")
        self.assertIn("refused", ev["reason"])
        self.assertLessEqual(agent.status_calls, 6)        # bounded, not forever

    def test_a_status_op_that_never_answers_ends_as_unknown_too(self) -> None:
        # The one failure that genuinely loses a run. There is no deadline under the
        # watcher — ``session.call_tool`` takes none and the MCP sessions carry no read
        # timeout — so a status op that stops answering holds the job in ``watches``
        # for ever: the agent is never released and never woken, and the bulletins keep
        # repeating a status frozen at the moment it stopped. A watcher that dies at
        # least says so; this one says nothing.

        agent = _HangingAgent(hang_on="status")
        worker = self._make_worker(agent)
        with mock.patch.object(job_poll, "STATUS_CALL_TIMEOUT", 0.01):
            self._run(worker, self._descriptor())

        ev = worker.out_q.get_nowait()
        self.assertEqual(ev["type"], "job_complete")
        self.assertEqual(ev["state"], "unknown")
        self.assertIn("did not answer", ev["reason"])
        self.assertNotIn("fast", worker.jobs.watches)
        self.assertLessEqual(agent.status_calls, 6)        # bounded, not forever

    def test_a_timed_out_probe_is_reported_as_unreadable_not_as_running(self) -> None:
        # What a check-in reads. A bulletin that keeps saying "running" from a status
        # frozen hours ago is worse than one that admits it cannot tell.

        agent = _HangingAgent(hang_on="status")
        worker = self._make_worker(agent)
        seen: list[dict] = []
        watch = _Watch(task=mock.Mock(), descriptor=self._descriptor())
        worker.jobs.watches["fast"] = watch
        with mock.patch.object(job_poll, "STATUS_CALL_TIMEOUT", 0.01):
            self._run(worker, self._descriptor())
            seen.append(dict(watch.status))

        self.assertEqual(seen[0].get("state"), "unreadable")

    def test_a_summary_that_never_answers_does_not_hold_back_the_wake(self) -> None:
        # The run is already over here, so a summary op that hangs withholds the wake
        # itself. Better a wake with nothing in it than no wake.

        agent = _HangingAgent(hang_on="summary", states=["done"])
        worker = self._make_worker(agent)
        with mock.patch.object(job_poll, "STATUS_CALL_TIMEOUT", 0.01):
            self._run(worker, self._descriptor())

        ev = worker.out_q.get_nowait()
        self.assertEqual(ev["type"], "job_complete")
        self.assertEqual(ev["state"], "done")
        self.assertEqual(ev["summary"], {})
        self.assertEqual(agent.summary_calls, 1)
        self.assertNotIn("fast", worker.jobs.watches)

    def test_a_probe_that_raises_also_ends_as_unknown(self) -> None:
        agent = _MuteAgent(raises=True)
        worker = self._make_worker(agent)
        self._run(worker, self._descriptor())
        ev = worker.out_q.get_nowait()
        self.assertEqual(ev["state"], "unknown")
        self.assertIn("RuntimeError", ev["reason"])

    def test_a_transient_failure_does_not_trip_the_guard(self) -> None:
        # One bad tick in the middle of a healthy run must not end the watch: the
        # counter resets on any state the descriptor's own op owns.
        class _Flaky(_ScriptedAgent):
            async def run_tool(self, tool, args, execution_context=None,
                                record_observations: bool = True):
                self.status_calls += 1
                if self.status_calls in (2, 5):
                    return json.dumps({"status": "error", "error": "blip"})
                if self.status_calls < 8:
                    return json.dumps({"state": "running"})
                return json.dumps({"state": "done"})

        agent = _Flaky(states=[], summary={})
        worker = self._make_worker(agent)
        self._run(worker, self._descriptor())
        ev = worker.out_q.get_nowait()
        self.assertEqual(ev["state"], "done")

    def test_crashed_still_emits(self) -> None:
        agent = _ScriptedAgent(states=["running", "crashed"], summary={})
        worker = self._make_worker(agent)
        self._run(worker, self._descriptor())
        ev = worker.out_q.get_nowait()
        self.assertEqual(ev["state"], "crashed")

    def test_a_run_that_is_over_leaves_the_table(self) -> None:
        """There is nothing left to ask it, so nothing should still be asking.

        Every reader already filters a finished task out, so what this protects is the
        table itself: an entry that outlives its task is the table saying a run is in
        flight when it is over.
        """
        for states in (["done"], ["crashed"], ["running", "done"]):
            with self.subTest(states=states):
                worker = self._make_worker(_ScriptedAgent(states=states, summary={}))
                self._run(worker, self._descriptor())
                self.assertEqual(worker.jobs.watches, {})

    def test_a_run_nothing_can_poll_leaves_the_table(self) -> None:
        worker = self._make_worker(_ScriptedAgent(states=["done"], summary={}))
        worker.jobs.watches["fast"] = object()
        self._run(worker, {"job_key": "fast", "status_op": {}})
        self.assertEqual(worker.jobs.watches, {})

    def test_a_watch_that_raises_leaves_the_table_too(self) -> None:
        """The one exit that used to leave an entry behind."""
        class _Exploding:
            async def run_tool(self, *a, **kw):
                raise KeyboardInterrupt("not an Exception the loop catches")

        worker = self._make_worker(_Exploding())
        with self.assertRaises(KeyboardInterrupt):
            self._run(worker, self._descriptor())
        self.assertEqual(worker.jobs.watches, {})


class SharedPollLoopTests(unittest.TestCase):
    """The poll loop under both watchers and the in-turn wait: the schedule is an argument,
    what a poll means is not.
    """

    @staticmethod
    def _poll(agent, **kw):
        defaults = dict(interval=0.0, max_interval=0.0, unreadable_limit=3)
        return asyncio.run(job_poll.poll_until_terminal(
            agent.run_tool, {"tool": "bash_job", "args": {"job_key": "k"}},
            **{**defaults, **kw}))

    def test_a_descriptor_naming_no_status_op_is_not_polled(self) -> None:
        """Nothing to ask, so nothing is asked and the caller is told why.

        A loop that spun here would be a promise nobody can keep, which is the one
        failure mode a watcher must not have.
        """
        agent = _ScriptedAgent(states=["done"], summary={})
        state, reason = asyncio.run(job_poll.poll_until_terminal(
            agent.run_tool, {"args": {}}, interval=0.0, max_interval=0.0))
        self.assertEqual(state, "")
        self.assertIn("no status op", reason)
        self.assertEqual(agent.status_calls, 0)

    def test_a_run_with_no_result_of_its_own_wakes_with_how_it_ended(self) -> None:
        # Pangea3: each batch job woke the model with "read its state with
        # cluster_job_status", and it did, then read the log: two calls per job for what
        # the watcher's last answer already held.
        from mimir.client.query_engine.jobs import wakes
        from mimir.shared.jobs import batch_descriptor

        async def run_tool(tool, args, execution_context=None, record_observations=True):
            return json.dumps({"status": "ok", "job_id": "56450", "state": "done", "raw_state": "DONE",
                               "job_dir": "/x", "log": "/w/job-56450.log",
                               "log_tail": ["t_step = 2.0079e-3 s", "finite = 1"]})

        last: dict = {}
        state, _ = asyncio.run(job_poll.poll_until_terminal(
            run_tool, {"tool": "cluster_job_status", "args": {"job_id": "56450"}},
            interval=0.0, max_interval=0.0, final=last))
        self.assertEqual(state, "done")
        summary = job_poll.ended_fields(last)
        self.assertNotIn("job_dir", summary)
        text = wakes.wake_text(wakes.job_complete(batch_descriptor("56450"), state, summary=summary))
        self.assertIn("t_step = 2.0079e-3 s", text)
        self.assertIn("/w/job-56450.log", text)
        self.assertNotIn("recorded no result", text)

    def test_the_four_words_end_a_run_and_nothing_else_does(self) -> None:
        for word in sorted(job_poll.TERMINAL):
            with self.subTest(word=word):
                agent = _ScriptedAgent(states=["running", "queued", word], summary={})
                state, _ = self._poll(agent)
                self.assertEqual(state, word)
                # 'queued' is a word this loop does not know, so it is "still going"
                # rather than an answer to act on: a server's own vocabulary stays its
                # own business.
                self.assertEqual(agent.status_calls, 3)

    def test_an_answer_with_no_state_is_given_up_as_unknown(self) -> None:
        agent = _MuteAgent()
        state, reason = self._poll(agent, unreadable_limit=3)
        self.assertEqual(state, "unknown")
        self.assertEqual(agent.status_calls, 3)
        self.assertIn("policy: refused", reason)

    def test_without_a_limit_an_unreadable_answer_is_polled_again(self) -> None:
        """What the in-turn wait needs: no limit, because the run cannot outlive it.

        Bounded here by ``max_polls``, which is that caller's only escape — nothing
        cancels a turn's own wait the way a watcher's task can be cancelled.
        """
        agent = _MuteAgent()
        state, _ = self._poll(agent, unreadable_limit=None, max_polls=7)
        self.assertEqual(state, "")
        self.assertEqual(agent.status_calls, 7)

    def test_a_raise_is_not_an_answer_and_says_so(self) -> None:
        """The distinction the in-turn wait reports progress on.

        "The op said nothing useful" and "the op said nothing at all" are different
        news, and only the poll knows which it saw.
        """
        ticks: list = []
        agent = _MuteAgent(raises=True)
        self._poll(agent, unreadable_limit=2, on_tick=ticks.append)
        self.assertTrue(ticks)
        self.assertFalse(any(t.answered for t in ticks))

        ticks.clear()
        self._poll(_MuteAgent(), unreadable_limit=2, on_tick=ticks.append)
        self.assertTrue(all(t.answered for t in ticks))

    def test_a_tick_carries_the_fields_a_run_is_reported_by(self) -> None:
        """Shape-driven: a field list, not a parser per tool.

        A badge says which node a job landed on and which pid a build is; both arrive
        through this copy, and a status op that starts reporting one needs no change
        here.
        """
        class _Agent:
            async def run_tool(self, tool, args, execution_context=None,
                                record_observations=True):
                return json.dumps({"state": "running", "nodes": ["gpu007"],
                                   "scheduler": "hpc1", "pid": 4242,
                                   "command": "make -j64", "blether": "ignored"})

        ticks: list = []
        self._poll(_Agent(), max_polls=1, on_tick=ticks.append)
        self.assertEqual(ticks[0].fields, {"state": "running", "nodes": ["gpu007"],
                                           "scheduler": "hpc1", "pid": 4242,
                                           "command": "make -j64"})

    def test_a_terminal_poll_reports_nothing_as_progress(self) -> None:
        """A run that is over is news of its own, not a progress tick."""
        ticks: list = []
        self._poll(_ScriptedAgent(states=["done"], summary={}), on_tick=ticks.append)
        self.assertEqual(ticks, [])

    def test_the_probes_are_never_credited_to_the_agent(self) -> None:
        agent = _ScriptedAgent(states=["running", "done"], summary={})
        self._poll(agent)
        self.assertEqual(agent.observed, [False, False])


class TheDispatchAdoptsHandedOverRunsTests(unittest.TestCase):
    """A result reporting runs still going has them adopted, whatever else it says, failed
    results included.

    A descriptor must name a job and a poll op; a run that is not there retires as unknown.
    """

    def _agent(self, result_text: str):
        async def run_tool(name, args, execution_context=None,
                           run_auto_validation=True, call_id=""):
            return result_text

        approvals = types.SimpleNamespace(batch=types.SimpleNamespace(
            record_snapshot=lambda p: None, snapshots={}))
        return types.SimpleNamespace(
            _normalize_arguments=lambda a: (json.loads(a) if isinstance(a, str)
                                            else dict(a)),
            tool_caps={"spawn_agent": ToolCaps(name="spawn_agent",
                                               capabilities={BACKGROUNDABLE})},
            get_tool_file_targets=lambda n, a: [],
            approvals=approvals,
            run_tool=run_tool,
            rewrite_tool_for_context=lambda n, a: (n, a),
            workspace_root="", registered=[], turn=TurnState(), tools=[])

    @staticmethod
    def _descriptor(key: str) -> dict:
        return {"server": "bash", "job_key": key, "kind": "shell-command",
                "run_dir": f"/state/sessions/p/subagents/sub-1/jobs/{key}",
                "status_op": {"tool": "bash_job",
                              "args": {"job_key": key,
                                       "run_dir": f"/state/sessions/p/subagents/"
                                                  f"sub-1/jobs/{key}"}}}

    def _dispatch(self, result_text: str) -> list[dict]:
        from mimir.tests.support.context import build_execution_context
        from mimir.client.query_engine import dispatch as dispatch_module

        agent = self._agent(result_text)
        agent.host = lent(register=lambda d: (agent.registered.append(d), True)[1],
                          watched=lambda: [])
        asyncio.run(dispatch_module.dispatch_tool_calls(
            [{"id": "1", "function": {"name": "spawn_agent", "arguments": "{}"}}],
            agent, [], build_execution_context(), bound=list))
        return agent.registered

    def test_a_failed_handoff_still_has_its_live_runs_adopted(self) -> None:
        """The payload that most needs adopting is the one that failed."""
        registered = self._dispatch(json.dumps({
            "status": "error",
            "error": "This sub-agent was stopped after about 30 minutes",
            "background_jobs": [self._descriptor("j1")]}))
        self.assertEqual([d["job_key"] for d in registered], ["j1"])

    def test_a_launch_and_a_handover_in_one_result_both_land(self) -> None:
        """A detached child is itself a run, and may leave others behind.

        Its own handle is the singular key; what it left going is the plural one, and
        reading only the first is how the rest went unwatched.
        """
        registered = self._dispatch(json.dumps({
            "status": "ok",
            "background_job": {"server": "agent", "kind": "sub-agent",
                               "job_key": "child-1",
                               "status_op": {"tool": "subagent_job",
                                             "args": {"job_key": "child-1"}}},
            "background_jobs": [self._descriptor("j1")]}))
        self.assertEqual(sorted(d["job_key"] for d in registered), ["child-1", "j1"])

    def test_the_adopted_handle_keeps_the_directory_it_arrived_with(self) -> None:
        """Without it the parent resolves the handle against its own session, finds
        nothing, and reads that as a run that ended."""
        registered = self._dispatch(json.dumps({
            "status": "error", "error": "out of time",
            "background_jobs": [self._descriptor("j1")]}))
        self.assertEqual(registered[0]["status_op"]["args"]["run_dir"],
                         "/state/sessions/p/subagents/sub-1/jobs/j1")


class RegisterBgJobTests(unittest.TestCase):
    """``_register_bg_job``'s refusals: each one must say so.

    Its return value is the whole contract — False means no watcher is holding the
    run, and the caller must await it in-turn instead. Refusing silently is what made
    a run finish into nothing with no line anywhere to explain it.
    """

    def _worker(self) -> object:
        from mimir.client.ui.ws.worker.worker import AgentWorker
        w = AgentWorker("test-model", start=False)
        w.session_id = None
        return w

    def test_descriptor_without_a_key_is_refused_out_loud(self) -> None:
        w = self._worker()
        with self.assertLogs("mimir.client.query_engine.jobs.watcher", "WARNING") as log:
            self.assertFalse(w.jobs.register({"server": "bash", "status_op": {}}))
        self.assertIn("job_key", "\n".join(log.output))
        self.assertEqual(w.jobs.watches, {})

    def test_non_dict_descriptor_is_refused_out_loud(self) -> None:
        w = self._worker()
        with self.assertLogs("mimir.client.query_engine.jobs.watcher", "WARNING") as log:
            self.assertFalse(w.jobs.register("not a descriptor"))
        self.assertIn("not a dict", "\n".join(log.output))

    def test_no_running_loop_is_refused_out_loud(self) -> None:
        """Called off the worker loop there is nothing to host the watcher."""
        w = self._worker()
        with self.assertLogs("mimir.client.query_engine.jobs.watcher", "WARNING") as log:
            self.assertFalse(w.jobs.register({"job_key": "fast",
                                               "status_op": {"tool": "bash_job"}}))
        self.assertIn("event loop", "\n".join(log.output))
        self.assertEqual(w.jobs.watches, {})


# ── 3c. The dispatch guards: a watched run is neither polled nor waited on ─────

class _GuardAgent(FakeAgent):
    """Just enough agent for the two dispatch guards."""

    def __init__(self, watched: list[dict] | None = None, *, with_hook: bool = True,
                 shell_tool: str = "bash_run") -> None:
        super().__init__()
        from mimir.client.tools.capabilities import ToolCaps
        self.tool_caps = {
            shell_tool: ToolCaps(name=shell_tool, capabilities=frozenset(),
                                 scope={"args": ["command"], "kind": "command_prefix"}),
            "bash_job": ToolCaps(name="bash_job", capabilities=frozenset()),
        }
        self._watched = watched or []
        if with_hook:
            self.host = lent(watched=lambda: list(self._watched))


def _descriptor(job_key: str = "j1") -> dict:
    """What the bash server hands out, its directory in the op args."""
    return shared_jobs.shell_descriptor(job_key, f"/state/sessions/s1/jobs/{job_key}")


class WatchedRunPollGuardTests(unittest.TestCase):
    def _asks(self, agent, name, args):
        from mimir.client.query_engine.dispatch.admission import (
            _asks_whether_a_watched_run_is_done,
        )
        return _asks_whether_a_watched_run_is_done(agent, name, args)

    def test_state_of_a_watched_run_is_refused(self) -> None:
        agent = _GuardAgent([_descriptor()])
        self.assertEqual(self._asks(agent, "bash_job", {"job_key": "j1"}), "j1")

    def test_an_explicit_default_is_the_same_question(self) -> None:
        """Containment, not equality: spelling out the implicit op must not slip past."""
        agent = _GuardAgent([_descriptor()])
        self.assertEqual(
            self._asks(agent, "bash_job", {"op": "status", "job_key": "j1"}), "j1")

    def test_reading_the_output_stays_allowed(self) -> None:
        """Progress mid-run is information the watcher does not report until the end."""
        agent = _GuardAgent([_descriptor()])
        self.assertIsNone(
            self._asks(agent, "bash_job", {"op": "output", "job_key": "j1"}))

    def test_an_unwatched_run_is_not_guarded(self) -> None:
        agent = _GuardAgent([_descriptor("j1")])
        self.assertIsNone(self._asks(agent, "bash_job", {"job_key": "other"}))

    def test_listing_every_job_is_not_polling_one(self) -> None:
        agent = _GuardAgent([_descriptor()])
        self.assertIsNone(self._asks(agent, "bash_job", {"op": "list"}))

    def test_without_the_hook_the_guard_abstains(self) -> None:
        """The CLI has no watcher, so nothing may be refused on its behalf."""
        agent = _GuardAgent([_descriptor()], with_hook=False)
        self.assertIsNone(self._asks(agent, "bash_job", {"job_key": "j1"}))

    def test_a_raising_hook_abstains(self) -> None:
        agent = _GuardAgent()
        def _boom():
            raise RuntimeError("worker gone")
        agent.host = lent(watched=_boom)
        self.assertIsNone(self._asks(agent, "bash_job", {"job_key": "j1"}))

    def test_a_watched_run_s_own_stop_is_recognised(self) -> None:
        from mimir.client.query_engine.dispatch.admission import stops_a_watched_run
        agent = _GuardAgent([shared_jobs.batch_descriptor("59114")])
        self.assertEqual(stops_a_watched_run(agent, "cluster_cancel", {"job_id": "59114", "confirm": True}), "59114")
        self.assertIsNone(stops_a_watched_run(agent, "cluster_cancel", {"job_id": "59113", "confirm": True}))
        self.assertIsNone(stops_a_watched_run(agent, "cluster_job_status", {"job_id": "59114"}))


class WatchedRunProgressNoteTests(unittest.TestCase):
    """A progress read is allowed, and carries the fact that the run is watched."""

    def _reads(self, agent, name, args):
        from mimir.client.query_engine.dispatch.admission import (
            reads_progress_of_a_watched_run,
        )
        return reads_progress_of_a_watched_run(agent, name, args)

    def test_a_trial_read_without_its_campaign_is_the_watched_one(self) -> None:
        """The campaign only says where the trial is: left out, it is the open one."""
        status = shared_jobs.op("bench_status", name="kern", what="trial", trial=3, campaign="c1")
        agent = _GuardAgent([shared_jobs.descriptor(server="bench", kind="bench-trial",
                                                    job_key="bench-kern-c1-3", status_op=status,
                                                    summary_op=status)])
        self.assertEqual(self._reads(agent, "bench_status",
                                     {"name": "kern", "what": "trial", "trial": 3}),
                         "bench-kern-c1-3")

    def test_output_of_a_watched_run_is_annotated(self) -> None:
        agent = _GuardAgent([_descriptor()])
        self.assertEqual(
            self._reads(agent, "bash_job", {"op": "output", "job_key": "j1"}), "j1")

    def test_state_question_is_not_a_progress_read(self) -> None:
        agent = _GuardAgent([_descriptor()])
        self.assertIsNone(self._reads(agent, "bash_job", {"job_key": "j1"}))

    def test_an_unwatched_run_is_not_annotated(self) -> None:
        agent = _GuardAgent([_descriptor("j1")])
        self.assertIsNone(
            self._reads(agent, "bash_job", {"op": "output", "job_key": "other"}))

    def test_without_the_hook_nothing_is_annotated(self) -> None:
        agent = _GuardAgent([_descriptor()], with_hook=False)
        self.assertIsNone(
            self._reads(agent, "bash_job", {"op": "output", "job_key": "j1"}))

    def test_the_note_leaves_the_payload_readable(self) -> None:
        """Appended after the JSON, like the launch note: the payload still parses."""
        from mimir.client.query_engine.dispatch.admission import watched_progress_note
        from mimir.client.protocol.tool_result import parse_tool_payload
        raw = json.dumps({"status": "ok", "state": "running", "job_key": "j1"})
        note = watched_progress_note("j1")
        self.assertIn("end your turn", note)
        self.assertEqual(parse_tool_payload(raw + note)["state"], "running")


class RunMarksTests(unittest.TestCase):
    """What names a run: its descriptor's ids and paths, and those its status answers carry."""

    def test_a_scheduler_answer_names_its_id_its_directory_and_its_log(self) -> None:
        from mimir.client.query_engine.jobs.poll import run_marks
        marks = run_marks({"state": "running", "job_id": "42", "job_dir": "/s/hpc_jobs/x",
                           "log": "/w/job-42.log", "phase": "build"})
        self.assertEqual(marks, {"42", "/s/hpc_jobs/x", "/w/job-42.log"})

    def test_a_run_of_several_submissions_names_each(self) -> None:
        from mimir.client.query_engine.jobs.poll import run_marks
        marks = run_marks({"state": "running", "trial": 3,
                           "jobs": [{"id": "7", "plan": "build", "log": "/t/job-7.log"},
                                    {"id": "8", "plan": "run", "log": "/t/job-8.log"}]})
        self.assertEqual(marks, {"7", "/t/job-7.log", "8", "/t/job-8.log"})

    def test_a_descriptor_names_its_key_directory_and_op_ids(self) -> None:
        from mimir.client.query_engine.jobs.watcher import descriptor_marks
        self.assertEqual(descriptor_marks(shared_jobs.batch_descriptor("42")), {"42"})
        self.assertEqual(descriptor_marks(_descriptor()),
                         {"j1", "/state/sessions/s1/jobs/j1"})

    def test_a_watch_keeps_what_its_polls_named(self) -> None:
        from mimir.client.query_engine.jobs import RunWatcher

        class _Watcher(RunWatcher):
            first_interval = max_interval = 0.0

            def __init__(self) -> None:
                super().__init__()
                self.answers = [{"state": "running", "log": "/w/job-42.log"}, {"state": "done"}]
                self.seen: list[list[str]] = []

            def tool_runner(self):
                async def run(name, args, **kw):
                    self.seen.append(self.watched_marks())
                    return self.answers.pop(0)
                return run

            def deliver(self, event):
                pass

        async def drive(w):
            self.assertTrue(w.register(shared_jobs.batch_descriptor("42")))
            await asyncio.gather(*[x.task for x in list(w.watches.values())])
            return w

        w = asyncio.run(drive(_Watcher()))
        self.assertEqual(w.seen, [["42"], ["/w/job-42.log", "42"]])
        self.assertEqual(w.watched_marks(), [])


class BlockingWaitGuardTests(unittest.TestCase):
    def _waits(self, agent, command, name="bash_run"):
        from mimir.client.query_engine.dispatch.admission import _waits_by_blocking_the_turn
        return _waits_by_blocking_the_turn(agent, name, {"command": command})

    _LOG = "/state/sessions/s1/jobs/j1/run.log"

    def test_a_sleep_then_a_read_of_the_watched_run_is_refused(self) -> None:
        agent = _GuardAgent([_descriptor()])
        self.assertTrue(self._waits(agent, f"sleep 60; tail -2 {self._LOG}"))
        self.assertTrue(self._waits(agent, "sleep 60 && cat j1.log"))

    def test_a_read_of_a_batch_job_names_it_by_its_id(self) -> None:
        agent = _GuardAgent([shared_jobs.batch_descriptor("123456")])
        self.assertTrue(self._waits(agent, "sleep 30; tail -5 job-123456.log"))
        self.assertFalse(self._waits(agent, "sleep 30; tail -5 job-1234567.log"))

    def test_a_relative_path_is_read_from_the_workspace_root(self) -> None:
        agent = _GuardAgent([_descriptor()])
        agent.workspace_root = "/state"
        self.assertTrue(self._waits(agent, "sleep 9; tail sessions/s1/jobs/j1/run.log"))

    def test_a_bare_sleep_runs_while_a_run_is_watched(self) -> None:
        """Nothing in it says which run it waits for: it may be work of its own."""
        self.assertFalse(self._waits(_GuardAgent([_descriptor()]), "sleep 60"))

    def test_a_sleep_before_a_read_of_something_else_runs(self) -> None:
        """A file no watched run names is no read of that run."""
        agent = _GuardAgent([_descriptor()])
        self.assertFalse(self._waits(agent, "sleep 5; cat server.log"))

    def test_a_leading_sleep_runs_when_nothing_is_watched(self) -> None:
        """With no run held, a wait is the only way to wait: refusing it says a run is
        watched that is not."""
        self.assertFalse(self._waits(_GuardAgent([]), f"sleep 60; tail -2 {self._LOG}"))

    def test_a_wait_for_work_of_its_own_is_allowed(self) -> None:
        """A server started a moment ago is not the watched run."""
        agent = _GuardAgent([_descriptor()])
        self.assertFalse(self._waits(agent, "sleep 2 && ./client --ping"))

    def test_wrappers_and_env_assignments_are_seen_through(self) -> None:
        agent = _GuardAgent([_descriptor()])
        self.assertTrue(self._waits(agent, f"FOO=1 sleep 60; tail {self._LOG}"))
        self.assertTrue(self._waits(agent, f"env sleep 90 && cat {self._LOG}"))

    def test_sleep_that_is_not_the_leading_program_is_allowed(self) -> None:
        """A flag named --sleep is not a wait, and work already done is not one either."""
        agent = _GuardAgent([_descriptor()])
        self.assertFalse(self._waits(agent, "./run.sh --sleep 60"))
        self.assertFalse(self._waits(agent, "make -j8; sleep 1"))

    def test_a_tool_that_takes_no_command_line_abstains(self) -> None:
        agent = _GuardAgent([_descriptor()])
        self.assertFalse(self._waits(agent, "sleep 60", name="bash_job"))




# ── 3a. CLI efficient-await: poll in-turn (no model calls), append the summary ──

class AwaitBackgroundJobTests(unittest.TestCase):
    def _run(self, agent, descriptor, result):
        from mimir.client.query_engine.jobs import background as al

        async def _drive():
            orig = asyncio.sleep

            async def _fast(_):
                await orig(0)
            asyncio.sleep = _fast
            try:
                return await al.await_background_job(descriptor, agent, result)
            finally:
                asyncio.sleep = orig
        return asyncio.run(_drive())

    def _descriptor(self) -> dict:
        return {"status_op":  {"tool": "bench_status", "args": {}},
                "summary_op": {"tool": "bench_status", "args": {"op": "results"}}}

    def test_awaits_then_folds_in_summary(self) -> None:
        agent = _ScriptedAgent(states=["running", "running", "done"],
                               summary={"verdict": "accept"})
        out = self._run(agent, self._descriptor(), '{"status":"ok"}')
        self.assertIn("[background:awaited]", out)
        self.assertIn("done", out)
        self.assertIn("accept", out)
        self.assertGreaterEqual(agent.status_calls, 3)

    def test_the_users_stop_ends_the_wait(self) -> None:
        # Nothing checked the flag: a turn waiting on a run could only be left by
        # the run ending — for 100 000 polls, about three weeks.
        import threading

        agent = _ScriptedAgent(states=["running"] * 50, summary={})
        agent.turn.cancel_flag = threading.Event()
        agent.turn.cancel_flag.set()
        with self.assertRaises(asyncio.CancelledError):
            self._run(agent, self._descriptor(), '{"status":"ok"}')
        self.assertEqual(agent.status_calls, 0)

    def test_a_status_op_that_never_answers_a_state_ends_the_wait(self) -> None:
        agent = _MuteAgent()
        out = self._run(agent, self._descriptor(), '{"status":"ok"}')
        self.assertIn("'unknown'", out)


# ── 4. Auto-resume: the wake text the session synthesizes from job_complete ────

class WakeTextTests(unittest.TestCase):
    def _wake(self, ev: dict) -> str:
        from mimir.client.query_engine.jobs.wakes import wake_text
        return wake_text(ev)

    def test_accept_summary_is_enriched(self) -> None:
        ev = {"job_key": "wave1d", "state": "done",
              "summary": {"verdict": "accept", "primary_metric": "time_s",
                          "best": {"primary_value": 0.0073},
                          "next_step": "continue the loop"}}
        out = self._wake(ev)
        self.assertIn("wave1d", out)
        self.assertIn("accept", out)
        self.assertIn("0.0073", out)
        self.assertIn("continue the loop", out)

    def test_the_answer_survives_an_echo_that_would_fill_the_budget(self) -> None:
        # What a sub-agent wake did: the task the caller had written itself came first in
        # the record and spent all 2000 characters, so the answer it was resumed for was
        # cut off entirely and only a second tool call recovered it.
        ev = {"job_key": "sub-401c9590", "kind": "sub-agent", "state": "done",
              "summary_op": {"tool": "subagent_job", "args": {"op": "result"}},
              "summary": {"state": "done", "task": "Enumerate every pair. " + "x" * 4000,
                          "answer": "The (i%2,j%2,k%2) colouring is exact.",
                          "completed": True}}
        out = self._wake(ev)
        self.assertIn("The (i%2,j%2,k%2) colouring is exact.", out)
        # Every field is clipped on its own (_WAKE_VALUE_LIMIT), so a long echo cannot
        # spend a budget the fields after it still need.
        self.assertLess(out.count("x"), 520)
        self.assertIn("Enumerate every pair.", out)   # but still enough to recognise it

    def test_a_cut_wake_says_where_the_whole_of_it_is(self) -> None:
        ev = {"job_key": "sub-1", "kind": "sub-agent", "state": "done",
              "summary_op": {"tool": "subagent_job", "args": {"op": "result"}},
              "summary": {"answer": "y" * 5000}}
        out = self._wake(ev)
        self.assertIn("cut", out)
        self.assertIn("subagent_job", out)

    def test_an_uncut_wake_names_no_op_at_all(self) -> None:
        ev = {"job_key": "sub-1", "kind": "sub-agent", "state": "done",
              "summary_op": {"tool": "subagent_job", "args": {"op": "result"}},
              "summary": {"answer": "short"}}
        self.assertNotIn("subagent_job", self._wake(ev))

    def test_a_key_the_client_does_not_know_keeps_its_place(self) -> None:
        # Passing the payload through is still the rule: the ordering is the one liberty
        # taken, and it drops nothing.
        out = self._wake({"job_key": "j", "state": "done",
                          "summary": {"blocked_by_mode": ["write_file"], "hpc_queue": "gpu"}})
        self.assertIn("blocked_by_mode", out)
        self.assertIn("gpu", out)

    def test_a_shell_job_is_not_told_to_review_a_bench(self) -> None:
        # The bug this whole family exists to prevent: a two-hour compile finishing and
        # the wake telling the model to read a bench's results and continue an optimization
        # loop that does not exist. The client does not know what kind of job ran, so
        # it may not name an op of its own — it passes the job's own record through.
        out = self._wake({
            "job_key": "20260909T170922Z-d123", "kind": "shell-command", "state": "done",
            "server": "bash",
            "status_op": {"tool": "bash_job", "args": {}},
            "summary": {"state": "done", "exit_code": 0,
                        "log_tail": "[100%] Built target sem-solver"},
        })
        self.assertNotIn("bench_status", out)
        self.assertNotIn("optimization loop", out)
        self.assertNotIn("sacct", out)
        self.assertIn("finished", out)
        self.assertIn("Built target sem-solver", out)     # its own result, passed through
        self.assertIn("exit_code", out)

    def test_the_record_reads_as_lines_not_as_one_json_string(self) -> None:
        # What a reconnect used to show: the whole status payload dumped as JSON on one
        # line, most of it a command built out of absolute paths, with the job key and
        # the state said twice — once in the head line and again inside the braces.
        out = self._wake({
            "job_key": "20261002T113840Z-1fd3", "kind": "shell-command", "state": "done",
            "summary": {"status": "ok", "job_key": "20261002T113840Z-1fd3",
                        "command": "python3 " + "/very/long/path/parse.py " * 40,
                        "pid": 1245126, "elapsed_s": 340.2, "returncode": 0,
                        "output": "DONE\n"},
        })
        self.assertIn("\n  returncode: 0", out)
        self.assertIn("\n  elapsed_s: 340.2", out)
        self.assertNotIn('{"status"', out)
        # The key the head line already said is not repeated in the body.
        self.assertEqual(out.count("20261002T113840Z-1fd3"), 1)
        # And the one oversized field is clipped on its own, not by cutting the record.
        self.assertIn("[cut:", out)
        self.assertIn("output: DONE", out)

    def test_a_multi_line_field_is_indented_under_its_key(self) -> None:
        out = self._wake({"job_key": "j", "state": "done",
                          "summary": {"log_tail": "line one\nline two"}})
        self.assertIn("  log_tail:\n    line one\n    line two", out)

    def test_a_crashed_shell_job_carries_its_log_not_slurm_advice(self) -> None:
        out = self._wake({
            "job_key": "j", "kind": "shell-command", "state": "crashed", "server": "bash",
            "summary": {"state": "crashed", "exit_code": 1,
                        "log_tail": "CMake Error: no CUDA toolset found"},
        })
        self.assertIn("crashed", out)
        self.assertIn("CMake Error", out)
        self.assertNotIn("sacct", out)
        self.assertNotIn("bench_status", out)

    def test_a_server_authored_next_step_is_relayed_verbatim(self) -> None:
        # An instruction that came from something which knows the job is the one thing
        # worth repeating — a bench's trial writes one.
        out = self._wake({"job_key": "wave1d", "kind": "bench-trial",
                          "state": "done",
                          "summary": {"verdict": "accept",
                                      "next_step": "bench_status(what='trial')"}})
        self.assertIn("verdict=accept", out)
        self.assertIn("bench_status(what='trial')", out)

    def test_a_job_with_no_summary_points_at_its_own_status_op(self) -> None:
        # cluster_submit declares no summary_op. The descriptor's own status tool is
        # registry data travelling on the event, so naming it is not the client
        # choosing a tool — and it is the only thing left to point at.
        out = self._wake({"job_key": "9001", "kind": "batch-job", "state": "crashed",
                          "status_op": {"tool": "cluster_job_status", "args": {}},
                          "summary": {}})
        self.assertIn("crashed", out)
        self.assertIn("cluster_job_status", out)

    def test_a_job_that_cannot_be_tracked_says_so(self) -> None:
        out = self._wake({"job_key": "j", "kind": "shell-command", "state": "unknown",
                          "reason": "'bash_job' returned no state", "summary": {}})
        self.assertIn("no longer be tracked", out)
        self.assertIn("returned no state", out)

    def test_an_oversized_summary_is_cut_and_says_so(self) -> None:
        out = self._wake({"job_key": "j", "state": "done",
                          "summary": {"log_tail": "x" * 50_000}})
        self.assertLess(len(out), 4_000)
        self.assertIn("cut:", out)


# ── 5. The wake belongs to the session that launched the job ───────────────────

class _FakeWS:
    """Collects the frames a session would have sent to its client."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


class _FakeWorker:
    """Records submitted turns, the way AgentWorker's query queue would."""

    def __init__(self, watching: list[str] | None = None) -> None:
        self.submitted: list[tuple] = []
        self.steered: list[str] = []
        self.query_session_id = None
        self._agent = types.SimpleNamespace(context_mode="flat")
        self.model = "test-model"
        self.watching = list(watching or [])
        self.human = HumanBridge(self)
        self.jobs = JobWatcher(self)

    def submit_query(self, text, history, session_id=None) -> None:
        self.submitted.append((text, list(history), session_id))
        self.query_session_id = session_id

    def submit_steer(self, text) -> None:
        self.steered.append(text)

    def full_history(self):
        return None

    def is_busy(self) -> bool:
        return self.query_session_id is not None

    def watched_job_keys(self) -> list[str]:
        return list(self.watching)

    def checkin_jobs(self) -> list[dict]:
        return [{"job_key": k, "kind": "shell-command", "state": "running"}
                for k in self.watching]

    def drain(self) -> list[dict]:
        """The real worker's single choke point, stamping each event with its session.

        What the pump calls. Tests that only need "a worker" leave ``out_q`` unset and
        never get here.
        """
        out = []
        q = getattr(self, "out_q", None)
        while q is not None and not q.empty():
            ev = q.get_nowait()
            if isinstance(ev, dict):
                ev.setdefault("session_id",
                              self.query_session_id or getattr(self, "session_id", None))
            out.append(ev)
        return out


class DetachedSessionResumeTests(unittest.TestCase):
    """A two-hour build outlives the conversation on screen.

    Its result belongs to the session that asked for it. Dropped into whichever one the
    user happens to be reading, it is an answer to a question that conversation never
    put — and the conversation that did put it never hears back.
    """

    def setUp(self) -> None:
        import shutil
        import tempfile
        from mimir.client.ui.ws.connection.connection import Connection

        self._tmp = tempfile.mkdtemp(prefix="mimir-detached-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        pin_state_dir(self, self._tmp)

        self.ws, self.worker = _FakeWS(), _FakeWorker()
        self.session = Connection(self.ws, FakePool(self.worker))

        # A: the conversation that launched the job. B: the one being read now.
        self.a = self.session.store.new_session()
        self.a.title = "Install the toolchain"
        self.a.llm_history = [{"role": "user", "content": "build it"}]
        self.a.llm_history_full = list(self.a.llm_history)
        self.session.store.save_session(self.a)

        self.b = self.session.store.new_session()
        self.session.store.save_session(self.b)
        self.session.view.active_session_id = self.b.id
        self.session.view.conv = self.session.pool.conversations.get(self.b.id)
        self.session.view.conv.history = [{"role": "user", "content": "something else"}]
        self.session.view.conv.record.llm_history_full = list(self.session.view.conv.history)

    def _event(self, **over) -> dict:
        ev = {"type": "job_complete", "job_key": "20260909T170922Z-d123",
              "kind": "shell-command", "state": "done", "session_id": self.a.id,
              "status_op": {"tool": "bash_job", "args": {}},
              "summary": {"state": "done", "exit_code": 0, "log_tail": "Built target"}}
        ev.update(over)
        return ev

    def test_the_wake_runs_against_the_launching_session_not_the_visible_one(self) -> None:
        self.session.pool.wakes.consume(self._event())

        self.assertEqual(len(self.worker.submitted), 1)
        _text, history, session_id = self.worker.submitted[0]
        self.assertEqual(session_id, self.a.id)
        self.assertEqual(history[0]["content"], "build it")   # A's own history
        self.assertIn("Built target", history[-1]["content"])

        stored_a = self.session.store.load_session(self.a.id)
        self.assertEqual(len(stored_a.llm_history), 2)
        self.assertTrue(any("🔔" in m.get("text", "")
                            for m in stored_a.display_messages))

        # B — the conversation on screen — is untouched.
        self.assertEqual(self.session.view.conv.history, [{"role": "user", "content": "something else"}])
        self.assertEqual(self.session.view.conv.display, [])

    def test_a_detached_answer_is_written_to_its_own_session(self) -> None:
        self.session.pool.wakes.consume(self._event())
        answer = {"type": "answer", "text": "Build finished, 0 errors.",
                  "session_id": self.a.id}

        # Filtered out of this socket's stream, it is still written: the pump commits
        # every answer into its own conversation, whichever one is on screen.
        self.assertTrue(self.session.screen.is_foreign_event(answer))
        self.session.pool.writer.commit_turn(answer, {})

        stored_a = self.session.store.load_session(self.a.id)
        self.assertEqual(stored_a.llm_history[-1],
                         {"role": "assistant", "content": "Build finished, 0 errors."})
        self.assertTrue(any(m.get("text") == "Build finished, 0 errors."
                            for m in stored_a.display_messages))
        self.assertEqual(self.session.view.conv.history,
                         [{"role": "user", "content": "something else"}])

    def test_two_detached_turns_are_tracked_apart(self) -> None:
        # Two builds can finish into two different conversations before either
        # answers; the second wake must not evict the first's bookkeeping.
        c = self.session.store.new_session()
        c.llm_history = [{"role": "user", "content": "other work"}]
        c.llm_history_full = list(c.llm_history)
        self.session.store.save_session(c)

        self.session.pool.wakes.consume(self._event())
        self.session.pool.wakes.consume(
            self._event(session_id=c.id, job_key="other-job"))

        self.session.pool.writer.commit_turn(
            {"type": "answer", "text": "A done", "session_id": self.a.id}, {})
        self.session.pool.writer.commit_turn(
            {"type": "answer", "text": "C done", "session_id": c.id}, {})

        self.assertEqual(self.session.store.load_session(self.a.id).llm_history[-1],
                         {"role": "assistant", "content": "A done"})
        self.assertEqual(self.session.store.load_session(c.id).llm_history[-1],
                         {"role": "assistant", "content": "C done"})

    def test_a_wake_for_the_visible_session_lands_in_it(self) -> None:
        self.session.pool.wakes.consume(self._event(session_id=self.b.id))
        self.assertEqual(self.worker.submitted[0][2], self.b.id)
        self.assertIn("Built target", self.session.view.conv.history[-1]["content"])
        self.assertTrue(any("🔔" in m.get("text", "")
                            for m in self.session.view.conv.display))

    def test_a_prompt_from_a_detached_turn_still_reaches_the_user(self) -> None:
        # An approval or a question parks the turn until it is answered. Filtered as
        # foreign — which it is — it would park that turn forever.
        for kind in ("approval", "user_question"):
            with self.subTest(kind=kind):
                self.assertFalse(
                    self.session.screen.is_foreign_event({"type": kind, "session_id": self.a.id}))
        self.assertTrue(
            self.session.screen.is_foreign_event({"type": "token", "session_id": self.a.id}))

    def test_a_message_typed_here_is_not_steered_into_a_detached_turn(self) -> None:
        self.worker.query_session_id = self.a.id      # a detached turn is running
        self.assertFalse(self.session.screen.running_turn_is_ours())
        self.worker.query_session_id = self.b.id      # our own turn is running
        self.assertTrue(self.session.screen.running_turn_is_ours())


# ── 6. A burst of finished jobs is one turn, not one turn apiece ───────────────

class WakeCoalescingTests(unittest.TestCase):
    """Jobs finishing together wake one turn, not one each."""

    def setUp(self) -> None:
        import shutil
        import tempfile
        from mimir.client.ui.ws.connection.connection import Connection

        self._tmp = tempfile.mkdtemp(prefix="mimir-coalesce-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        pin_state_dir(self, self._tmp)

        self.ws, self.worker = _FakeWS(), _FakeWorker()
        self.session = Connection(self.ws, FakePool(self.worker))
        self.here = self.session.store.new_session()
        self.session.store.save_session(self.here)
        self.session.view.active_session_id = self.here.id
        self.session.view.conv = self.session.pool.conversations.get(self.here.id)
        self.session.view.conv.history = [{"role": "user", "content": "go"}]
        self.session.view.conv.record.llm_history_full = list(self.session.view.conv.history)
        # The steers the loop confirmed reading (``steer_injected``).
        self.read: list[str] = []

    def _event(self, job_key: str, session_id: str | None = None) -> dict:
        return {"type": "job_complete", "job_key": job_key, "kind": "shell-command",
                "state": "done", "session_id": session_id or self.here.id,
                "status_op": {"tool": "bash_job", "args": {}},
                "summary": {"state": "done", "exit_code": 0}}

    def _running(self, session_id: str | None) -> None:
        """Pretend a turn of *session_id* is in flight."""
        self.worker.query_session_id = session_id

    def _wake(self, ev: dict) -> None:
        self.session.pool.wakes.consume(ev)

    def _inject(self, text: str) -> None:
        """The loop took this steer in at a step boundary, and said so."""
        self.read.append(text)
        self.session.pool.wakes.steered(self.here.id, text)

    def _answer(self) -> None:
        """The turn answers; what it never read travels on the answer, as the worker
        puts it there."""
        self._running(None)
        unread = [t for t in self.worker.steered if t not in self.read]
        self.session.pool.wakes.after_turn(self.session.view.conv,
                                           {"_unconsumed_steer": unread})

    # ── idle: unchanged behaviour ────────────────────────────────────────────

    def test_a_job_finishing_while_idle_starts_its_turn_at_once(self) -> None:
        self._wake(self._event("j1"))
        self.assertEqual(len(self.worker.submitted), 1)
        self.assertIn("j1", self.worker.submitted[0][0])
        self.assertEqual(self.worker.steered, [])

    # ── busy: steered into the turn that is already running ──────────────────

    def test_a_job_finishing_mid_turn_is_handed_to_that_turn(self) -> None:
        self._running(self.here.id)
        self._wake(self._event("j1"))
        # No second turn: the running one is told, and carries on.
        self.assertEqual(self.worker.submitted, [])
        self.assertEqual(len(self.worker.steered), 1)
        self.assertIn("j1", self.worker.steered[0])

    def test_a_burst_becomes_one_catch_up_turn(self) -> None:
        self._running(self.here.id)
        for key in ("j1", "j2", "j3"):
            self._wake(self._event(key))
        self.assertEqual(self.worker.submitted, [])
        self._answer()
        # One turn, naming all three — not three turns naming one each.
        self.assertEqual(len(self.worker.submitted), 1)
        text = self.worker.submitted[0][0]
        for key in ("j1", "j2", "j3"):
            self.assertIn(key, text)

    def _drained_frame(self, ev: dict) -> dict:
        """The frame the drain loop sends the client *for ev*.

        Picked by type rather than by position: handling a finished run also refreshes
        the session rows — one run fewer — and which of the two leaves first is not what
        these tests are about.
        """
        events = [ev]
        self.worker.drain = lambda: [events.pop()] if events else []

        async def run() -> None:
            # The pump owns the draining now, so turn its crank once to move the event
            # off the worker and into this connection's subscription; the drain loop
            # then forwards what arrived.
            self.session.view.sub = self.session.pool.bus.subscribe()
            self.session.pool.bus.pump_once()
            task = asyncio.create_task(self.session._drain_loop())
            # Waited for by type: handling a finished run also refreshes the session
            # rows, so "a frame arrived" is not "the frame arrived".
            while not any(f.get("type") == ev.get("type") for f in self.ws.sent):
                await asyncio.sleep(0.01)
            task.cancel()

        asyncio.run(asyncio.wait_for(run(), 5))
        for frame in self.ws.sent:
            if frame.get("type") == ev.get("type"):
                return frame
        return self.ws.sent[0]

    def test_one_run_announced_twice_wakes_the_conversation_once(self) -> None:
        # Two places announce a finished run — the watcher that held it, and a disk
        # scan that found it unspoken-for — and the marker that settles it is written
        # only once the wake reaches a turn. So between the two, the same run can
        # arrive twice; it must not be told twice.
        self._running(self.here.id)
        self._wake(self._event("j1"))
        self._wake(self._event("j1"))
        self._answer()
        submitted = self.worker.submitted[-1][0]
        self.assertEqual(submitted.count("'j1'"), 1)

    def test_a_duplicate_arriving_after_the_turn_began_starts_no_second_one(self) -> None:
        # The first announcement started a turn and settled the run on disk, so a
        # duplicate already in flight is dropped: neither a second turn nor a steer.
        self._wake(self._event("j1"))
        self.assertEqual(len(self.worker.submitted), 1)
        self._wake(self._event("j1"))
        self.assertEqual(len(self.worker.submitted), 1)
        self.assertEqual(len(self.worker.steered), 0)

    def test_a_steered_wake_does_not_tell_the_client_a_turn_began(self) -> None:
        # Seen on 2026-09-18: the client took this flag as a new turn and cleared the
        # running turn's live rows, taking with them a build launched in that step —
        # its row and every progress update addressed to it.
        self._running(self.here.id)
        frame = self._drained_frame(self._event("j1"))
        self.assertFalse(frame["resumes_active_session"])
        self.assertEqual(self.worker.submitted, [])

    def test_a_wake_while_idle_tells_the_client_a_turn_began(self) -> None:
        frame = self._drained_frame(self._event("j1"))
        self.assertTrue(frame["resumes_active_session"])
        self.assertEqual(len(self.worker.submitted), 1)

    def test_an_injected_wake_needs_no_catch_up(self) -> None:
        self._running(self.here.id)
        self._wake(self._event("j1"))
        self._inject(self.worker.steered[0])
        self._answer()
        self.assertEqual(self.worker.submitted, [], "the running turn already had it")

    def test_an_injected_wake_is_settled_so_no_scan_announces_it_again(self) -> None:
        # Seen on 2026-10-14: a Slurm job steered into a running turn and read there was
        # forgotten with no marker, and every later scan — each agent rebuild, each
        # attach — announced it again, one approval card after another.
        from mimir.client.session import jobs_on_disk
        self._running(self.here.id)
        self._wake(self._event("j1"))
        self._wake(self._event("j2"))
        self._inject(self.worker.steered[0])   # j1 only
        reported = {key: os.path.exists(os.path.join(
            jobs_on_disk._job_dir(self.here.id, key, "shell"), shared_jobs.REPORTED))
            for key in ("j1", "j2")}
        self.assertEqual(reported, {"j1": True, "j2": False})

    def test_only_the_unconfirmed_half_is_carried(self) -> None:
        self._running(self.here.id)
        self._wake(self._event("j1"))
        self._wake(self._event("j2"))
        self._inject(self.worker.steered[0])   # j1 only
        self._answer()
        self.assertEqual(len(self.worker.submitted), 1)
        text = self.worker.submitted[0][0]
        self.assertIn("j2", text)
        self.assertNotIn("j1", text)

    # ── the invariant: nothing is ever swallowed ─────────────────────────────

    def test_every_job_is_reported_exactly_once(self) -> None:
        """A steer the loop never took in must still reach a turn.

        This is the failure the opportunistic injection could introduce, and it would
        be invisible in a session: the job finished, the history carries the message,
        and no turn ever reads it.
        """
        self._running(self.here.id)
        for key in ("j1", "j2", "j3"):
            self._wake(self._event(key))
        self._inject(self.worker.steered[1])   # j2 taken in
        self._answer()

        carried = "".join(t for t, _h, _s in self.worker.submitted)
        absorbed = self.worker.steered[1]        # the one the loop confirmed taking in
        for key in ("j1", "j2", "j3"):
            routes = [key in absorbed, key in carried]
            self.assertEqual(routes.count(True), 1,
                             f"{key} reached {routes.count(True)} turns, not exactly one")
        self.assertIn("j2", absorbed)
        self.assertNotIn("j2", carried)

    # ── the record, whichever route the wake took ────────────────────────────

    def test_a_steered_wake_is_still_written_to_the_record(self) -> None:
        """The log is how the mechanism is checked; the quiet route must appear in it.

        The history is the one thing it must NOT write: the running turn receives the
        wake in its own messages, and adding it here as well put the same text in twice.
        """
        before = list(self.session.view.conv.history)
        self._running(self.here.id)
        self._wake(self._event("j1"))
        self.assertEqual(self.worker.submitted, [])
        self.assertTrue(any("🔔" in m.get("text", "")
                            for m in self.session.view.conv.display))
        self.assertEqual(self.session.view.conv.history, before)

    def test_a_steered_wake_is_recorded_once_even_if_a_later_flush_retells_it(self) -> None:
        """The re-tell is for the model, not for the record.

        An unconfirmed steer must still reach a turn, so the catch-up message repeats
        it — but the user was already shown it and the log already has it. Counting it
        twice was the first thing this coalescing got wrong.
        """
        self._running(self.here.id)
        self._wake(self._event("jA"))            # steered
        self._running(None)
        self._wake(self._event("jB"))            # idle → flushes jA and jB together

        notes = [m for m in self.session.view.conv.display if "🔔" in m.get("text", "")]
        self.assertEqual(len(notes), 2, "one notice per job, not one per telling")
        # The model is told about both, because jA's steer was never confirmed read.
        self.assertEqual(len(self.worker.submitted), 1)
        text = self.worker.submitted[0][0]
        self.assertIn("jA", text)
        self.assertIn("jB", text)
        # ...but the history carries jA once, not once per route.
        occurrences = sum(str(m.get("content", "")).count("jA") for m in self.session.view.conv.history)
        self.assertEqual(occurrences, 1)

    # ── a wake for another conversation is never steered into this turn ──────

    def test_a_detached_wake_is_not_injected_into_the_visible_turn(self) -> None:
        other = self.session.store.new_session()
        self.session.store.save_session(other)
        self._running(self.here.id)          # the turn in flight is THIS session's
        self._wake(self._event("j9", session_id=other.id))
        self.assertEqual(self.worker.steered, [], "that turn is not its conversation")
        self.assertEqual(len(self.worker.submitted), 1)
        self.assertEqual(self.worker.submitted[0][2], other.id)


# ── 10. The check-in cycle: a run that says nothing is a run going wrong unseen ──

class CheckinScheduleTests(unittest.IsolatedAsyncioTestCase):
    """A detached run is silent between its launch and its end.

    Three bulletins break that silence while being wrong is still cheap to act on.
    They are emitted from what the watcher has already seen, so they cost no status
    traffic at all — only the short turn the session may spend on them.
    """

    def setUp(self) -> None:
        from mimir.client.ui.ws.worker import worker as ws_worker
        self.ws_worker = ws_worker
        self.worker = ws_worker.AgentWorker("test-model", start=False)
        self.worker.jobs = JobWatcher(self.worker)
        self.worker.out_q = __import__("queue").Queue()

    def _watch(self, key: str, status: dict | None = None, done: bool = False):
        """A watcher entry. ``_checkin_cycle`` asks its task only whether it is done."""
        task = asyncio.get_event_loop().create_future()
        if done:
            task.set_result(None)
        else:
            self.addCleanup(task.cancel)
        watch = _Watch(task, {"job_key": key, "kind": "shell-command"},
                                      status or {"state": "running"})
        self.worker.jobs.watches[key] = watch
        return watch

    def _emitted(self) -> list[dict]:
        out = []
        while not self.worker.out_q.empty():
            out.append(self.worker.out_q.get_nowait())
        return out

    async def _run_cycle(self, session_id: str = "s1", ticks: int = 6) -> list[float]:
        """Run the cycle with sleeps recorded instead of waited. Returns the delays.

        The schedule has no last point — it is hourly for as long as a run lasts — so
        the harness is what ends it: after *ticks* the jobs are taken away, which is
        the one thing that stops it in production too.
        """
        slept: list[float] = []

        async def _sleep(delay: float) -> None:
            slept.append(delay)
            if len(slept) >= ticks:
                self.worker.jobs.watches.clear()

        from unittest import mock
        with mock.patch.object(self.ws_worker.asyncio, "sleep", _sleep):
            await self.worker.jobs._checkin_cycle(session_id)
        return slept

    async def test_the_ramp_is_thirty_seconds_then_two_ten_and_thirty_minutes(self) -> None:
        self._watch("j1")
        slept = await self._run_cycle(ticks=4)
        self.assertEqual(slept, [30.0, 120.0, 600.0, 1800.0])
        self.assertEqual(len(self._emitted()), 1, "an unchanged run is reported once")

    async def test_a_bulletin_with_nothing_new_is_not_sent(self) -> None:
        """Many jobs, each re-reported as healthy every point, is noise."""
        watch = self._watch("j1", {"state": "running", "phase": "compile",
                                   "elapsed_s": 10, "at": 1.0})
        slept: list[float] = []

        async def _sleep(delay: float) -> None:
            slept.append(delay)
            n = len(slept)
            # The clock moves every tick; the phase only at the third.
            watch.status = {"state": "running",
                            "phase": "link" if n >= 3 else "compile",
                            "elapsed_s": 10 * n, "at": float(n)}
            if n >= 5:
                self.worker.jobs.watches.clear()

        from unittest import mock
        with mock.patch.object(self.ws_worker.asyncio, "sleep", _sleep):
            await self.worker.jobs._checkin_cycle("s1")
        phases = [ev["jobs"][0]["phase"] for ev in self._emitted()]
        self.assertEqual(phases, ["compile", "link"])

    async def test_a_job_ending_is_news(self) -> None:
        self._watch("jA")
        b = self._watch("jB")
        slept: list[float] = []

        async def _sleep(delay: float) -> None:
            slept.append(delay)
            if len(slept) == 2:
                b.task.cancel()
            if len(slept) >= 3:
                self.worker.jobs.watches.clear()

        from unittest import mock
        with mock.patch.object(self.ws_worker.asyncio, "sleep", _sleep):
            await self.worker.jobs._checkin_cycle("s1")
        keys = [{j["job_key"] for j in ev["jobs"]} for ev in self._emitted()]
        self.assertEqual(keys, [{"jA", "jB"}, {"jA"}])

    async def test_new_log_lines_alone_are_not_news(self) -> None:
        watch = self._watch("j1", {"state": "running", "log_tail": ["it 1 res=0.5"]})
        slept: list[float] = []

        async def _sleep(delay: float) -> None:
            slept.append(delay)
            watch.status = {"state": "running",
                            "log_tail": [f"it {len(slept)} res=0.{len(slept)}"]}
            if len(slept) >= 4:
                self.worker.jobs.watches.clear()

        from unittest import mock
        with mock.patch.object(self.ws_worker.asyncio, "sleep", _sleep):
            await self.worker.jobs._checkin_cycle("s1")
        self.assertEqual(len(self._emitted()), 1)

    async def test_then_it_reports_hourly_for_as_long_as_the_run_lasts(self) -> None:
        """A schedule with a last point goes quiet exactly where the stakes are highest."""
        self._watch("j1")
        slept = await self._run_cycle(ticks=8)
        self.assertEqual(slept[:4], [30.0, 120.0, 600.0, 1800.0])
        self.assertEqual(slept[4:], [3600.0] * 4)

    async def test_nothing_but_the_run_ending_stops_it(self) -> None:
        self._watch("j1")
        slept = await self._run_cycle(ticks=30)
        self.assertEqual(len(slept), 30, "the tail must not run out on its own")

    async def test_one_cycle_covers_every_job_of_the_conversation(self) -> None:
        """Three jobs launched together are one bulletin apiece, not three."""
        self._watch("jA", {"state": "running", "phase": "compile", "percent": 40})
        self._watch("jB", {"state": "running"})
        self._watch("jC", {"state": "running"})
        await self._run_cycle(ticks=4)
        events = self._emitted()
        self.assertEqual(len(events), 1)
        for ev in events:
            self.assertEqual({j["job_key"] for j in ev["jobs"]}, {"jA", "jB", "jC"})

    def _cycle_in_flight(self) -> asyncio.Task:
        task = asyncio.get_event_loop().create_task(asyncio.sleep(60))
        self.addCleanup(task.cancel)
        self.worker.jobs._checkin_task = task
        return task

    async def test_a_job_joining_a_live_wave_inherits_its_schedule(self) -> None:
        """Three launched together are one bulletin apiece, not three a minute apart."""
        self._watch("jA")                      # already running
        running = self._cycle_in_flight()
        self._watch("jB")                      # joins it
        self.worker.jobs._start_checkins("s1")
        self.assertIs(self.worker.jobs._checkin_task, running, "the clock was restarted")

    async def test_a_new_wave_replaces_a_cycle_left_over_from_the_last_one(self) -> None:
        """The tail is hourly, so a spent cycle can be asleep for an hour after its
        last job ended. A job launched into that gap must not wait out the remainder."""
        stale = self._cycle_in_flight()        # no live job: the wave is over
        self._watch("jNew")
        self.worker.jobs._start_checkins("s1")
        self.assertIsNot(self.worker.jobs._checkin_task, stale)
        self.addCleanup(self.worker.jobs._checkin_task.cancel)
        await asyncio.sleep(0)                 # let the cancellation be delivered
        self.assertTrue(stale.cancelled(), "the spent cycle was left running")

    async def test_a_replaced_cycle_does_not_clear_the_live_one_on_its_way_out(self) -> None:
        """Cancellation lands after the new task is in the slot."""
        self._cycle_in_flight()
        self._watch("jNew")
        self.worker.jobs._start_checkins("s1")
        live = self.worker.jobs._checkin_task
        self.addCleanup(live.cancel)
        await asyncio.sleep(0)                 # let the cancellation be delivered
        await asyncio.sleep(0)
        self.assertIs(self.worker.jobs._checkin_task, live,
                      "the slot was emptied, so the next launch starts a second cycle")

    async def test_it_ends_early_once_nothing_is_running(self) -> None:
        """A wave that finished has said everything a bulletin could."""
        self._watch("j1", done=True)
        slept = await self._run_cycle()
        self.assertEqual(slept, [30.0], "it stops at the first point that finds nothing")
        self.assertEqual(self._emitted(), [])

    async def test_the_cycle_clears_its_slot_when_it_ends(self) -> None:
        """So the next wave of jobs starts a fresh schedule rather than none."""
        self._watch("j1")
        await self._run_cycle()
        self.assertIsNone(self.worker.jobs._checkin_task)

    async def test_it_reports_what_the_watcher_already_saw(self) -> None:
        """No second poll: the watcher is asking once a tick as it is."""
        self._watch("j1", {"state": "running", "phase": "linking", "percent": 90})
        await self._run_cycle()
        job = self._emitted()[0]["jobs"][0]
        self.assertEqual(job["phase"], "linking")
        self.assertEqual(job["percent"], 90)
        self.assertEqual(job["state"], "running")

    async def test_a_non_finite_value_in_the_log_is_an_alert_reported_at_once(self) -> None:
        """A run that blew up and keeps running must not wait for the next point."""
        from unittest import mock
        from mimir.client.query_engine.jobs import poll as job_poll
        self._watch("j1")
        self.worker.jobs._checkin_last = None
        ticks = [["it 10 residual = 1.2e-3"], ["it 11 residual = inf"],
                 ["it 12 residual = inf"], ["it 13 residual = nan"]]

        async def _status(tool, args, record_observations=False):
            if not ticks:
                return {"state": "done"}
            return {"state": "running", "log_tail": ticks.pop(0)}

        async def _nosleep(_delay: float) -> None:
            return None

        self.worker._agent = type("A", (), {"run_tool": staticmethod(_status)})()
        with mock.patch.object(job_poll.asyncio, "sleep", _nosleep), \
             mock.patch.object(job_poll, "read_summary", mock.AsyncMock(return_value={})):
            await self.worker.jobs._poll_to_completion("j1", {"status_op": {"tool": "x"}}, "s1")
        checkins = [e for e in self._emitted() if e["type"] == "job_checkin"]
        self.assertEqual(len(checkins), 1, "one alert, reported once")
        alerts = checkins[0]["jobs"][0]["alerts"]
        self.assertEqual(list(alerts), ["non-finite value"])
        self.assertIn("inf", alerts["non-finite value"])

    def test_alert_detection_ignores_ordinary_words(self) -> None:
        from mimir.client.query_engine.jobs.poll import log_alerts
        self.assertEqual(log_alerts(["INFO: step 3", "information", "infer x"]), {})
        self.assertEqual(set(log_alerts(["loss=-inf", "x = NaN"])), {"non-finite value"})
        self.assertIn("traceback", log_alerts(["Traceback (most recent call last):"]))


class CheckinDeliveryTests(unittest.TestCase):
    """A bulletin never interrupts the work the user is waiting on.

    A completion wake carries a result the running turn needs. A check-in carries
    "nothing to report", and steering that into a turn makes the agent answer about
    the job instead of the question it was asked.
    """

    def setUp(self) -> None:
        import shutil
        import tempfile
        from mimir.client.ui.ws.connection.connection import Connection

        self._tmp = tempfile.mkdtemp(prefix="mimir-checkin-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        pin_state_dir(self, self._tmp)

        self.ws, self.worker = _FakeWS(), _FakeWorker(watching=["j1"])
        self.session = Connection(self.ws, FakePool(self.worker))
        self.here = self.session.store.new_session()
        self.here.llm_history = [{"role": "user", "content": "build it"}]
        self.here.llm_history_full = list(self.here.llm_history)
        self.session.store.save_session(self.here)
        self.session.view.active_session_id = self.here.id
        self.session.view.conv = self.session.pool.conversations.get(self.here.id)

    def _event(self, *keys: str) -> dict:
        return {"type": "job_checkin", "session_id": self.here.id,
                "jobs": [{"job_key": k, "kind": "shell-command", "state": "running",
                          "phase": "compile", "percent": 40} for k in (keys or ("j1",))]}

    def _busy(self, on: str | None) -> None:
        self.worker.query_session_id = on

    def _landed(self) -> None:
        """A turn of this conversation has just answered."""
        self.session.pool.wakes.after_turn(self.session.view.conv, {})

    def test_an_idle_conversation_gets_its_short_turn(self) -> None:
        started = self.session.pool.wakes.consume(self._event())
        self.assertTrue(started)
        self.assertEqual(len(self.worker.submitted), 1)
        text = self.worker.submitted[0][0]
        self.assertIn("j1", text)
        self.assertIn("ONE short line", text)
        self.assertEqual(self.worker.steered, [])

    def test_runs_still_in_their_queue_are_not_worth_a_turn(self) -> None:
        # Pangea3: six turns, each "the job is healthily pending". Its start, an alert or
        # a line of output makes the next bulletin one worth a turn; its end wakes anyway.
        queued = {"type": "job_checkin", "session_id": self.here.id,
                  "jobs": [{"job_key": "56450", "kind": "batch-job", "state": "pending"}]}
        self.assertFalse(self.session.pool.wakes.consume(queued))
        self.assertEqual(self.worker.submitted, [])
        self.assertIsNone(self.session.view.conv.held_checkin)
        alerted = {**queued, "jobs": [{**queued["jobs"][0], "alerts": {"out of memory": "oom-kill"}}]}
        self.assertTrue(self.session.pool.wakes.consume(alerted))

    def test_a_run_the_agent_stopped_takes_no_turn_and_no_steer(self) -> None:
        for busy, key in ((None, "59114"), (self.here.id, "59115")):
            self._busy(busy)
            ev = {"type": "job_complete", "session_id": self.here.id, "job_key": key, "server": "hpc",
                  "kind": "batch-job", "state": "crashed", "summary": {}, "stopped": True}
            self.assertFalse(self.session.pool.wakes.consume(ev))
        self.assertEqual((self.worker.submitted, self.worker.steered), ([], []))
        self.assertEqual(self.session.view.conv.pending_wakes, [])

    def test_a_busy_conversation_is_never_steered(self) -> None:
        self._busy(self.here.id)
        started = self.session.pool.wakes.consume(self._event())
        self.assertFalse(started)
        self.assertEqual(self.worker.steered, [], "a bulletin is not worth a derail")
        self.assertEqual(self.worker.submitted, [])
        self.assertIsNotNone(self.session.view.conv.held_checkin)

    def test_a_parked_conversation_is_never_steered(self) -> None:
        """The card is waiting on a person, not on a status line."""
        self.worker.human._pending_prompt = {"type": "approval"}
        started = self.session.pool.wakes.consume(self._event())
        self.assertFalse(started)
        self.assertEqual(self.worker.submitted, [])
        self.assertIsNotNone(self.session.view.conv.held_checkin)

    def test_the_held_bulletin_lands_after_the_answer(self) -> None:
        self._busy(self.here.id)
        self.session.pool.wakes.consume(self._event())
        self._busy(None)
        self._landed()
        self.assertEqual(len(self.worker.submitted), 1)
        self.assertIn("j1", self.worker.submitted[0][0])

    def test_only_the_freshest_held_bulletin_survives(self) -> None:
        """A long turn ends with one current status line, not a backlog of stale ones."""
        self._busy(self.here.id)
        self.session.pool.wakes.consume(self._event("jOld"))
        self.session.pool.wakes.consume(self._event("jNew"))
        self._busy(None)
        self.worker.watching = ["jNew"]
        self._landed()
        self.assertEqual(len(self.worker.submitted), 1)
        self.assertIn("jNew", self.worker.submitted[0][0])
        self.assertNotIn("jOld", self.worker.submitted[0][0])

    def test_a_held_bulletin_says_the_runs_as_they_stand_when_it_lands(self) -> None:
        # Held while the turn launched another run: delivered as it was, it named only
        # the first and left out the run the model had just started.
        self._busy(self.here.id)
        self.session.pool.wakes.consume(self._event("j1"))
        self.worker.watching = ["j1", "4102"]
        self._busy(None)
        self._landed()
        self.assertEqual(len(self.worker.submitted), 1)
        self.assertIn("4102", self.worker.submitted[0][0])

    def test_a_held_bulletin_is_dropped_once_the_job_has_finished(self) -> None:
        """Its completion wake says everything this would have, and more."""
        self._busy(self.here.id)
        self.session.pool.wakes.consume(self._event())
        self._busy(None)
        self.worker.watching = []           # the watcher let it go: the run is over
        self._landed()
        self.assertEqual(self.worker.submitted, [])

    def test_a_pending_wake_supersedes_a_held_bulletin(self) -> None:
        self._busy(self.here.id)
        self.session.pool.wakes.consume(self._event())
        self._busy(None)
        self.session.view.conv.pending_wakes = [{"ev": {
            "type": "job_complete", "job_key": "j1", "session_id": self.here.id,
            "state": "done", "summary": {}}, "told": False}]
        self._landed()
        # The run's turn goes out; the bulletin about it does not.
        self.assertEqual(len(self.worker.submitted), 1)
        self.assertNotIn("ONE short line", self.worker.submitted[0][0])

    def test_a_bulletin_leaves_no_bubble_to_come_back_on_every_reload(self) -> None:
        """The stored chat is the conversation, not the plumbing that kept it awake.

        The client is sent the ``job_checkin`` event and renders the news itself; the
        instruction asking the model for its one line is addressed to the model. Stored
        as a bubble it was replayed on every reload, once per wake the session ever had.
        """
        self.session.pool.wakes.consume(self._event())
        self.assertEqual(self.session.view.conv.display, [])
        stored = self.session.store.load_session(self.here.id)
        self.assertEqual(
            [m for m in stored.display_messages if "🔔" in str(m.get("text", ""))], [],
            "a bulletin was persisted and will come back on the next reload",
        )
        # ...and the model was still told, which is the whole point of the wake.
        self.assertIn("j1", self.worker.submitted[0][0])

    def test_a_bulletin_in_another_conversation_leaves_no_bubble_either(self) -> None:
        other = self.session.store.new_session()
        self.session.store.save_session(other)
        ev = {**self._event(), "session_id": other.id}
        self.session.pool.wakes.consume(ev)
        stored = self.session.store.load_session(other.id)
        self.assertEqual(
            [m for m in stored.display_messages if "🔔" in str(m.get("text", ""))], [])

    def test_the_transcript_tells_a_bulletin_from_a_wake(self) -> None:
        """``job_wake`` is counted against the jobs that recorded an exit code."""
        from mimir.client.session import journal
        self.session.pool.wakes.consume(self._event())
        lines, _truncated = journal.read_since(self.session.view.active_session_id, 0)
        kinds = [e["type"] for e in lines if "type" in e]
        self.assertIn("job_checkin", kinds)
        self.assertNotIn("job_wake", kinds)


# ── 11. The ways a finished run can reach nobody ───────────────────────────────

class WakeDeliveryLossTests(unittest.TestCase):
    """Each test here is a finished run that must not go unreported.

    All three are inside the window where the *agent* is alive and well — only the
    socket, the store or the pool moved under the wake. Losing one is a build that
    ran for two hours into silence, with nothing on screen to say why.
    """

    def setUp(self) -> None:
        import shutil
        import tempfile
        from mimir.client.ui.ws.connection.connection import Connection

        self._tmp = tempfile.mkdtemp(prefix="mimir-wakeloss-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        pin_state_dir(self, self._tmp)

        self.ws = _FakeWS()
        # Two conversations, two agents — the shape production has, and the one a
        # single shared worker cannot tell apart.
        self.launcher, self.onscreen = _FakeWorker(), _FakeWorker()
        self.pool = FakePool(self.onscreen)
        self.session = Connection(self.ws, self.pool)

        self.a = self.session.store.new_session()       # launched the job
        self.a.title = "Build the toolchain"
        self.a.llm_history = [{"role": "user", "content": "build it"}]
        self.a.llm_history_full = list(self.a.llm_history)
        self.session.store.save_session(self.a)
        self.b = self.session.store.new_session()       # the one being read
        self.session.store.save_session(self.b)

        self.pool.workers = {self.a.id: self.launcher, self.b.id: self.onscreen}
        self.pool.active_session_id = self.b.id
        self.session.view.active_session_id = self.b.id
        self.session.view.conv = self.session.pool.conversations.get(self.b.id)
        self.session.view.conv.history = [{"role": "user", "content": "something else"}]

    def _event(self, key: str = "j1") -> dict:
        return {"type": "job_complete", "job_key": key, "kind": "shell-command",
                "state": "done", "session_id": self.a.id,
                "status_op": {"tool": "bash_job", "args": {}},
                "summary": {"state": "done", "exit_code": 0, "log_tail": "Built target"}}

    def test_the_wake_goes_to_the_agent_of_the_conversation_that_launched_it(self) -> None:
        """Not the agent of whatever is on screen, which may not even have one."""
        self.session.pool.wakes.consume(self._event())
        self.assertEqual(len(self.launcher.submitted), 1)
        self.assertEqual(self.launcher.submitted[0][2], self.a.id)
        self.assertEqual(self.onscreen.submitted, [],
                         "a job's result landed in a conversation that never asked")

    def test_a_conversation_whose_agent_is_gone_keeps_its_wake(self) -> None:
        """Held, not dropped: a released agent is rebuilt, a lost run is not."""
        self.pool.workers = {self.b.id: self.onscreen}
        self.session.pool.wakes.consume(self._event())
        self.assertEqual(self.onscreen.submitted, [])
        self.assertEqual(len(self.pool.conversations.get(self.a.id).pending_wakes), 1)

    def test_a_store_that_will_not_write_keeps_the_wake(self) -> None:
        from unittest import mock
        with mock.patch.object(self.session.store, "save_session",
                               side_effect=OSError("disk full")):
            self.session.pool.wakes.consume(self._event())
        self.assertEqual(self.launcher.submitted, [])
        self.assertEqual(len(self.pool.conversations.get(self.a.id).pending_wakes), 1)

    def test_a_kept_wake_is_delivered_by_the_next_flush(self) -> None:
        from unittest import mock
        with mock.patch.object(self.session.store, "save_session",
                               side_effect=OSError("disk full")):
            self.session.pool.wakes.consume(self._event())
        self.pool.wakes.flush(self.pool.conversations.get(self.a.id), self.launcher)
        self.assertEqual(len(self.launcher.submitted), 1)
        self.assertIn("Built target", self.launcher.submitted[0][0])

    def test_a_socket_that_dies_on_the_send_does_not_take_the_wake_with_it(self) -> None:
        """The event has already left out_q; nothing re-emits it. The pump hands it
        to the router before any socket is sent anything."""
        class _DeadWS:
            async def send(self, raw: str) -> None:
                raise ConnectionResetError("client went away")

        self.session.out.ws = _DeadWS()
        self.launcher.out_q = queue.Queue()
        self.launcher.out_q.put(self._event())
        self.session.view.sub = self.pool.bus.subscribe()
        self.pool.bus.pump_once()
        started = self.session.view.sub.queue.get_nowait()[1]["_started"]
        self.assertTrue(started)
        self.assertEqual(len(self.launcher.submitted), 1)


    def test_a_wake_that_started_no_turn_does_not_mark_the_chat_busy(self) -> None:
        """``resumes_active_session`` is a claim the client acts on with a stop button."""
        self.pool.workers = {self.b.id: self.onscreen}      # A's agent is gone
        started = self.pool.wakes.consume(self._event())
        self.assertFalse(started)

    def test_a_steered_wake_starts_no_turn_either(self) -> None:
        self.launcher.query_session_id = self.a.id         # A is mid-turn
        started = self.pool.wakes.consume(self._event())
        self.assertFalse(started)
        self.assertEqual(len(self.launcher.steered), 1)


class ReconnectLosesNothingTests(unittest.TestCase):
    """What a reconnect may throw away: nothing. The journal holds every event and a
    reconnect replays from its watermark.
    """

    def setUp(self) -> None:
        import queue as _q
        import tempfile
        from mimir.client.session import journal

        self._tmp = tempfile.TemporaryDirectory()
        pin_state_dir(self, self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.journal = journal

        self.worker = _FakeWorker()
        self.worker.out_q = _q.Queue()
        self.worker.session_id = "s1"
        self.worker.query_session_id = None
        self.pool = FakePool(self.worker, active="s1")

    def _recorded(self, *events: dict) -> list[dict]:
        """What the journal holds after the pump sees *events*, with nobody attached."""
        for ev in events:
            self.worker.out_q.put(ev)
        self.assertEqual(self.pool.bus.attached(), 0)
        self.pool.bus.pump_once()
        self.assertTrue(self.worker.out_q.empty())
        lines, _truncated = self.journal.read_since("s1", 0)
        return lines

    def test_a_finished_job_survives_the_reconnect(self) -> None:
        kept = self._recorded({"type": "job_complete", "job_key": "j1"})
        self.assertEqual([e["job_key"] for e in kept], ["j1"])

    def test_a_held_bulletin_survives_the_reconnect(self) -> None:
        kept = self._recorded({"type": "job_checkin", "jobs": []})
        self.assertEqual([e["type"] for e in kept], ["job_checkin"])

    def test_a_dead_turns_output_survives_too(self) -> None:
        # What the sweep called debris. The turn happened; switching to it has to show
        # the whole thing and not only the answer that ended it.
        kept = self._recorded({"type": "tool_call", "id": "c1"},
                              {"type": "answer", "text": "what I did"})
        self.assertEqual([e["type"] for e in kept], ["tool_call", "answer"])

    def test_a_streamed_delta_is_the_one_thing_not_recorded(self) -> None:
        # Live-only by design: hundreds per turn, and the aggregate that closes the
        # block covers their content. A reconnect sees that aggregate instead.
        kept = self._recorded({"type": "token", "text": "hi"},
                              {"type": "tool_call", "id": "c1"})
        self.assertEqual([e["type"] for e in kept], ["tool_call"])

    def test_order_is_kept_and_numbered_without_gaps(self) -> None:
        kept = self._recorded({"type": "job_complete", "job_key": "jA"},
                              {"type": "tool_call", "id": "c1"},
                              {"type": "job_complete", "job_key": "jB"})
        self.assertEqual([e["type"] for e in kept],
                         ["job_complete", "tool_call", "job_complete"])
        self.assertEqual([e["seq"] for e in kept], [1, 2, 3])

    def test_a_busy_conversations_output_is_recorded_like_any_other(self) -> None:
        """Its turn is still running; what it emits is that turn's own output."""
        self.worker.query_session_id = "s1"
        kept = self._recorded({"type": "notice", "notice": "model_retry", "attempt": 1})
        self.assertEqual([e["notice"] for e in kept], ["model_retry"])


# ── 12. Re-arming tracking a restart took away ────────────────────────────────

class RewatchDetectionTests(unittest.TestCase):
    """Asking where a run is at puts a watcher back on it."""

    def setUp(self) -> None:
        from mimir.client.query_engine.jobs import background
        self.background = background
        self.registered: list[dict] = []
        self.agent = fake_agent(
            tool_caps={},
            host=lent(register=lambda d: (self.registered.append(d), True)[1],
                      watched=lambda: []),turn=TurnState())

    def _result(self, *descriptors: dict) -> str:
        return json.dumps({"status": "ok", "state": "running",
                           "background_jobs": list(descriptors)})

    def _descriptor(self, key: str) -> dict:
        return {"server": "bash", "job_key": key, "kind": "shell-command",
                "status_op": {"tool": "bash_job", "args": {"job_key": key}}}

    def test_a_status_result_re_arms_the_run_it_reports(self) -> None:
        out = self.background.maybe_rewatch_background_jobs(
            "bash_job", self._result(self._descriptor("j1")), self.agent)
        self.assertEqual([d["job_key"] for d in self.registered], ["j1"])
        self.assertIn("Now tracking 'j1'", out)
        self.assertIn("do NOT poll", out)

    def test_a_listing_re_arms_every_run_still_going(self) -> None:
        out = self.background.maybe_rewatch_background_jobs(
            "bash_job", self._result(self._descriptor("jA"), self._descriptor("jB")),
            self.agent)
        self.assertEqual([d["job_key"] for d in self.registered], ["jA", "jB"])
        self.assertIn("'jA', 'jB'", out)

    def test_it_needs_no_capability_only_the_shape(self) -> None:
        """A reader is a reader: BACKGROUNDABLE says a tool *launches* a run."""
        from mimir.client.tools.capabilities import has_cap, BACKGROUNDABLE
        self.assertFalse(has_cap("bash_job", BACKGROUNDABLE, self.agent.tool_caps))
        self.background.maybe_rewatch_background_jobs(
            "bash_job", self._result(self._descriptor("j1")), self.agent)
        self.assertEqual(len(self.registered), 1)

    def test_a_descriptor_naming_no_op_to_poll_is_refused(self) -> None:
        """The whole trust boundary: a watcher must have something to ask."""
        for bad in ({"job_key": "j1"},                       # nothing to poll
                    {"status_op": {"tool": "bash_job"}},     # nothing it speaks for
                    {"job_key": "j1", "status_op": {}},
                    {"job_key": "j1", "status_op": "bash_job"},
                    "not a descriptor"):
            with self.subTest(bad=bad):
                self.background.maybe_rewatch_background_jobs(
                    "bash_job", json.dumps({"background_jobs": [bad]}), self.agent)
        self.assertEqual(self.registered, [])

    def test_a_run_already_watched_is_not_announced_again(self) -> None:
        self.agent.host = lent(register=lambda d: (self.registered.append(d), True)[1],
                               watched=lambda: [self._descriptor("j1")])
        out = self.background.maybe_rewatch_background_jobs(
            "bash_job", self._result(self._descriptor("j1")), self.agent)
        self.assertEqual(self.registered, [])
        self.assertNotIn("Now tracking", out)

    def test_the_singular_key_is_not_a_re_arm(self) -> None:
        """``background_job`` means *this call launched it* — a different story."""
        payload = json.dumps({"background_job": self._descriptor("j1")})
        out = self.background.maybe_rewatch_background_jobs("bash_job", payload, self.agent)
        self.assertEqual(self.registered, [])
        self.assertEqual(out, payload)

    def test_a_cli_with_no_watcher_hook_is_left_alone(self) -> None:
        """Nothing was promised, so there is nothing to re-arm or to say."""
        self.agent.host = lent()   # the CLI lends no watcher
        payload = self._result(self._descriptor("j1"))
        self.assertEqual(
            self.background.maybe_rewatch_background_jobs("bash_job", payload, self.agent),
            payload)


if __name__ == "__main__":
    unittest.main()


# ── Stopping a run from the panel ──────────────────────────────────────────────

class CancelOpTests(unittest.TestCase):
    """A run's own server names how to stop it; the panel's Cancel calls that, then has
    the watch read the run again at once, so the ending wakes the conversation now."""

    def test_a_shell_job_is_stopped_where_its_files_are(self) -> None:
        desc = shared_jobs.shell_descriptor("k1", "/state/sessions/s1/jobs/k1")
        self.assertEqual(desc["cancel_op"], {
            "tool": "bash_job_stop",
            "args": {"job_key": "k1", "run_dir": "/state/sessions/s1/jobs/k1"}})

    def test_an_adopted_process_offers_no_stop(self) -> None:
        # Its process group is not one the server made.
        import tempfile
        with tempfile.TemporaryDirectory() as job_dir:
            with open(os.path.join(job_dir, shared_jobs.META), "w") as fh:
                json.dump({"pid": 1, "adopted": True}, fh)
            self.assertNotIn("cancel_op", shared_jobs.shell_descriptor("k1", job_dir))

    def test_a_slurm_job_is_cancelled_confirmed(self) -> None:
        desc = shared_jobs.batch_descriptor("1234")
        self.assertEqual(desc["cancel_op"], {
            "tool": "cluster_cancel", "args": {"job_id": "1234", "confirm": True}})

    def test_a_woken_poll_reads_again_without_waiting_its_interval(self) -> None:
        agent = _ScriptedAgent(states=["running", "done"], summary={})
        wake = asyncio.Event()

        async def _drive():
            # An hour between reads: only the wake can get this done inside the timeout.
            wake.set()
            first = asyncio.get_running_loop().create_task(job_poll.poll_until_terminal(
                agent.run_tool, {"tool": "bash_job", "args": {"job_key": "k"}},
                interval=3600.0, max_interval=3600.0, wake=wake,
                on_tick=lambda _tick: wake.set()))
            return await asyncio.wait_for(first, timeout=5)

        state, _reason = asyncio.run(_drive())
        self.assertEqual(state, "done")
        self.assertEqual(agent.status_calls, 2)

    def _worker(self):
        from mimir.client.ui.ws.worker.worker import AgentWorker
        worker = AgentWorker("test-model", start=False)
        worker._agent = object()
        return worker

    def _with_watch(self, worker, descriptor, body):
        async def _drive():
            held = asyncio.get_running_loop().create_task(asyncio.Event().wait())
            worker.jobs.watches["k1"] = _Watch(held, descriptor)
            try:
                return await body(worker.jobs.watches["k1"])
            finally:
                held.cancel()
        return asyncio.run(_drive())

    def test_cancel_calls_the_op_and_polls_at_once(self) -> None:
        worker = self._worker()
        desc = shared_jobs.shell_descriptor("k1", "/state/sessions/s1/jobs/k1")
        called = mock.AsyncMock(return_value={"status": "ok", "state": "unknown"})

        async def body(watch):
            with mock.patch("mimir.client.ui.ws.worker.jobs.call_tool_directly", called):
                payload = await worker.jobs.cancel("k1")
            return payload, watch.wake.is_set(), worker.jobs.watched_runs()

        payload, woken, runs = self._with_watch(worker, desc, body)
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(woken)
        called.assert_awaited_once()
        self.assertEqual(called.await_args.args[1:], ("bash_job_stop", desc["cancel_op"]["args"]))
        self.assertTrue(runs[0]["cancellable"])

    def test_a_run_naming_no_stop_is_refused_without_a_call(self) -> None:
        worker = self._worker()
        desc = shared_jobs.descriptor(server="agent", kind="sub-agent", job_key="k1",
                                      status_op=shared_jobs.op("subagent_job", job_key="k1"))
        called = mock.AsyncMock()

        async def body(_watch):
            with mock.patch("mimir.client.ui.ws.worker.jobs.call_tool_directly", called):
                return await worker.jobs.cancel("k1"), worker.jobs.watched_runs()

        payload, runs = self._with_watch(worker, desc, body)
        self.assertEqual(payload["status"], "error")
        called.assert_not_awaited()
        self.assertFalse(runs[0]["cancellable"])
