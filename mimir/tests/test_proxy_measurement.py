"""The baseline pins what measures the code (harness, suite, registration, references): a run
measured otherwise is refused before it is spent, until the measurement is put back or the
session rebaselined."""
from __future__ import annotations

import json
import os
import shutil
import unittest

from mimir.servers.proxy import server_proxy
from mimir.servers.proxy._lib import measurement
from mimir.servers.proxy._ops import eval_runs
from mimir.tests.support.proxy import _eval
from mimir.tests.test_proxy_opt_loop import _RatchetFixture


class PinnedMeasurementTests(_RatchetFixture):
    def _baseline_pinned(self) -> None:
        self._init()
        run_dir = self._complete_run("20240101T000000Z", all_passed=True, time_s=9.0)
        with open(os.path.join(run_dir, "config.json"), "w") as fh:
            json.dump({"measurement": measurement.fingerprint(self.st, self.st.load_opt_config("tiny"))}, fh)
        self._results()
        self.assertIn("measurement", self.st.load_opt_config("tiny"))

    def _prepare(self) -> dict | None:
        cfg, error, run_dir = eval_runs.prepare_run(self.st, "tiny")
        if run_dir:
            shutil.rmtree(run_dir)
        return error

    def test_a_changed_harness_is_refused_until_put_back(self) -> None:
        self._baseline_pinned()
        self.assertIsNone(self._prepare())
        with open(self.source) as fh:
            original = fh.read()
        with open(self.source, "w") as fh:
            fh.write(original + "N = 10  # a smaller problem\n")
        refused = self._prepare()
        self.assertIn("the harness changed", refused["error"])
        self.assertIn("rebaseline", refused["hint"])
        with open(self.source, "w") as fh:
            fh.write(original)
        self.assertIsNone(self._prepare())

    def test_a_changed_suite_or_registration_is_refused_and_a_rebaseline_takes_it(self) -> None:
        self._baseline_pinned()
        server_proxy.proxy_manage(op="suite_update", name="bench", confirm=True,
                                  cases=[{"case_id": "a", "proxy_name": "tiny", "param_sweeps": [{"n": 8}]}])
        self.assertIn("the suite's cases", self._prepare()["error"])
        server_proxy.proxy_manage(op="update", name="tiny", confirm=True,
                                  run_cmd_template="python3 -O {executable}")
        self.assertIn("how the proxy is built or run", self._prepare()["error"])
        self.assertEqual(_eval(op="rebaseline", confirm=True)["status"], "ok")
        self.assertIsNone(self._prepare())

    def test_a_session_from_before_the_pin_is_pinned_at_its_next_run(self) -> None:
        self._init()
        self._baseline_run()
        self.assertNotIn("measurement", self.st.load_opt_config("tiny"))
        self.assertIsNone(self._prepare())
        self.assertIn("measurement", self.st.load_opt_config("tiny"))


if __name__ == "__main__":
    unittest.main()
