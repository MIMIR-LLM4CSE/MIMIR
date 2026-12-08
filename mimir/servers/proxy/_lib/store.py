"""A proxy's store: the tree it measures and the directory holding its state
(``<tree>/proxy_bench/``): the registry, suites, references, runs and optimisation
sessions, and their locks. Every tool call names its store (``Store.at``): the agent's
workspace, or any directory a proxy lives in. The stores this user has written in,
wherever they are, are listed under the global state (``Store.known``), for the views
that offer proxies.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import shutil
import threading
from dataclasses import dataclass

from ....shared import exec_seals, locks
from ....shared.atomic import read_json, write_json
from ....shared.git_project import keep_out_of_commits
from ....shared.paths.protected import PROXY_STORE_DIRNAME
from ....shared.paths.state import global_state_dir
from ....shared.paths.work_root import current_store_dir, store_dir_of, workspace_root
from ....shared.responses import err


def run_dir_names(parent: str) -> list[str]:
    """Run-dir names under *parent*, newest first; the 'active' symlink excluded."""
    if not os.path.isdir(parent):
        return []
    return sorted(
        [d for d in os.listdir(parent)
         if d != "active" and os.path.isdir(os.path.join(parent, d))],
        reverse=True,
    )


@contextlib.contextmanager
def file_lock(lock_path: str):
    """The exclusive lock on *lock_path* (``shared.locks``), its directory made if needed."""
    with locks.exclusive(lock_path):
        yield


# Re-entrant per registry: the depth of each registry lock this thread holds.
_REGISTRY_LOCK_LOCAL = threading.local()

# ── the seal on running the proxy directly ────────────────────────────────────
# While a proxy's optimisation is open it runs through proxy_eval(op='run') only, from any
# session: a direct run skips reference sealing, the invariants and the ratchet. The
# client's execution gate reads the seal (shared/exec_seals), and its evidence reads the
# source a run measures.

SEAL_OWNER = "proxy"
SEAL_REFUSAL = "Direct execution of the proxy under optimization is blocked."
SEAL_HINT = (
    "The optimization of proxy {name!r} is open. Run it through "
    "proxy_eval(op='run', {args}) — executing it directly bypasses reference "
    "sealing, the numerical invariants and the ratchet, so a hand-run cannot be a valid "
    "result. To run it directly again, end its optimization with "
    "proxy_eval(op='end', {args})."
)


def _index_path() -> str:
    """The stores this user has written in: ``{real store dir: {"root", "dir"}}``."""
    return os.path.join(global_state_dir(), "proxy", "stores.json")


@dataclass(frozen=True)
class Store:
    """*root* is the tree the proxy measures, as spelled (a build directory keeps its
    symlinks); *dir* is where its state lives."""

    root: str
    dir: str

    @classmethod
    def at(cls, root: str = "") -> "Store":
        """The store of directory *root*: its tree and ``<root>/proxy_bench``. Without
        *root*, the workspace's: ``MCP_FILES_ROOT`` (else the current directory), and
        ``MIMIR_PROXY_BENCH_DIR`` when set (a sub-agent shares its caller's state)."""
        if root:
            return cls(os.path.abspath(os.path.expanduser(root)), store_dir_of(root))
        return cls(workspace_root(), os.path.abspath(current_store_dir()))

    @classmethod
    def known(cls) -> list["Store"]:
        """The workspace's store, then every other one a proxy was written in that is
        still there, wherever it is."""
        here = cls.at()
        out, seen = [here], {os.path.realpath(here.dir)}
        for key, row in sorted((read_json(_index_path(), {}) or {}).items()):
            if key in seen or not isinstance(row, dict) or not os.path.isdir(key):
                continue
            seen.add(key)
            out.append(cls(str(row.get("root") or ""), str(row.get("dir") or key)))
        return out

    def elsewhere(self) -> bool:
        """Whether a call must name this store's root to reach it: it is not the one
        ``Store.at()`` gives."""
        return self != Store.at()

    def remember(self) -> None:
        """Put this store among the user's (``known``), once, and keep it out of its
        project's commits (``git_project.keep_out_of_commits``, asked until there is a
        repository). Its tree is the one it belongs to: a ``proxy_bench/`` is its
        directory's, whichever copy shares it."""
        keep_out_of_commits(self.dir)
        key = os.path.realpath(self.dir)
        index = read_json(_index_path(), {}) or {}
        if key in index:
            return
        with locks.exclusive(_index_path() + ".lock"):
            index = read_json(_index_path(), {}) or {}
            if key in index:
                return
            named = os.path.basename(os.path.normpath(self.dir)) == PROXY_STORE_DIRNAME
            index = {k: v for k, v in index.items() if os.path.isdir(k)}
            index[key] = {"root": os.path.dirname(os.path.normpath(self.dir)) if named else self.root,
                          "dir": self.dir}
            write_json(_index_path(), index, indent=2)

    # ── what a process started for this store is given ────────────────────────

    def argv(self) -> list[str]:
        """The arguments naming this store to a runner or worker (``--root``, ``--store``)."""
        return ["--root", self.root, "--store", self.dir]

    def script_lines(self) -> list[str]:
        """A batch script's move into the tree, before its work."""
        return [f"cd {shlex.quote(self.root)} || exit 1"]

    def call_args(self, proxy_name: str) -> dict:
        """The tool arguments that reach *proxy_name* from any session: its name, and the
        root when the store is that root's own (``Store.at(root)`` finds it again)."""
        args = {"proxy_name": proxy_name}
        if os.path.normpath(self.dir) == os.path.join(os.path.normpath(self.root), PROXY_STORE_DIRNAME):
            args["root"] = self.root
        return args

    # ── layout ────────────────────────────────────────────────────────────────

    def real_root(self) -> str:
        """The tree, realpath-resolved: two spellings of one file are one file."""
        return os.path.realpath(self.root)

    def registry_path(self) -> str:
        return os.path.join(self.dir, "registry.json")

    def registry_lock_path(self) -> str:
        return self.registry_path() + ".lock"

    def requests_file(self) -> str:
        """The R&D requests put from the code map, across every proxy: one list."""
        return os.path.join(self.dir, "requests.json")

    def refs_dir(self) -> str:
        return os.path.join(self.dir, "references")

    def runs_dir(self) -> str:
        return os.path.join(self.dir, "runs")

    def suites_dir(self) -> str:
        return os.path.join(self.dir, "suites")

    def scaffolds_dir(self) -> str:
        return os.path.join(self.dir, "scaffolds")

    def opt_runs_dir(self) -> str:
        return os.path.join(self.dir, "opt_runs")

    def history_dir(self) -> str:
        """The sessions the code map keeps after their state went (a clean, a re-baseline):
        ``history/<proxy>@<stamp>.json``."""
        return os.path.join(self.dir, "history")

    def opt_session_runs_dir(self, proxy_name: str) -> str:
        """Directory that holds timestamped run dirs for one proxy's opt sessions."""
        return os.path.join(self.opt_runs_dir(), proxy_name)

    def opt_config_file(self, proxy_name: str) -> str:
        return os.path.join(self.opt_session_runs_dir(proxy_name), "opt_config.json")

    def spec_history_file(self, proxy_name: str) -> str:
        """How a measured session's spec changed, and why: opt_runs/<proxy>/spec_history.jsonl."""
        return os.path.join(self.opt_session_runs_dir(proxy_name), "spec_history.jsonl")

    def merge_file(self, proxy_name: str) -> str:
        """A merge session's state (its sources, its phase, what it kept)."""
        return os.path.join(self.opt_session_runs_dir(proxy_name), "merge.json")

    def opt_active_link(self, proxy_name: str) -> str:
        return os.path.join(self.opt_session_runs_dir(proxy_name), "active")

    def opt_ledger_file(self, proxy_name: str) -> str:
        """Append-only ledger of every completed run: opt_runs/<proxy>/ledger.jsonl."""
        return os.path.join(self.opt_session_runs_dir(proxy_name), "ledger.jsonl")

    def opt_best_file(self, proxy_name: str) -> str:
        """Best-so-far pointer: opt_runs/<proxy>/best.json."""
        return os.path.join(self.opt_session_runs_dir(proxy_name), "best.json")

    def opt_git_dir(self) -> str:
        """Shadow repository for the tracked tree, inside the store."""
        return os.path.join(self.dir, "opt.git")

    def proxy_runs_dir(self, proxy_name: str) -> str:
        return os.path.join(self.runs_dir(), proxy_name)

    def active_link(self, proxy_name: str) -> str:
        return os.path.join(self.proxy_runs_dir(proxy_name), "active")

    def reference_dir(self, reference_name: str) -> str:
        return os.path.join(self.refs_dir(), reference_name)

    def suite_path(self, name: str) -> str:
        return os.path.join(self.suites_dir(), name, "suite.json")

    def suite_results_dir(self, name: str) -> str:
        return os.path.join(self.suites_dir(), name, "results")

    # ── the seal on running a proxy under optimisation directly ────────────────

    def seal_key(self, proxy_name: str) -> str:
        """One seal per proxy of a store, for every session: the proxy is anyone's."""
        digest = hashlib.sha256(f"{os.path.realpath(self.dir)}\0{proxy_name}".encode()).hexdigest()
        return f"proxy-{digest[:16]}"

    def publish_seal(self, proxy_name: str) -> None:
        """Seal *proxy_name*'s source and executable while its optimisation is open (an
        ``opt_config`` not ended); lift it otherwise."""
        cfg = read_json(self.opt_config_file(proxy_name))
        reg = read_json(self.registry_path())
        open_ = isinstance(cfg, dict) and not cfg.get("ended_at")
        src = cfg.get("proxy_source_path") if open_ else None
        entry = reg.get(proxy_name) if isinstance(reg, dict) else None
        exe = entry.get("executable_path") if open_ and isinstance(entry, dict) else None
        paths = [p for p in (src, exe) if isinstance(p, str) and p]
        if not paths:
            exec_seals.unseal(self.seal_key(proxy_name))
            return
        exec_seals.seal(SEAL_OWNER, self.seal_key(proxy_name), paths,
                        measured=[src] if isinstance(src, str) and src else [],
                        refusal=SEAL_REFUSAL, hint=SEAL_HINT.format(
                            name=proxy_name, args=", ".join(
                                f"{k}={v!r}" for k, v in self.call_args(proxy_name).items())))

    def republish_seals(self) -> None:
        """Re-seal every proxy of the store: a store write may change what a seal covers."""
        reg = read_json(self.registry_path())
        for name in set(self.initialized_sessions()) | set(reg if isinstance(reg, dict) else ()):
            self.publish_seal(name)

    # ── registry ──────────────────────────────────────────────────────────────

    @contextlib.contextmanager
    def registry_lock(self, create: bool = False):
        """A re-entrant (per thread) lock around registry read-modify-write.

        Without a store on disk and without *create*, it does nothing: a read must not create
        ``proxy_bench/``. Only ``register`` passes ``create=True``.
        """
        held = getattr(_REGISTRY_LOCK_LOCAL, "held", None)
        if held is None:
            held = _REGISTRY_LOCK_LOCAL.held = {}
        path = self.registry_lock_path()
        if held.get(path, 0) > 0:
            held[path] += 1
            try:
                yield
            finally:
                held[path] -= 1
            return
        if not create and not os.path.isdir(self.dir):
            yield
            return
        os.makedirs(self.dir, exist_ok=True)
        with locks.exclusive(path):
            held[path] = 1
            try:
                yield
            finally:
                held[path] = 0

    def load_registry(self) -> dict:
        with self.registry_lock():
            path = self.registry_path()
            if os.path.isfile(path):
                try:
                    with open(path) as fh:
                        return json.load(fh)
                except json.JSONDecodeError:
                    backup = path + ".corrupt"
                    try:
                        shutil.copy2(path, backup)
                    except OSError:
                        pass
                    raise RuntimeError(
                        f"registry.json is corrupt (invalid JSON). "
                        f"A backup was saved to {backup}. "
                        "Delete or fix the backup, then re-register your proxies."
                    )
                except OSError:
                    pass
            return {}

    def load_registry_or_err(self) -> tuple[dict, str | None]:
        """Return (registry, None) on success or ({}, error_message) on corruption."""
        try:
            return self.load_registry(), None
        except RuntimeError as exc:
            return {}, str(exc)

    def save_registry(self, reg: dict) -> None:
        # No ``create``: a save is reached either under an outer lock that already took
        # it (register) or on an entry that was found, so the store is already there.
        with self.registry_lock():
            write_json(self.registry_path(), reg, indent=2)
        self.remember()
        self.republish_seals()

    def entry_or_err(self, proxy_name: str) -> tuple[dict, dict | None]:
        """A registered proxy's entry, or ``{}`` and the ready-to-return error saying why not."""
        reg, reg_err = self.load_registry_or_err()
        if reg_err:
            return {}, err(reg_err)
        if proxy_name not in reg:
            return {}, err(f"Proxy '{proxy_name}' not registered.",
                           hint="Call proxy_manage(op='register', ...) first.")
        return reg[proxy_name], None

    # ── references and suites ─────────────────────────────────────────────────

    def load_ref_metrics(self, reference_name: str) -> dict | None:
        return read_json(os.path.join(self.reference_dir(reference_name), "metrics.json"))

    def load_ref_config(self, reference_name: str) -> dict | None:
        return read_json(os.path.join(self.reference_dir(reference_name), "config.json"))

    def ref_output_path(self, reference_name: str) -> str | None:
        rd = self.reference_dir(reference_name)
        for ext in (".npz", ".dat"):
            p = os.path.join(rd, f"output{ext}")
            if os.path.isfile(p):
                return p
        return None

    def load_suite(self, name: str) -> dict | None:
        return read_json(self.suite_path(name))

    def save_suite(self, name: str, suite: dict) -> None:
        write_json(self.suite_path(name), suite, indent=2)

    def latest_suite_results(self, name: str) -> str | None:
        rd = self.suite_results_dir(name)
        if not os.path.isdir(rd):
            return None
        entries = sorted(
            [d for d in os.listdir(rd) if os.path.isdir(os.path.join(rd, d))],
            reverse=True,
        )
        return os.path.join(rd, entries[0]) if entries else None

    # ── optimisation sessions ─────────────────────────────────────────────────

    def opt_sessions(self) -> list[str]:
        """The proxies with an optimisation session here: those whose ledger exists."""
        try:
            names = sorted(os.listdir(self.opt_runs_dir()))
        except OSError:
            return []
        return [n for n in names if os.path.isfile(self.opt_ledger_file(n))]

    def initialized_sessions(self) -> list[str]:
        """The proxies initialised for optimisation here, a run settled or not."""
        try:
            names = sorted(os.listdir(self.opt_runs_dir()))
        except OSError:
            return []
        return [n for n in names if os.path.isfile(self.opt_config_file(n))]

    def load_opt_config(self, proxy_name: str) -> dict:
        if not proxy_name:
            return {}
        return read_json(self.opt_config_file(proxy_name), {}) or {}

    def save_opt_config(self, cfg: dict, proxy_name: str = "") -> None:
        name = proxy_name or cfg.get("proxy_name", "")
        if not name:
            return
        write_json(self.opt_config_file(name), cfg, indent=2)
        self.remember()
        self.publish_seal(name)
