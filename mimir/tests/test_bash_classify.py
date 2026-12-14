"""Unit tests for the bash command → capability classifier.

``classify_bash_command`` maps each ``; && || |`` segment of a shell command to a
kind (read/search/inspect/write/exec/env) and the operands it acts on. Conservative:
opaque commands (substitution, unknown leading command) return None, and ambiguous
operands are dropped rather than guessed.
"""
import unittest

from mimir.client.guardrails.observations.shell import PROJECT_VALIDATORS, VALIDATOR_TIER
from mimir.client.tools.bash_classify import (
    Kind,
    bash_command_is_readonly,
    classify_bash_command,
)
from mimir.shared.shell.vocabulary import (
    BUILD_COMMANDS,
    EFFECT_BUILD,
    EFFECT_ENV_SETUP,
    EFFECT_RUN,
    EFFECT_VALIDATE,
    ENV_SETUP_COMMANDS,
    EXEC_COMMANDS,
    EXEC_EFFECTS,
    RUN_COMMANDS,
    VALIDATOR_COMMANDS,
)


def _kinds(command):
    segs = classify_bash_command(command)
    return None if segs is None else [s.kind for s in segs]


class ClassifyKindTests(unittest.TestCase):
    def test_read_commands(self):
        for cmd in ["cat a.py", "head -20 f.txt", "tail -n 5 f.txt", "nl f.py",
                    "sed -n '1,20p' f.py", "wc -l f.py"]:
            self.assertEqual(_kinds(cmd), [Kind.READ], cmd)

    def test_search_commands(self):
        for cmd in ["grep foo bar.py", "rg pattern", "grep -rn foo src"]:
            self.assertEqual(_kinds(cmd), [Kind.SEARCH], cmd)

    def test_inspect_commands(self):
        for cmd in ["ls", "ls src", "find src -name '*.py'", "du -sh ."]:
            self.assertEqual(_kinds(cmd), [Kind.INSPECT], cmd)

    def test_write_commands(self):
        for cmd in ["sed -i 's/a/b/' f.py", "sed --in-place 's/a/b/' f.py",
                    "sort -o out.txt in.txt"]:
            self.assertEqual(_kinds(cmd), [Kind.WRITE], cmd)

    def test_exec_commands(self):
        for cmd in ["python x.py", "python3 -m pytest", "gcc a.c -o a.out",
                    "make", "nvcc k.cu -o k", "./a.out", "node app.js"]:
            self.assertEqual(_kinds(cmd), [Kind.EXEC], cmd)

    def test_env_commands(self):
        self.assertEqual(_kinds("module avail"), [Kind.ENV_DISCOVERY])
        self.assertEqual(_kinds("module list"), [Kind.ENV_DISCOVERY])
        self.assertEqual(_kinds("module load cuda"), [Kind.ENV_MUTATE])

    def test_env_manager_commands(self):
        # pip/conda provision the interpreter, so they carry the ENV_* kinds rather
        # than EXEC: a local query is discovery (plan-safe), anything else mutates.
        for cmd in ("pip list", "pip show numpy", "pip freeze", "conda info",
                    "conda list"):
            self.assertEqual(_kinds(cmd), [Kind.ENV_DISCOVERY], cmd)
        for cmd in ("pip install requests", "pip3 install -r requirements.txt",
                    "conda create -n e python=3.11", "mamba install -y numpy",
                    "conda search numpy"):
            self.assertEqual(_kinds(cmd), [Kind.ENV_MUTATE], cmd)
        # A mutation carries the names it brings in, as `module load` does.
        self.assertEqual(classify_bash_command("pip install requests flask")[0].operands,
                         ["requests", "flask"])
        self.assertEqual(classify_bash_command("conda env create -f env.yml")[0].operands,
                         ["env.yml"])

    def test_neutral_commands(self):
        for cmd in ["pwd", "echo hi", "which python", "realpath ."]:
            self.assertEqual(_kinds(cmd), [Kind.NEUTRAL], cmd)

    def test_metadata_readers_are_reads_not_no_ops(self):
        # `stat`/`file` open the file they are given (and are path-confined for it), so
        # they credit a read — unlike `pwd`/`which`, whose arguments are words.
        self.assertEqual(_kinds("stat f.py"), [Kind.READ])
        self.assertEqual(classify_bash_command("file f.py")[0].operands, ["f.py"])

    def test_unknown_env_subcommand_is_assumed_to_mutate(self):
        # A sub-command nobody has reasoned about must not come out plan-safe.
        for cmd in ("module purge", "module swap a b", "pip wheel .", "conda clean"):
            self.assertEqual(_kinds(cmd), [Kind.ENV_MUTATE], cmd)
            self.assertFalse(bash_command_is_readonly(cmd), cmd)


class QuotedOperatorTests(unittest.TestCase):
    """An operator the shell reads as text (quoted, or escaped) is a word of the command,
    neither a separator nor a redirection; an unquoted one keeps its meaning."""

    def test_a_quoted_or_escaped_separator_is_a_word(self):
        from mimir.shared.shell.syntax import parse_segments
        for cmd in ("grep ';' f", 'grep ";" f', "grep \\; f"):
            self.assertEqual([s.argv for s in parse_segments(cmd)], [["grep", ";", "f"]], cmd)
        self.assertEqual(_kinds("grep '&&' f.py"), [Kind.SEARCH])
        self.assertTrue(bash_command_is_readonly("grep -n 'a|b' f.py"))

    def test_a_quoted_arrow_writes_nothing(self):
        from mimir.shared.shell.syntax import parse_segments
        for cmd in ("echo '>' out", "echo \\> out"):
            self.assertEqual(parse_segments(cmd)[0].write_targets, [], cmd)
        self.assertEqual(parse_segments("echo a > out")[0].write_targets, ["out"])
        self.assertEqual(parse_segments('grep "a\\;b" f')[0].argv, ["grep", "a\\;b", "f"])

    def test_find_s_terminator_is_the_quoted_one(self):
        from mimir.shared.shell.syntax import ShellParseError, parse_segments
        for cmd in ("find . -exec rm {} \\;", "find . -exec rm {} ';'"):
            self.assertEqual([s.argv for s in parse_segments(cmd)], [["find", "."], ["rm", "{}"]], cmd)
        # Unquoted, bash ends find's command there, and what follows runs on its own.
        with self.assertRaises(ShellParseError):
            parse_segments("find . -exec echo {} ; rm -rf x")


class OperandExtractionTests(unittest.TestCase):
    def test_read_file_operands(self):
        segs = classify_bash_command("cat a.py b.py")
        self.assertEqual(segs[0].operands, ["a.py", "b.py"])

    def test_sed_skips_inline_script(self):
        # Without -e/-f the first positional is the script, not a file.
        self.assertEqual(classify_bash_command("sed -n '1,20p' f.py")[0].operands, ["f.py"])
        self.assertEqual(classify_bash_command("sed 's/a/b/' f.py")[0].operands, ["f.py"])

    def test_sed_explicit_script_all_positionals_are_files(self):
        self.assertEqual(classify_bash_command("sed -e 's/x/y/' f.py")[0].operands, ["f.py"])

    def test_search_pattern_operand(self):
        self.assertEqual(classify_bash_command("grep foo bar.py")[0].operands, ["foo"])

    def test_inspect_dir_operand_defaults_to_cwd(self):
        self.assertEqual(classify_bash_command("ls")[0].operands, ["."])
        self.assertEqual(classify_bash_command("ls src")[0].operands, ["src"])

    def test_write_operand(self):
        self.assertEqual(classify_bash_command("sed -i s/a/b/ mod.py")[0].operands, ["mod.py"])
        self.assertEqual(classify_bash_command("sort -o out.txt in.txt")[0].operands, ["out.txt"])

    def test_module_mutate_carries_names(self):
        self.assertEqual(classify_bash_command("module load cuda")[0].operands, ["cuda"])

    def test_tr_reads_stdin_and_credits_no_operand(self):
        # `tr`'s args are character sets, not file paths — no operand is credited.
        seg = classify_bash_command("tr 'a-z' 'A-Z'")[0]
        self.assertEqual(seg.kind, Kind.READ)
        self.assertEqual(seg.operands, [])


class PipelineAndOpaqueTests(unittest.TestCase):
    def test_pipeline_classified_per_segment(self):
        segs = classify_bash_command("cat a.py | grep foo")
        self.assertEqual([s.kind for s in segs], [Kind.READ, Kind.SEARCH])
        self.assertEqual(segs[0].operands, ["a.py"])
        self.assertEqual(segs[1].operands, ["foo"])

    def test_chain_mixes_kinds(self):
        segs = classify_bash_command("gcc a.c -o a.out && ./a.out")
        self.assertEqual([s.kind for s in segs], [Kind.EXEC, Kind.EXEC])


class ValidationCommandTests(unittest.TestCase):
    """Exec/validation commands classify EXEC and credit only their file operand.

    Feeds observations.shell.command, which marks a written file 'validated' when
    the model runs py_compile / pytest / ruff / mypy on it via bash.
    """

    def test_linters_classify_exec(self):
        for cmd in ["ruff check f.py", "pyflakes f.py", "mypy f.py", "black f.py"]:
            self.assertEqual(_kinds(cmd), [Kind.EXEC], cmd)

    def test_exec_credits_file_operand_only(self):
        # Module name / sub-command are not files and must not be credited.
        self.assertEqual(classify_bash_command("python -m py_compile foo.py")[0].operands, ["foo.py"])
        self.assertEqual(classify_bash_command("ruff check foo.py")[0].operands, ["foo.py"])
        self.assertEqual(classify_bash_command("pytest -q test_foo.py")[0].operands, ["test_foo.py"])
        self.assertEqual(classify_bash_command("mypy pkg/mod.py")[0].operands, ["pkg/mod.py"])

    def test_bare_pytest_has_no_file_operand(self):
        self.assertEqual(classify_bash_command("pytest -q")[0].operands, [])

    def test_exec_head_is_exposed(self):
        self.assertEqual(classify_bash_command("pytest -q")[0].head, "pytest")
        self.assertEqual(classify_bash_command("ruff check .")[0].head, "ruff")
        # `python -m X` reports the module, so a py-launched validator is recognised.
        self.assertEqual(classify_bash_command("python -m pytest")[0].head, "pytest")
        # A plain script run reports `python`, not the script.
        self.assertEqual(classify_bash_command("python foo.py")[0].head, "python")
        self.assertEqual(classify_bash_command("gcc a.c -o a.out")[0].head, "gcc")


class ExecEffectTests(unittest.TestCase):
    """What a successful EXEC segment proves, declared per group; the invariants keep the
    declarations in step with the tables that read them.
    """

    def _effect(self, command, index=0):
        return classify_bash_command(command)[index].effect

    def test_each_group_reports_its_own_effect(self):
        self.assertEqual(self._effect("gcc -fsyntax-only a.c"), EFFECT_VALIDATE)
        self.assertEqual(self._effect("make -f makefile.cmake"), EFFECT_BUILD)
        self.assertEqual(self._effect("pytest -q"), EFFECT_RUN)
        self.assertEqual(self._effect("source env.sh"), EFFECT_ENV_SETUP)
        self.assertEqual(self._effect("./a.out"), EFFECT_RUN)

    def test_a_module_invoked_validator_keeps_the_validator_effect(self):
        # `python -m py_compile` is a check; falling back to `python`'s own effect
        # would make it a run of the project's code.
        self.assertEqual(self._effect("python -m py_compile foo.py"), EFFECT_VALIDATE)
        self.assertEqual(self._effect("python -m ruff check ."), EFFECT_VALIDATE)
        self.assertEqual(self._effect("python -m pytest"), EFFECT_RUN)

    def test_an_unknown_module_falls_back_to_the_interpreter(self):
        self.assertEqual(self._effect("python -m mypkg.cli"), EFFECT_RUN)

    def test_every_exec_command_declares_an_effect(self):
        self.assertEqual(set(EXEC_COMMANDS) - set(EXEC_EFFECTS), set())

    def test_exec_commands_is_exactly_the_union_of_the_groups(self):
        self.assertEqual(
            EXEC_COMMANDS,
            VALIDATOR_COMMANDS | BUILD_COMMANDS | RUN_COMMANDS | ENV_SETUP_COMMANDS,
        )

    def test_the_tier_tables_only_ever_grade_validators(self):
        # A head absent from VALIDATOR_TIER credits nothing; a head present in it that
        # is not declared a validator would grade something that was never a check.
        for head in (*VALIDATOR_TIER, *PROJECT_VALIDATORS):
            self.assertEqual(EXEC_EFFECTS.get(head), EFFECT_VALIDATE, head)


class ChdirTests(unittest.TestCase):
    """`cd` is its own CHDIR kind so a later segment's relative operand can be rebased."""

    def test_cd_is_chdir_with_target(self):
        seg = classify_bash_command("cd subdir")[0]
        self.assertEqual(seg.kind, Kind.CHDIR)
        self.assertEqual(seg.operands, ["subdir"])

    def test_cd_no_target_carries_nothing(self):
        self.assertEqual(classify_bash_command("cd")[0].operands, [])
        self.assertEqual(classify_bash_command("cd -")[0].operands, [])

    def test_cd_then_exec_chain(self):
        segs = classify_bash_command("cd sub && pytest t.py")
        self.assertEqual([s.kind for s in segs], [Kind.CHDIR, Kind.EXEC])
        self.assertEqual(segs[1].operands, ["t.py"])

    def test_cd_is_read_only_but_exec_chain_is_not(self):
        self.assertTrue(bash_command_is_readonly("cd sub && cat t.py"))
        self.assertFalse(bash_command_is_readonly("cd sub && pytest t.py"))

    def test_substitution_is_opaque(self):
        for cmd in ["cat $(which python)", "echo `whoami`", "cat ${HOME}/x",
                    "diff <(ls) <(ls)"]:
            self.assertIsNone(classify_bash_command(cmd), cmd)

    def test_quoting_decides_what_is_opaque(self):
        # Quoting is what makes a character do anything, so the test reads the raw
        # command: a metacharacter inside quotes is text bash acts on in no way, and a
        # search pattern is where one usually sits. Refusing those refused every literal
        # occurrence — and left the out-of-workspace gate unable to see such a command's
        # paths at all, so the server refused them with no prompt the user could answer.
        for cmd in ('echo "(absent)"', "grep '$HOME' f.py", 'grep "a>b" f.py',
                    "echo 'cost: $5'", 'python3 -c "print(1)"'):
            self.assertIsNotNone(classify_bash_command(cmd), cmd)
        # Double quotes do not stop an expansion, so the shell's own rule is kept.
        for cmd in ('grep "$HOME" f.py', "cat $HOME/x"):
            self.assertIsNone(classify_bash_command(cmd), cmd)

    def test_file_redirection_is_a_write(self):
        # A redirect to a file creates one, so the segment cannot stay read-only —
        # and the file it creates is the operand.
        for cmd in ("cat foo > out.txt", "cat foo >> out.txt", "ls > out.txt",
                    "grep -rn foo src > hits.txt"):
            segs = classify_bash_command(cmd)
            self.assertEqual([s.kind for s in segs], [Kind.WRITE], cmd)
            self.assertEqual(segs[0].operands, ["out.txt"] if "out.txt" in cmd
                             else ["hits.txt"], cmd)
        self.assertFalse(bash_command_is_readonly("ls > out.txt"))

    def test_redirection_does_not_relabel_an_exec_or_write(self):
        # A command that already writes/executes keeps its kind and its operands:
        # `pytest t.py > log` must still credit t.py as the file it validated.
        segs = classify_bash_command("pytest t.py > log.txt")
        self.assertEqual([s.kind for s in segs], [Kind.EXEC])
        self.assertEqual(segs[0].operands, ["t.py"])
        self.assertFalse(bash_command_is_readonly("pytest t.py > log.txt"))

    def test_input_redirection_keeps_the_command_kind(self):
        # Reading stdin from a file adds no side effect; the file is confined by
        # the server and surfaced by the gate, but the kind is unchanged.
        self.assertEqual(_kinds("cat < in.txt"), [Kind.READ])
        self.assertEqual(_kinds("python x.py < in.txt"), [Kind.EXEC])

    def test_heredoc_is_opaque(self):
        # A heredoc body is not an argv, and its lines are not commands.
        self.assertIsNone(classify_bash_command("cat > f.txt <<EOF\nhi\nEOF"))
        self.assertIsNone(classify_bash_command("cat <<< text"))

    def test_fd_redirection_is_transparent(self):
        # Silencing/merging a stream adds no side effect: the segment keeps its
        # kind and stays plan-safe. The source fd must not leak into argv.
        for cmd in ("which nvcc 2>/dev/null", "which pdflatex 2>&1",
                    "ls 2>/dev/null", "pwd &>/dev/null"):
            self.assertIsNotNone(classify_bash_command(cmd), cmd)
            self.assertTrue(bash_command_is_readonly(cmd), cmd)
        self.assertEqual(classify_bash_command("grep -n foo bar.py 2>/dev/null")[0].kind,
                         Kind.SEARCH)
        self.assertEqual(_kinds("cat a.py 2>&1"), [Kind.READ])
        # An exec segment is not laundered into a read-only one by a redirect.
        self.assertFalse(bash_command_is_readonly("pytest -q 2>/dev/null"))

    def test_multiline_command_segments_per_line(self):
        # An unquoted newline is a separator, so each line is its own segment —
        # never folded into the argv of the line above (which would classify
        # `cat a.py` + `rm -rf .` as a single harmless read).
        self.assertEqual(_kinds("cat a.py\nls src"), [Kind.READ, Kind.INSPECT])
        self.assertEqual(_kinds("cat a.py\nrm -rf ."), [Kind.READ, Kind.UNKNOWN])
        self.assertFalse(bash_command_is_readonly("cat a.py\nrm -rf ."))
        self.assertFalse(bash_command_is_readonly("cat a.py\npytest -q"))
        # A newline right after a connector continues the same chain.
        self.assertEqual(_kinds("cat a.py &&\nls src"), [Kind.READ, Kind.INSPECT])
        # Blank lines and a trailing newline carry no command.
        self.assertEqual(_kinds("cat a.py\n\nls src\n"), [Kind.READ, Kind.INSPECT])

    def test_newline_inside_quotes_is_data(self):
        # A multi-line `-c` body is one exec segment, not a chain. (Quoted parens in
        # the body are text to bash and classify like any other token; what would make
        # such a body opaque is an expansion, which is unrelated to the newlines.)
        self.assertEqual(_kinds('python3 -c "\nimport re\nx = 1\n"'), [Kind.EXEC])
        self.assertEqual(_kinds("cat 'a\nb.py'"), [Kind.READ])

    def test_unknown_leading_command_classifies_as_a_run(self):
        """A head no group places classifies as UNKNOWN, a run: never plan-safe, never
        approval-exempt, its operands still credited and confined.
        """
        for cmd in ("rm -rf .", "curl http://x", "awk '{print}' f.txt",
                    "bash -c 'ls'", "git bisect start"):
            segments = classify_bash_command(cmd)
            self.assertIsNotNone(segments, cmd)
            self.assertEqual([s.kind for s in segments], [Kind.UNKNOWN], cmd)
            self.assertFalse(bash_command_is_readonly(cmd), cmd)
        # The operands are still extracted, which is what keeps them confined.
        self.assertEqual(classify_bash_command("rm -rf build/")[0].operands, ["build/"])
        # A wrapper is not the command it wraps.
        self.assertEqual(_kinds("timeout 60 pytest -q"), [Kind.EXEC])
        self.assertEqual(classify_bash_command("timeout 60 pytest -q")[0].head, "pytest")


class CapabilityProbeTests(unittest.TestCase):
    """`which X || true` — how the agent asks whether a toolchain exists.

    Every piece of the idiom must stay plan-safe, or the probe is rejected and the
    agent has no way to establish availability except by trying commands that fail.
    """

    def test_noop_commands_are_neutral(self):
        for cmd in ("true", "false", ":"):
            self.assertEqual(_kinds(cmd), [Kind.NEUTRAL], cmd)

    def test_probe_idiom_is_read_only(self):
        for cmd in ("which pdflatex",
                    "which pdflatex || true",
                    "which pdflatex 2>/dev/null || true",
                    "which pdflatex || echo missing"):
            self.assertTrue(bash_command_is_readonly(cmd), cmd)


class FileManagementTests(unittest.TestCase):
    """`mv`/`cp`/`mkdir` are unconditional writes; `cd` is not."""

    def test_file_management_is_write(self):
        for cmd in ("mv a.py b.py", "cp a.py b.py", "cp -r src dst", "mkdir build"):
            self.assertEqual(_kinds(cmd), [Kind.WRITE], cmd)

    def test_file_management_is_not_plan_safe(self):
        for cmd in ("mv a.py b.py", "cp a.py b.py", "mkdir build",
                    "ls && cp a.py b.py"):
            self.assertFalse(bash_command_is_readonly(cmd), cmd)

    def test_only_the_destination_is_credited(self):
        # The source of a move is gone afterwards, so crediting it would leave the
        # observation layer tracking a file that no longer exists.
        self.assertEqual(classify_bash_command("mv old.py new.py")[0].operands, ["new.py"])
        self.assertEqual(classify_bash_command("cp -r src dst")[0].operands, ["dst"])
        self.assertEqual(classify_bash_command("mkdir -p a b")[0].operands, ["a", "b"])

    def test_cd_remains_read_only(self):
        self.assertTrue(bash_command_is_readonly("cd sub && ls"))


class TexTests(unittest.TestCase):
    """TeX engines are executions, gated exactly like the compilers."""

    def test_tex_engines_are_exec(self):
        for cmd in ("pdflatex main.tex", "xelatex -interaction=nonstopmode d.tex",
                    "latexmk -pdf main.tex", "bibtex main", "biber main"):
            self.assertEqual(_kinds(cmd), [Kind.EXEC], cmd)

    def test_tex_is_not_plan_safe(self):
        self.assertFalse(bash_command_is_readonly("pdflatex main.tex"))

    def test_tex_credits_its_source_operand(self):
        self.assertEqual(classify_bash_command("pdflatex main.tex")[0].operands,
                         ["main.tex"])
        self.assertEqual(classify_bash_command("pdflatex main.tex")[0].head, "pdflatex")

    def test_empty_and_malformed(self):
        for cmd in ["", "   ", "&& ls", "cat $(cat f)", None]:
            self.assertIsNone(classify_bash_command(cmd), repr(cmd))


class NestedCommandParsingTests(unittest.TestCase):
    """``find … -exec CMD {} \\;`` is split into its own segment; tokenization of any command
    without ``-exec`` is unchanged.
    """

    def _segs(self, cmd):
        from mimir.shared.shell.syntax import parse_segments
        return [(s.argv, s.nested) for s in parse_segments(cmd)]

    def test_nested_command_becomes_its_own_segment(self):
        segs = self._segs(r'find . -name "*.py" -exec grep -l wave {} \;')
        self.assertEqual(segs, [
            (["find", ".", "-name", "*.py"], False),
            (["grep", "-l", "wave", "{}"], True),
        ])

    def test_plus_terminator(self):
        self.assertEqual(self._segs("find . -type f -exec wc -l {} +"), [
            (["find", ".", "-type", "f"], False),
            (["wc", "-l", "{}"], True),
        ])

    def test_find_args_after_the_terminator_stay_with_find(self):
        # The `;` must be consumed as a terminator, not read as a chain separator —
        # otherwise the command splits in the wrong place.
        self.assertEqual(self._segs(r"find . -name x -exec grep q {} \; -print"), [
            (["find", ".", "-name", "x", "-print"], False),
            (["grep", "q", "{}"], True),
        ])

    def test_unterminated_exec_raises(self):
        from mimir.shared.shell.syntax import ShellParseError, parse_segments
        with self.assertRaises(ShellParseError):
            parse_segments("find . -exec grep q {}")

    def test_a_redirection_inside_the_payload_belongs_to_find(self):
        # The shell applies it to find, so it must be confined like any other write.
        from mimir.shared.shell.syntax import parse_segments
        segs = parse_segments(r"find . -exec cat {} > /tmp/out \;")
        self.assertEqual([(s.argv, s.write_targets) for s in segs],
                         [(["find", "."], ["/tmp/out"]), (["cat", "{}"], [])])

    def test_another_operator_inside_the_payload_raises(self):
        from mimir.shared.shell.syntax import ShellParseError, parse_segments
        for cmd in (r"find . -exec sh {} | tee /tmp/x \;", r"find . -exec a {} && b \;"):
            with self.subTest(cmd), self.assertRaises(ShellParseError):
                parse_segments(cmd)

    def test_readonly_nested_set_is_derived_not_relisted(self):
        from mimir.shared.shell.vocabulary import (
            INSPECT_COMMANDS,
            NEUTRAL_COMMANDS,
            READ_COMMANDS,
            READONLY_NESTED_COMMANDS,
            SEARCH_COMMANDS,
            WRITE_COMMANDS,
            EXEC_COMMANDS,
        )
        self.assertEqual(
            READONLY_NESTED_COMMANDS,
            READ_COMMANDS | SEARCH_COMMANDS | INSPECT_COMMANDS | NEUTRAL_COMMANDS,
        )
        # Writers and execs must never be nestable: their operands include `{}`.
        self.assertFalse(READONLY_NESTED_COMMANDS & (WRITE_COMMANDS | EXEC_COMMANDS))

    def test_tokenization_unchanged_for_commands_without_exec(self):
        # The invariance guard. Every command exercised elsewhere in this file plus
        # the awkward shapes: none contains `-exec`, so all must parse to exactly
        # one non-nested segment set, unchanged by the nested-command state machine.
        from mimir.shared.shell.syntax import parse_segments
        corpus = [
            "ls -la", "grep -n foo bar.py", "cat a.py | head -20",
            "cd sub && pytest t.py", "python -c 'print(1)'",
            "gcc solver.c -O2 -o solver.out", "sed -i s/a/b/ mod.py",
            "ruff check .", "pytest -q", "find . -name '*.py'",
            "ls src && cat src/main.py", "echo hi > out.txt",
            "python x.py 2>/dev/null", "module load cuda && make",
            "grep -rn 'a; b' f.py", "wc -l *.py", "which nvcc || true",
            "find . -type d -name build", "pdflatex main.tex",
        ]
        for cmd in corpus:
            segs = parse_segments(cmd)
            self.assertTrue(all(not s.nested for s in segs), cmd)
            # Nothing was consumed or reordered: every segment still has an argv.
            self.assertTrue(all(s.argv for s in segs), cmd)

    def test_semicolon_outside_exec_still_separates(self):
        self.assertEqual(self._segs("ls ; pwd"), [(["ls"], False), (["pwd"], False)])

    def test_quoted_semicolon_is_still_data(self):
        segs = self._segs("grep -rn 'a; b' f.py")
        self.assertEqual(segs, [(["grep", "-rn", "a; b", "f.py"], False)])


if __name__ == "__main__":
    unittest.main()
