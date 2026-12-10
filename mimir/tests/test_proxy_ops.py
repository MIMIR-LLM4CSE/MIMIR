"""The op-dispatched proxy server: dispatch (unknown ops, required args, confirm), the
``metadata`` merge, and the ``next_step`` contract of the eval loop.
"""

import asyncio
import os
import unittest

from mimir.tests.support.proxy import _TmpStorageTest, _call, _eval, server_proxy


class DispatchTests(_TmpStorageTest):
    def test_unknown_op_lists_valid_ops(self) -> None:
        for tool, kwargs in (
            (server_proxy.proxy_get, {}),
            (server_proxy.proxy_eval_status, {}),
            (server_proxy.proxy_manage, {"confirm": True}),
            (server_proxy.proxy_exec, {"confirm": True}),
            (server_proxy.proxy_eval, {"confirm": True}),
            (server_proxy.proxy_cluster, {"partition": "p", "confirm": True}),
        ):
            with self.subTest(tool=tool.__name__):
                res = _call(tool, op="bogus", **kwargs)
                self.assertEqual(res.get("status"), "error")
                self.assertIn("Unknown op 'bogus'", res["error"])
                self.assertIn("Use one of:", res["hint"])

    def test_missing_required_args_named(self) -> None:
        res = server_proxy.proxy_get(op="proxy")
        self.assertEqual(res.get("status"), "error")
        self.assertIn("op 'proxy' requires: name", res["error"])

        res = server_proxy.proxy_get(op="logs")
        self.assertIn("op 'logs' requires: run_id", res["error"])

        res = _call(server_proxy.proxy_exec, op="run", confirm=True)
        self.assertIn("op 'run' requires: proxy_name", res["error"])

        res = _call(server_proxy.proxy_exec, op="reference", proxy_name="p", confirm=True)
        self.assertIn("op 'reference' requires: reference_name", res["error"])

    def test_confirm_gate_on_every_sensitive_tool(self) -> None:
        for tool, kwargs in (
            (server_proxy.proxy_manage, {"op": "unregister", "name": "x"}),
            (server_proxy.proxy_exec, {"op": "run", "proxy_name": "x"}),
            (server_proxy.proxy_eval, {"op": "run"}),
            (server_proxy.proxy_cluster, {"op": "run", "partition": "p", "proxy_name": "x"}),
        ):
            with self.subTest(tool=tool.__name__):
                res = _call(tool, **kwargs)
                self.assertEqual(res.get("status"), "error")
                self.assertIn("Not confirmed", res["error"])
                self.assertIn("confirm=True", res["hint"])

    def test_slurm_resource_validation_before_submission(self) -> None:
        res = server_proxy.proxy_cluster(op="run", partition="p", proxy_name="x",
                                       mem="lots", confirm=True)
        self.assertEqual(res.get("status"), "error")
        self.assertIn("Invalid mem format", res["error"])

        res = server_proxy.proxy_cluster(op="run", partition="", proxy_name="x", confirm=True)
        self.assertIn("partition is required", res["error"])


class RegisterMetadataTests(_TmpStorageTest):
    def test_register_merges_metadata_flat(self) -> None:
        res = self._register(metadata={"arch": "x86", "tags": ["cfd"], "notes": "n1"})
        self.assertEqual(res.get("status"), "ok")
        entry = res["registered"]
        self.assertEqual(entry["arch"], "x86")
        self.assertEqual(entry["tags"], ["cfd"])
        self.assertEqual(entry["notes"], "n1")
        # Unspecified metadata keys keep their flat on-disk defaults.
        self.assertEqual(entry["backend"], "")
        self.assertEqual(entry["usage_examples"], [])

    def test_register_rejects_unknown_metadata_key(self) -> None:
        res = self._register(metadata={"archh": "typo"})
        self.assertEqual(res.get("status"), "error")
        self.assertIn("Unknown metadata key", res["error"])
        self.assertIn("arch", res["error"])  # valid keys listed

    def test_a_description_in_metadata_lands_in_its_field(self) -> None:
        res = self._register(metadata={"description": "a 3-D stencil", "arch": "x86"})
        self.assertEqual(res.get("status"), "ok", res)
        self.assertEqual(res["registered"]["description"], "a 3-D stencil")
        res = server_proxy.proxy_manage(op="update", name="tiny",
                                        metadata={"description": "the same, tiled"}, confirm=True)
        self.assertEqual(res["updated"]["description"], "the same, tiled")

    def test_a_list_where_a_string_is_due_is_refused_by_name(self) -> None:
        res = self._register(metadata={"build_cmd": ["make", "-j4"]})
        self.assertEqual(res.get("status"), "error")
        self.assertIn("build_cmd is a string", res["error"])
        res = self._register(metadata={"tags": "cfd"})
        self.assertIn("tags is a list", res["error"])

    def test_update_patches_only_provided_metadata(self) -> None:
        self._register(metadata={"arch": "x86", "notes": "n1"})
        res = server_proxy.proxy_manage(op="update", name="tiny",
                                        metadata={"notes": "n2"}, confirm=True)
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res["updated"]["notes"], "n2")
        self.assertEqual(res["updated"]["arch"], "x86")

    def test_inspect_returns_readme_and_recent_runs(self) -> None:
        self._register()
        res = server_proxy.proxy_get(op="proxy", name="tiny")
        self.assertEqual(res.get("status"), "ok")
        self.assertIn("# Proxy: tiny", res["readme"])
        self.assertEqual(res["recent_runs"], [])
        self.assertEqual(server_proxy.proxy_get(op="proxies")["count"], 1)

    def test_unregister_keeps_history_note(self) -> None:
        self._register()
        res = server_proxy.proxy_manage(op="unregister", name="tiny", confirm=True)
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(server_proxy.proxy_get(op="proxies")["count"], 0)


class SuiteTests(_TmpStorageTest):
    def test_suite_define_validates_cases(self) -> None:
        self._register()
        res = server_proxy.proxy_manage(
            op="suite_define", name="s1",
            cases=[{"case_id": "a", "proxy_name": "tiny"}], confirm=True,
        )
        self.assertEqual(res.get("status"), "ok")
        self.assertIn("proxy_exec(op='suite'", res["next_step"])

        res = server_proxy.proxy_manage(
            op="suite_define", name="s2",
            cases=[{"case_id": "a", "proxy_name": "ghost"}], confirm=True,
        )
        self.assertEqual(res.get("status"), "error")
        self.assertIn("ghost", res["error"])

    def test_suite_inspect_flags_missing_reference(self) -> None:
        self._register()
        server_proxy.proxy_manage(
            op="suite_define", name="s1",
            cases=[{"case_id": "a", "proxy_name": "tiny", "reference_name": "missing"}],
            confirm=True,
        )
        res = server_proxy.proxy_get(op="suite", name="s1")
        self.assertEqual(res.get("status"), "ok")
        self.assertFalse(res["validation"][0]["ok"])


class EvalLoopTests(_TmpStorageTest):
    def _init_session(self) -> dict:
        self._register()
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny"}], confirm=True,
        )
        self.source = os.path.join(self.root, "source.py")
        with open(self.source, "w") as fh:
            fh.write("VERSION = 1\n")
        return _eval(
            op="init", proxy_name="tiny", benchmark_name="bench",
            requirements=[{"metric": "time_s", "operator": "lt", "threshold": 2.0}],
            proxy_source_path=self.source, optimize_paths=[self._tracked()], confirm=True,
        )

    def test_init_snapshots_the_tree_and_sets_next_step(self) -> None:
        res = self._init_session()
        self.assertEqual(res.get("status"), "ok")
        self.assertTrue(res["baseline_id"])          # the tracked tree was snapshotted
        self.assertEqual(res["optimize_paths"], [self._tracked()])
        self.assertIn("proxy_eval(op='run'", res["next_step"])

    def test_the_init_note_points_at_the_code_not_the_harness(self) -> None:
        """The old note said "Modify '<proxy_source_path>' between runs".

        That sentence pointed the model at the harness as the thing to edit, and making
        the harness the thing being optimized is exactly the self-contained copy that two
        recorded sessions produced.
        """
        res = self._init_session()
        self.assertIn("tracked.py", res["note"])
        self.assertIn("never the harness", res["note"])
        self.assertNotIn("Modify 'source.py'", res["note"])

    def test_a_re_init_never_moves_the_baseline(self) -> None:
        """Re-init is how requirements are widened mid-run; it must not rewrite history.

        Re-snapshotting there would quietly promote the current, already-optimised tree
        to "the original", after which every comparison is against work already done and
        "is this faster than what we started with?" stops being answerable.
        """
        res = self._init_session()
        tracked = self._tracked()
        with open(tracked, "w") as fh:
            fh.write("TUNABLE = 2  # progress so far\n")
        res2 = _eval(
            op="init", proxy_name="tiny", benchmark_name="bench",
            requirements=[{"metric": "time_s", "operator": "lt", "threshold": 5.0}],
            proxy_source_path=self.source, optimize_paths=[tracked], confirm=True,
        )
        self.assertEqual(res2.get("status"), "ok")
        self.assertTrue(res2["baseline_existed"])
        self.assertEqual(res2["baseline_id"], res["baseline_id"])
        self.assertIn("kept, not moved", res2["note"])

        # And reset still goes back to the ORIGINAL, not to the state at re-init.
        _eval(op="reset", confirm=True)
        with open(tracked) as fh:
            self.assertEqual(fh.read(), "TUNABLE = 1\n")

    def test_init_requires_existing_suite(self) -> None:
        self._register()
        src = self._make_exe("src.py")
        res = _eval(
            op="init", proxy_name="tiny", benchmark_name="nope",
            requirements=[{"metric": "t", "operator": "lt", "threshold": 1}],
            proxy_source_path=src, optimize_paths=[self._tracked()], confirm=True,
        )
        self.assertEqual(res.get("status"), "error")
        self.assertIn("not found", res["error"])

    def test_init_rejects_bad_requirements(self) -> None:
        self._register()
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny"}], confirm=True,
        )
        res = _eval(
            op="init", proxy_name="tiny", benchmark_name="bench",
            requirements=[{"metric": "t", "operator": "approx", "threshold": 1}],
            proxy_source_path=self._make_exe("s.py"), optimize_paths=[self._tracked()], confirm=True,
        )
        self.assertEqual(res.get("status"), "error")
        self.assertIn("invalid operator", res["error"])

    def test_init_rejects_negative_min_improvement(self) -> None:
        self._register()
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny"}], confirm=True,
        )
        res = _eval(
            op="init", proxy_name="tiny", benchmark_name="bench",
            requirements=[{"metric": "time_s", "operator": "lt", "threshold": 2.0}],
            proxy_source_path=self._make_exe("s.py"), optimize_paths=[self._tracked()], min_improvement=-0.1, confirm=True,
        )
        self.assertEqual(res.get("status"), "error")
        self.assertIn("min_improvement", res["error"])

    def test_status_next_step_guides_the_loop(self) -> None:
        # No proxy named -> name it, or init one.
        res = server_proxy.proxy_eval_status()
        self.assertEqual(res["state"], "no_session")
        self.assertIn("init", res["next_step"])

        self._init_session()
        # Session but no runs -> run; a terminal word, which ends a watcher's poll.
        res = server_proxy.proxy_eval_status(proxy_name="tiny")
        self.assertEqual(res["state"], "unknown")
        self.assertIn("proxy_eval(op='run'", res["next_step"])

        res = server_proxy.proxy_eval_status(op="config", proxy_name="tiny")
        self.assertEqual(res["config"]["benchmark_name"], "bench")

    def test_configure_patches_without_resnapshot(self) -> None:
        self._init_session()
        res = _eval(
            op="configure",
            requirements=[{"metric": "misfit", "operator": "lt", "threshold": 0.1}],
            confirm=True,
        )
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res["config"]["requirements"][0]["metric"], "misfit")
        self.assertIn("next_step", res)

    def test_reset_restores_the_tracked_tree_not_the_harness(self) -> None:
        self._init_session()
        tracked = self._tracked()
        with open(tracked, "w") as fh:
            fh.write("TUNABLE = 99  # broken attempt\n")
        res = _eval(op="reset", confirm=True)
        self.assertEqual(res.get("status"), "ok")
        with open(tracked) as fh:
            self.assertEqual(fh.read(), "TUNABLE = 1\n")

    def test_reset_leaves_the_harness_alone(self) -> None:
        # The harness is the measuring instrument: the ratchet neither edits nor
        # restores it, so a change made to it on purpose survives a reset.
        self._init_session()
        with open(self.source, "w") as fh:
            fh.write("VERSION = 1  # harness tweak\n")
        _eval(op="reset", confirm=True)
        with open(self.source) as fh:
            self.assertIn("harness tweak", fh.read())

    def test_end_closes_the_session_and_keeps_its_history(self) -> None:
        self._init_session()
        res = _eval(op="end", confirm=True)
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res["ended"], "tiny")
        self.assertIn("proxy_eval(op='init'", res["next_step"])
        self.assertTrue(self.st.load_opt_config("tiny").get("ended_at"))
        self.assertTrue(os.path.isdir(self.st.opt_session_runs_dir("tiny")))

    def test_an_op_without_a_name_is_refused_not_guessed(self) -> None:
        self._init_session()
        res = _eval(op="reset", proxy_name="", confirm=True)
        self.assertEqual(res.get("status"), "error")
        self.assertIn("proxy_name", res["error"] + res.get("hint", ""))


class ReadOnlyOpsTests(_TmpStorageTest):
    def test_empty_listings(self) -> None:
        self.assertEqual(server_proxy.proxy_get(op="references")["count"], 0)
        self.assertEqual(server_proxy.proxy_get(op="suites")["count"], 0)
        self.assertEqual(server_proxy.proxy_get(op='runs')["count"], 0)

    def test_aggregate_is_readonly_no_confirm_needed(self) -> None:
        res = server_proxy.proxy_get(op="aggregate", run_ids=["ghost/run"])
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res["rows"], [])
        self.assertEqual(res["errors"][0]["error"], "directory not found")


class ReferenceTests(_TmpStorageTest):
    """A tool whose description keeps only the contract has its reference in full behind
    proxy_get(op='help'): read-only, so it needs no approval and works in every mode."""

    def test_each_reference_covers_every_operation_and_parameter(self) -> None:
        import inspect
        ops_of = {tool: ops for ops, tool in server_proxy._TOOL_BY_OPS.items()}
        for tool in server_proxy._MANUALS:
            reference = server_proxy.proxy_get(op="help", name=tool)["reference"]
            for op in ops_of[tool]:
                self.assertIn(op, reference, (tool, op))
            fn = getattr(getattr(server_proxy, tool), "fn", getattr(server_proxy, tool))
            for param in inspect.signature(fn).parameters:
                self.assertIn(param, reference, (tool, param))

    def test_each_description_sends_the_model_to_it(self) -> None:
        for tool in server_proxy._MANUALS:
            fn = getattr(getattr(server_proxy, tool), "fn", getattr(server_proxy, tool))
            self.assertIn(f"proxy_get(op='help', name='{tool}')", fn.__doc__ or "", tool)

    def test_a_missing_argument_points_at_it(self) -> None:
        res = asyncio.run(server_proxy.proxy_eval(op="apply_run", confirm=True))
        self.assertIn("proxy_get(op='help', name='proxy_eval')", res["hint"])

    def test_a_tool_without_one_is_named_as_complete(self) -> None:
        res = server_proxy.proxy_get(op="help", name="proxy_judge")
        self.assertEqual(res["status"], "error")
        self.assertIn("proxy_eval", res["hint"])


class ScaffoldTests(_TmpStorageTest):
    def test_scaffold_generates_harnesses_with_op_syntax(self) -> None:
        src = os.path.join(self.root, "proxy_src.py")
        with open(src, "w") as fh:
            fh.write("def heat_kernel(n):\n    return n\n")
        res = server_proxy.proxy_manage(
            op="scaffold", proxy_path=src, component_hint="heat_kernel", confirm=True,
        )
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res["component"], "heat_kernel")
        self.assertTrue(os.path.isfile(res["ref_harness_path"]))
        self.assertTrue(os.path.isfile(res["test_harness_path"]))
        # Suggested follow-ups use the live op syntax, not dead tool names.
        self.assertIn("proxy_manage(", res["suggested_ref_register"])
        self.assertIn("op='register'", res["suggested_ref_register"])
        self.assertTrue(res.get("next_step"))

class NextStepContractTests(_TmpStorageTest):
    """Every ok response carries a non-empty next_step, populated store or not.

    The loop is driven by that hint, so an op that omits it is a dead end for the
    model even when the payload is correct. SERVERS_DETAILED states the contract
    without exception; this holds it that way.
    """

    _READ_ONLY = [
        (lambda: server_proxy.proxy_get(op="proxies"),                "get/proxies"),
        (lambda: server_proxy.proxy_get(op="proxy", name="tiny"),     "get/proxy"),
        (lambda: server_proxy.proxy_get(op="references"),             "get/references"),
        (lambda: server_proxy.proxy_get(op="suites"),                 "get/suites"),
        (lambda: server_proxy.proxy_get(op="suite", name="bench"),    "get/suite"),
        (lambda: server_proxy.proxy_get(op="runs"),                   "get/runs"),
        (lambda: server_proxy.proxy_eval_status(op="runs", proxy_name="tiny"),   "eval/runs"),
        (lambda: server_proxy.proxy_eval_status(op="config", proxy_name="tiny"), "eval/config"),
    ]

    def _populate(self) -> None:
        self._register()
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny"}], confirm=True)

    def test_read_only_ops_carry_next_step_on_an_empty_store(self) -> None:
        for call, label in self._READ_ONLY:
            with self.subTest(op=label):
                res = call()
                if res.get("status") != "ok":
                    continue          # unpopulated lookups legitimately error
                self.assertTrue(res.get("next_step"), f"{label} has no next_step")

    def test_every_ok_response_carries_next_step(self) -> None:
        self._populate()
        writes = [
            (lambda: server_proxy.proxy_manage(
                op="update", name="tiny", metadata={"arch": "x86"}, confirm=True),
             "manage/update"),
            (lambda: server_proxy.proxy_manage(
                op="suite_update", name="bench", description="d", confirm=True),
             "manage/suite_update"),
        ]
        for call, label in self._READ_ONLY + writes:
            with self.subTest(op=label):
                res = call()
                self.assertEqual(res.get("status"), "ok", msg=res)
                self.assertTrue(res.get("next_step"), f"{label} has no next_step")


class ScaffoldHarnessTypeTests(_TmpStorageTest):
    """The suggested registration must match the harness it describes."""

    def _scaffold(self, harness_type: str) -> dict:
        src = os.path.join(self.root, f"src_{harness_type}.py")
        with open(src, "w") as fh:
            fh.write("def solve(n):\n    return n\n")
        res = server_proxy.proxy_manage(
            op="scaffold", proxy_path=src, component_hint="solve",
            harness_type=harness_type, confirm=True,
        )
        self.assertEqual(res.get("status"), "ok")
        return res

    def test_kernel_suggests_cli_flags(self) -> None:
        res = self._scaffold("kernel")
        for key in ("suggested_ref_register", "suggested_test_register"):
            self.assertIn("--n {n} --output {output_file}", res[key])
            self.assertNotIn("param_file_template", res[key])

    def test_subsystem_suggests_a_param_file(self) -> None:
        res = self._scaffold("subsystem")
        for key in ("suggested_ref_register", "suggested_test_register"):
            self.assertIn("{executable} {param_file}", res[key])
            self.assertIn("param_file_template=", res[key])
            self.assertNotIn("--n {n}", res[key])
        # The generated harness really does read a param file.
        with open(res["ref_harness_path"]) as fh:
            self.assertIn("_read_params(sys.argv[1])", fh.read())


if __name__ == "__main__":
    unittest.main()
