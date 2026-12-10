"""Shared fixtures for the proxy tests: redirected storage, a registered proxy, an
initialised session, and a fake ``sbatch``. It holds no tests.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import tempfile
import unittest
from unittest import mock

from mimir.servers.proxy._lib.store import Store
from mimir.servers.proxy import server_proxy
from mimir.shared.cluster import site as cluster_site  # noqa: F401

from mimir.tests.support.scheduler import local_slurm, submit_through_path
from mimir.shared.bench import build, ratchet  # noqa: F401
from mimir.servers.proxy._lib import procs, ratchet_store, store, tree_snapshot  # noqa: F401
from mimir.servers.proxy._ops import _eval_ratchet, _eval_validate, batch, eval_common, eval_observe, eval_profile, eval_runs, eval_session, references, registry, runs, scaffold, suites  # noqa: F401


def pin_local_scheduler(case: unittest.TestCase) -> None:
    """A Slurm of this machine, its ``sbatch`` the one a test put on the PATH."""
    local_slurm(case)
    submit_through_path(case)


def _eval(*args, **kwargs):
    """Call the async ``proxy_eval`` from a synchronous test.

    ``op='run'`` awaits the run it launches, so the tool is a coroutine function. Every op
    names its proxy: the fixture's, "tiny", unless the test names another (or none).
    """
    kwargs.setdefault("proxy_name", "tiny")
    return asyncio.run(server_proxy.proxy_eval(*args, **kwargs))


def _call(tool, **kwargs):
    """Call a proxy tool whether or not it is a coroutine function.

    The dispatch tests sweep every tool with the same arguments; which ones are
    async is not what they are testing.
    """
    res = tool(**kwargs)
    return asyncio.run(res) if inspect.isawaitable(res) else res


def _script(path: str, body: str) -> str:
    """Write an executable ``/bin/sh`` script at *path* and return it."""
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)
    return path


class _TmpStorageTest(unittest.TestCase):
    """Base: the workspace (``MCP_FILES_ROOT``), its proxy store (``MIMIR_PROXY_BENCH_DIR``)
    and ``MIMIR_STATE_DIR`` all point into a per-test temp dir, so no test sees the real
    workspace's state, and the host is a workstation: a cluster's login node, where the
    suite may run, refuses a measured run. ``self.st`` is that workspace's store, as a
    tool without ``root`` takes it.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._saved_ws = os.environ.get("MCP_FILES_ROOT")
        os.environ["MCP_FILES_ROOT"] = self._tmp.name
        self._saved_store = os.environ.get("MIMIR_PROXY_BENCH_DIR")
        os.environ["MIMIR_PROXY_BENCH_DIR"] = self._tmp.name
        self.st = Store.at()
        self._saved_state = os.environ.get("MIMIR_STATE_DIR")
        os.environ["MIMIR_STATE_DIR"] = os.path.join(self._tmp.name, ".mimir")
        workstation = mock.patch.object(eval_runs, "execution_context",
                                        return_value={"context": "none"})
        workstation.start()
        self.addCleanup(workstation.stop)

    def tearDown(self) -> None:
        if self._saved_store is None:
            os.environ.pop("MIMIR_PROXY_BENCH_DIR", None)
        else:
            os.environ["MIMIR_PROXY_BENCH_DIR"] = self._saved_store
        if self._saved_ws is None:
            os.environ.pop("MCP_FILES_ROOT", None)
        else:
            os.environ["MCP_FILES_ROOT"] = self._saved_ws
        if self._saved_state is None:
            os.environ.pop("MIMIR_STATE_DIR", None)
        else:
            os.environ["MIMIR_STATE_DIR"] = self._saved_state
        self._tmp.cleanup()

    # -- fixtures ------------------------------------------------------------

    def _tracked(self) -> str:
        """A file the ratchet may edit, distinct from the harness.

        init refuses proxy_source_path being one of optimize_paths: a harness that
        is its own subject means optimizing a copy, and the accuracy constraints
        then say nothing about the code that ships.
        """
        path = os.path.join(self.root, "tracked.py")
        if not os.path.exists(path):
            with open(path, "w") as fh:
                fh.write("TUNABLE = 1\n")
        return path

    def _make_exe(self, name: str = "tiny.py") -> str:
        path = os.path.join(self.root, name)
        with open(path, "w") as fh:
            fh.write("print('PROXY_METRICS_BEGIN')\n"
                     "print('time_s=0.1')\n"
                     "print('PROXY_METRICS_END')\n")
        return path

    def _register(self, name: str = "tiny", metadata: dict | None = None) -> dict:
        return server_proxy.proxy_manage(
            op="register", name=name, executable_path=self._make_exe(),
            run_cmd_template="python3 {executable}", metadata=metadata, confirm=True,
        )

    def _session(self, metadata: dict | None = None, **init_kwargs) -> dict:
        """A registered proxy, a one-case suite, and an initialised eval session."""
        self._register(metadata=metadata)
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny"}], confirm=True,
        )
        src = self._make_exe("source.py")
        kwargs = {
            "requirements": [{"metric": "time_s", "operator": "lt", "threshold": 2.0}],
            "max_hours": 3.0,
        }
        kwargs.update(init_kwargs)
        return _eval(op="init", proxy_name="tiny", benchmark_name="bench",
                     proxy_source_path=src, optimize_paths=[self._tracked()],
                     confirm=True, **kwargs)


class _FakeSbatchTest(_TmpStorageTest):
    """A ``sbatch`` on PATH that hands out increasing job ids and keeps each script.

    PATH is replaced, not prepended, so no real scheduler is reachable; the fake uses
    shell builtins only.
    """

    def setUp(self) -> None:
        super().setUp()
        self.bin_dir = os.path.join(self.root, "bin")
        os.makedirs(self.bin_dir, exist_ok=True)
        self._saved_path = os.environ["PATH"]
        self.counter = os.path.join(self.root, "sbatch_counter")
        # The script reaches sbatch on **stdin** — it reads it from there when given no
        # file, which is what keeps any path of MIMIR's from having to exist on the host
        # running the scheduler. So the fake keeps what it was *fed*, one file per call,
        # numbered by the job id it answered with.
        self.scripts_dir = os.path.join(self.root, "sbatch_scripts")
        os.makedirs(self.scripts_dir, exist_ok=True)
        _script(os.path.join(self.bin_dir, "sbatch"),
                "n=7000\n"
                f"if [ -f {self.counter} ]; then read n < {self.counter}; fi\n"
                "n=$((n+1))\n"
                f"echo $n > {self.counter}\n"
                # Builtins only: PATH is this bin dir alone, so that no real sbatch
                # is ever found — which means no `cat` either.
                'while IFS= read -r line; do echo "$line"; done '
                f'> {self.scripts_dir}/$n\n'
                'echo "Submitted batch job $n"\n')
        os.environ["PATH"] = self.bin_dir
        # This fixture *is* a local scheduler: an sbatch on PATH is what the probe
        # looks for, and pinning it keeps the answer from depending on whether the
        # probe had already run — it is memoised for the life of the process.
        pin_local_scheduler(self)

    def tearDown(self) -> None:
        os.environ["PATH"] = self._saved_path
        super().tearDown()

    def _submitted_scripts(self) -> list[str]:
        """The contents of every script handed to sbatch, in submission order."""
        try:
            names = sorted(os.listdir(self.scripts_dir), key=int)
        except OSError:
            return []
        return [open(os.path.join(self.scripts_dir, name)).read() for name in names]
