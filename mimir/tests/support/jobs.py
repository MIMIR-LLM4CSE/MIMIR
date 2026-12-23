"""What a session's run records look like on disk, for tests of who reports them."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

from mimir.servers.workspace import bash_jobs

from .files import write


class JobsCase(unittest.TestCase):
    """A state directory of its own, ``_tmp``, where the bash server's jobs and its run
    channel land; what still runs at the end is stopped."""

    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp(prefix="mimir-bash-state-")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        env = mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": self._tmp})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self._stop_running)

    @staticmethod
    def _stop_running() -> None:
        for payload in bash_jobs.listing():
            if payload["state"] == "running":
                bash_jobs.stop(payload["job_key"])


def already_scanned(state_dir: str, session_id: str) -> None:
    """Say *session_id* has been scanned before: a session's first scan reports nothing.

    Beside its other sidecars, since every entry of ``jobs/`` reads as a run.
    """
    write(os.path.join(state_dir, "sessions", session_id, ".wake_baseline"), "0")


def dead_pid() -> int:
    """A pid no process has. Not 0 or a negative one, which the liveness check rejects itself."""
    for pid in range(4194300, 4194200, -1):
        try:
            os.kill(pid, 0)
        except OSError:
            return pid
    raise unittest.SkipTest("no free pid to use as a dead one")
