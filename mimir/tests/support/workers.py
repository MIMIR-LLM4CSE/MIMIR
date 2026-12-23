"""Workers for tests: a real ``AgentWorker`` with its fields, its human bridge and its
job watcher, and no thread, servers or agent unless a test gives it one; and a stand-in
for what the wake router asks of one."""
from __future__ import annotations

import queue
from typing import Any

from mimir.client.ui.ws.worker.human import HumanBridge
from mimir.client.ui.ws.worker.jobs import JobWatcher
from mimir.client.ui.ws.worker.worker import AgentWorker


def bare_worker(model: str = "test-model", session_id: str | None = "s1", *,
                agent: Any = None) -> AgentWorker:
    worker = AgentWorker(model, session_id, start=False)
    worker._agent = agent
    return worker


class WakeWorker:
    """Only what the wake router asks of a worker, keeping what it is handed."""

    def __init__(self, session_id: str, *, busy: bool = False, prompt: Any = None) -> None:
        self.human = HumanBridge(self)
        self.human._pending_prompt = prompt
        self.jobs = JobWatcher(self)
        self.jobs.watches = {}
        self.out_q: queue.Queue = queue.Queue()
        self.session_id = session_id
        self.active_session_id = None
        self.query_session_id = None
        self._busy = busy
        self.queries: list[dict] = []
        self.steers: list[str] = []
        self.watched: list[str] = []

    def is_busy(self) -> bool:
        return self._busy

    def has_work_pending(self) -> bool:
        return self._busy

    def submit_query(self, text: str, history: list, session_id: str | None = None) -> None:
        self.queries.append({"text": text, "history": list(history), "session_id": session_id})

    def submit_steer(self, text: str) -> None:
        self.steers.append(text)

    def watched_job_keys(self) -> list[str]:
        return list(self.watched)

    def checkin_jobs(self) -> list[dict]:
        return [{"job_key": k, "state": "running"} for k in self.watched]

    def drain(self) -> list:
        out = []
        while not self.out_q.empty():
            out.append(self.out_q.get_nowait())
        return out
