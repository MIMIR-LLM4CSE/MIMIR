# Contributing to MIMIR

Thanks for your interest in improving MIMIR! This guide covers the basics for
getting a development environment running and submitting changes.

## Development setup

```bash
git clone https://github.com/MIMIR-LLM4CSE/MIMIR.git
cd MIMIR
./install.sh                        # creates .venv-<os>-<arch>, installs with the 'vllm' extra
source .venv-linux-x86_64/bin/activate   # the name install.sh printed
pip install -e ".[dev]"             # editable install + pytest, ruff and mypy
```

## Running the checks

```bash
pytest                              # full suite (see pyproject [tool.pytest.ini_options])
pytest mimir/tests/test_signals.py  # a single file
ruff check .                        # lint (see pyproject [tool.ruff.lint])
ruff check . --fix                  # apply the safe fixes
python -m mypy                      # types (see pyproject [tool.mypy])
```

All three must be clean before opening a pull request. `mimir/tests/test_architecture.py`,
part of the suite, also checks the layering, the length of docstrings and the private
accesses in tests (see [ARCHITECTURE.md](docs/ARCHITECTURE.md)).

The ruff rule set is deliberately narrow: `E4`/`E7`/`E9`/`F`, i.e. the checks that
catch a defect (an undefined name, a dead import, a file that would fail at import),
not the ones that impose a house style. Import sorting and formatting are **not**
enforced; please don't turn them on in a change that is about something else, and
don't reformat code you are not otherwise touching.

## VS Code extension

Needs Node.js ≥ 18 and npm (`node -v`, `npm -v`). If you don't have them,
[SETUP.md §6a](docs/SETUP.md#6a-get-nodejs-and-npm) covers the options — including
[nvm](https://github.com/nvm-sh/nvm) when you have no root access.

```bash
cd mimir/vscode-extension
npm install
npm run deploy       # build + install into VS Code (or update it in place)
npm run dev          # rebuild on every save
npm test             # tsc --noEmit (host and webview, tests included), then vitest
npm run package      # build a .vsix without installing it
```

After `npm run deploy`, reload the VS Code window to pick up the new bundle
(`Ctrl+Shift+P` → *Developer: Reload Window*).

## Changing the prose: measure first

The system prompt (`prompt/system_prompt.py`) and the nudge messages
(`guardrails/nudges/messages.py`) are the agent's behaviour, and no unit test can judge a
wording. A change to them is measured before it is made:

1. Write the new wording as a variant, a JSON file naming the ids it replaces —
   `{"name": "terse-validation", "sections": {"validation": "…"}, "messages": {…}}`. The ids
   are those of `system_prompt.SECTIONS` and `messages.MESSAGES`; an unknown one is refused.
2. Run it against the code's own texts, on the scientific benchmark and on any other
   adapter you have:

   ```bash
   python -m mimir.evals run --adapter mimir.evals.benchmarks.scientific:Scientific \
       --variant terse-validation.json --repeat 5 --model <model> --out report.json
   python -m mimir.evals compare report.json
   ```

3. Change the code's text only when the comparison reports a measurable gain. A gap whose
   95 % interval holds zero is reported as no measurable difference: more repetitions, or
   more tasks, are the answer, not a second reading of the same numbers. Several variants
   compared in one run widen every interval (Bonferroni), so that trying five wordings does
   not crown one by luck: try few at a time.

`mimir/evals/variants/` holds the variants under study: `lean_validation` (the Validation
section cut to its rules), `lean_doctrine` (Discovery, Running, Planning and Thinking cut
to theirs) and `lean_gates` (what a gate or a tool result already says where it applies,
dropped). They are measurements, not proposals: the code's text changes only on their
result. A variant keeps the prompt counterpart of every nudge (`test_prompt_variants`):
a loop asking for a rule the variant dropped would measure the contradiction, not the
wording.

`mimir/evals/benchmarks/scientific/` holds nine local tasks on what a generic coding benchmark does
not measure — an invariant kept, a tolerance respected, a speed-up claimed no higher than
measured — and three small changes (a docstring, a rename, a loop bound) that should cost a
few steps. Each `task.json` names its `level` (`L1`…), and the comparison tables the cost per
level as well as overall, so a small change is not averaged into a long one. Each scorer is itself tested to fail the task as given and pass its reference
solution. Two published benchmarks come with adapters, SWE-bench (`mimir.evals.benchmarks.swebench:SWEBench`)
and SciCode (`mimir.evals.benchmarks.scicode:SciCode`); the README says how to run them. Another
benchmark plugs in as a `BenchmarkAdapter` or a `BatchAdapter` (`mimir/runner/types.py`).

## Releasing

MIMIR has one version for the Python package and the extension. The rules for
choosing the number are at the top of [CHANGELOG.md](CHANGELOG.md).

| Step | File or command |
|---|---|
| 1. Move the `[Unreleased]` notes under a new `## [X.Y.Z] — date` heading | `CHANGELOG.md` |
| 2. Set the new version | `pyproject.toml`, `mimir/vscode-extension/package.json`, and the two root `version` fields of `package-lock.json` |
| 3. Check that the three agree | `pytest mimir/tests/test_version.py` |
| 4. Commit, then tag | `git tag vX.Y.Z` |
| 5. Build the extension package | `npm run package` in `mimir/vscode-extension` → `mimir-X.Y.Z.vsix` |

Between releases, add each user-visible change under `[Unreleased]` in the same
commit as the change.

`npm run deploy` updates an installed extension in place only when the version is
the same. After a bump it installs the new `.vsix`, and VS Code retires the old one.

## Project layout

- `mimir/client/` — the agent client (loop, policy, context, UI, backends).
- `mimir/servers/` — MCP tool servers, launched as stdio subprocesses.
- `mimir/skills/` — methodology playbooks, loaded on demand by name.
- `mimir/tests/` — pytest suite.
- `mimir/vscode-extension/` — the VS Code chat frontend (TypeScript + React).

Authoritative docs: `README.md`, `SETUP.md`, `ARCHITECTURE.md`, `POLICY.md`,
`CLIENT_DETAILED.md`, `SERVERS_DETAILED.md`, `EXTENSION_DETAILED.md`,
`PLUGINS_DETAILED.md`.

## Pull requests

- Keep changes focused; describe the motivation and the behavior change.
- Add or update tests for new behavior.
- Update the relevant docs when you change user-facing behavior or policy.
- Run `pytest`, `ruff check .` and `python -m mypy` (and `npm test` for extension
  changes) locally first.

## Reporting issues

Open an issue with reproduction steps, the backend/model you used, and any
relevant tool output or logs.
