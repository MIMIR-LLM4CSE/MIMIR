"""The whole suite runs against a state directory of its own.

``config.paths`` resolves ``STATE_DIR`` once, at import, from ``MIMIR_STATE_DIR`` when it
is set — so it is set here, before any test module imports the client. Without it, a
test that forgot to patch one of the modules that write state (the journal, the active
session pointer, the preferences) wrote into the developer's own ``~/.mimir``, inventing
conversations there that no session ever had.
"""
import atexit
import os
import shutil
import tempfile
from unittest import mock

import pytest

# Every temporary file of the suite and of the processes it starts, gone when it ends.
_TMP = tempfile.mkdtemp(prefix="mimir-tests-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
os.environ["TMPDIR"] = tempfile.tempdir = _TMP

_STATE = os.path.join(_TMP, "state")
os.makedirs(_STATE)
os.environ["MIMIR_STATE_DIR"] = _STATE
# The global state (seals, the node profiles) falls under it only without these.
os.environ.pop("MIMIR_STATE_HOME", None)
os.environ.pop("MIMIR_GLOBAL_STATE_DIR", None)
# A call to a test's made-up host would start a real ssh master in the background.
os.environ["MIMIR_SSH_MULTIPLEX"] = "0"
# A trial's draws wait for this machine's measure: the suite's own, never a real session's.
os.environ["MIMIR_MEASURE_LOCK_DIR"] = os.path.join(_STATE, "measure")


@pytest.fixture(autouse=True)
def _not_a_login_node():
    """A bench refuses to time a cluster's login node, and the suite run on one would see
    every trial refused: the bench takes this machine for a workstation, unless a test
    says otherwise."""
    with mock.patch("mimir.shared.bench.campaign.doctor.execution_context",
                    return_value={"context": "none"}):
        yield


@pytest.fixture(autouse=True)
def _own_node_views(tmp_path):
    """What the nodes were seen to reach is filed in one global file, and a job that ended
    without its log files a refusal there: each test has its own, so one test's made-up
    job never refuses another's directory."""
    path = str(tmp_path / "visibility.json")
    with mock.patch("mimir.shared.cluster.shared_roots._visibility_path", return_value=path):
        yield
