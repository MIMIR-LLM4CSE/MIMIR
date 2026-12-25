"""``$(…)``: what may stand in it, where, and what every reader of a command makes of it.

Also the readings bash and the parser must share for that to mean anything: comments,
continuations, ``$'…'``, a separator glued to a redirection, an assignment before a name.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from mimir.client.guardrails.policy.approval import _scope_command_prefix
from mimir.client.tools.bash_classify import Kind, bash_command_is_readonly, classify_bash_command
from mimir.servers.workspace.bash_validation import WORKSPACE_ROOT, validate_command
from mimir.shared.shell.syntax import ShellParseError, allocates_cluster, parse_segments


def _answer(command: str) -> dict:
    return validate_command(command, WORKSPACE_ROOT)


class WhatMayStandInItTests(unittest.TestCase):

    def test_a_read_runs(self) -> None:
        for command in ("make -j$(nproc)", "n=$(wc -l < README.md)", 'echo "at $(date +%s)"',
                        'echo "$(git rev-parse HEAD)"', "mpirun -n $(nproc) ./a.out",
                        "OMP_NUM_THREADS=$(nproc) ./a.out", 'echo "$(ls | wc -l) \'files\'"',
                        "echo $(echo $(date))", "echo $(grep -c x README.md || true)"):
            self.assertEqual(_answer(command)["status"], "ok", command)

    def test_anything_else_is_refused(self) -> None:
        for command in ("echo $(rm x)", "echo $(python3 x.py)", "echo $(./a.out)", "echo $(sed -i s/a/b/ f)",
                        "echo $(sort -o f g)", "echo $(uniq a b)", "echo $(find . -delete)", "echo $(ls > f)",
                        "echo $(date -s 10:00)", "echo $(hostname other)", "echo $(cd sub && pwd)",
                        "echo $(srun hostname)", "echo $(LD_PRELOAD=./x.so ls)", "echo $(git checkout x)",
                        "echo $(n=4)", "echo $()", "echo $(date; rm x)", "echo $((1+2))", "echo $(<f)",
                        "echo $(echo $(echo $(echo $(echo $(date)))))"):
            self.assertEqual(_answer(command)["status"], "error", command)

    def test_an_expansion_in_it_reaches_only_a_command_that_prints(self) -> None:
        self.assertEqual(_answer("echo $(echo $HOME)")["status"], "ok")
        for command in ("echo $(sort -k$n f)", "echo $(head -n$(echo 1) f)", 'echo $(head "-n$n" f)'):
            self.assertIn("may only be printed", _answer(command)["error"], command)

    def test_what_it_prints_is_no_path_and_no_program(self) -> None:
        for command in ("cat $(which python)", "cd $(pwd)", "ls > $(date +%s).log", "rm -rf $(cat list)",
                        "gcc a.c -o $(echo b)", "$(echo rm) x", "A=1 $(echo rm) x", "timeout 5 $(echo rm) x",
                        "$(echo rm) A=1", "./$(echo run) x", "python3 $(ls | head -1)"):
            self.assertIn("cannot be checked", _answer(command)["error"], command)


class EveryGuardSeesItTests(unittest.TestCase):

    def test_its_paths_are_confined_where_it_runs(self) -> None:
        for command in ("echo $(cat /etc/passwd)", "n=$(wc -l < /etc/passwd)", "echo $(cat ../x)",
                        # The directory is the one the command runs in, not the last one.
                        "echo $(cat ../x); cd mimir", "find . -exec cat ../x {} \\; ; cd mimir"):
            self.assertIn("outside workspace", _answer(command)["error"], command)
        self.assertEqual(_answer("cd mimir && echo $(cat ../README.md)")["status"], "ok")

    def test_its_commands_stand_before_the_one_that_uses_them(self) -> None:
        segments = parse_segments("cd a && make -j$(cat n | wc -l) | tail")
        self.assertEqual([s.argv[0] for s in segments], ["cd", "cat", "wc", "make", "tail"])
        self.assertEqual([s.substituted for s in segments], [False, True, True, False, False])
        self.assertEqual([s.argv[0] for s in segments if s.expands], ["make"])

    def test_an_allocation_in_it_is_one(self) -> None:
        self.assertTrue(allocates_cluster("echo $(srun hostname)", env={}))

    def test_always_covers_that_command_alone(self) -> None:
        for command in ("make -j$(nproc)", "cd sub && make -j$(nproc)"):
            self.assertEqual(_scope_command_prefix({"command": command}, ("command",)), command)

    def test_the_command_using_it_keeps_its_kind(self) -> None:
        kinds = [(s.kind, s.substituted) for s in classify_bash_command("make -j$(nproc)")]
        self.assertEqual(kinds, [(Kind.NEUTRAL, True), (Kind.EXEC, False)])

    def test_only_what_prints_it_stays_a_read(self) -> None:
        self.assertTrue(bash_command_is_readonly('echo "$(date +%s) $(wc -l < README.md)"'))
        # What it prints may be an option: ``-delete``, ``-o f``.
        for command in ("find . -maxdepth$(echo 1)", "sort -k$(cat k) f", "make -j$(nproc)",
                        "n=$(nproc)", "export A=$(date)"):
            self.assertFalse(bash_command_is_readonly(command), command)


class OneReadingWithBashTests(unittest.TestCase):
    """Commands bash would run and the parser would have shown as words, or as a comment."""

    HIDDEN = (
        "echo a #'\ntouch H\n#'",
        "ls # \\\ntouch H",
        "echo $(date #)\ntouch H\n)",
        "echo $'\\'' ; touch H #'",
        "cat f ;> /dev/null touch H",
        "echo a \\\r\ntouch H",
        "$''touch H",
        '$""touch H',
        "A=1 bash -c 'touch H'",
    )

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_no_command_bash_runs_goes_unseen(self) -> None:
        for command in self.HIDDEN:
            with self.subTest(command=command):
                self.assertFalse(bash_command_is_readonly(command))
                self.assertTrue(self._named(command), "bash runs a command the parser does not name")

    def _named(self, command: str) -> bool:
        """Whether the server refuses *command*, or names the program that made its file."""
        if _answer(command)["status"] == "error":
            return True
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run(["bash", "-c", command], cwd=folder, capture_output=True, timeout=10,
                           stdin=subprocess.DEVNULL)
            return not os.listdir(folder) or any(s.argv[0] == "touch" for s in parse_segments(command))

    def test_an_ordinary_comment_or_string_is_left_alone(self) -> None:
        for command in ("make # all of it", "# build\nmake", "sort -t$'\\t' f", "grep '#it' f", "echo a#b"):
            self.assertEqual(_answer(command)["status"], "ok", command)

    def test_an_assignment_hides_no_command(self) -> None:
        self.assertEqual(_answer("A=1 B=2 sbatch job.sh")["denial"], "cluster")
        self.assertFalse(bash_command_is_readonly("LD_PRELOAD=./x.so ls"))
        self.assertFalse(bash_command_is_readonly("export LD_PRELOAD=./x.so; ls"))
        self.assertTrue(bash_command_is_readonly("LC_ALL=C sort f"))

    def test_a_name_made_by_an_expansion_is_refused(self) -> None:
        for command in ("$CMD x", "A=1 $CMD x", "timeout 5 $CMD x"):
            with self.assertRaises(ShellParseError) as caught:
                parse_segments(command)
            self.assertEqual(caught.exception.reason, "name")
