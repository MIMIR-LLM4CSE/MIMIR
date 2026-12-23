"""Housekeeping the user does without asking the model: memory, benches, proxies, modules.

Each is one direct tool call (``CommandHost.call_tool``), around the guardrails: the
user invoked it themselves, and the approval and observation machinery exists to judge
what the *model* asked for.
"""
from __future__ import annotations

import json

from .base import Command, CommandHost, CommandResult, Item


def _failure(payload: dict, what: str) -> CommandResult | None:
    """The error to report, if the call failed.

    Read as an empty listing, "no agent is running" or a tool error said "No memories
    stored" — of a store that may well be full.
    """
    if payload.get("status") in (None, "ok"):
        return None
    return CommandResult.error(payload.get("error") or f"{what} failed")


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


class MemoryCommand(Command):
    """The memory tools existed, but only the model could reach them, so "forget what
    you learned about this project" was a request rather than an action — and a stale
    memory keeps being recalled into every prompt until somebody removes it."""
    name = "memory"
    help = (("list", "inspect persistent memory"),
            ("clear", "wipe this workspace's memory (global memory is untouched)"),
            ("delete <name>", "remove one memory"))

    async def run(self, host: CommandHost, args: list[str]) -> CommandResult:
        sub = args[0] if args else ""
        if sub == "list":
            payload = await host.call_tool("memory_list_all", {"scope": "all"})
            if (failed := _failure(payload, "listing")):
                return failed
            entries = payload.get("memory") or []
            return CommandResult(
                _plural(len(entries), "memory", "memories") if entries
                else "No memories stored",
                # The scope rides on each label: a fact reaching every workspace and
                # one reaching only this project look identical without it.
                [Item(f"[{e.get('scope', '?')}] {e.get('name', '?')}",
                      (e.get("description") or "").strip()) for e in entries],
                tone="ok" if entries else "empty", label="/memory list")
        if sub == "delete" and len(args) >= 2:
            payload = await host.call_tool("memory_delete", {"name": args[1]})
            if (failed := _failure(payload, "delete")):
                return failed
            scope = payload.get("scope", "")
            return CommandResult(f"Deleted 1 {scope} memory".replace("  ", " "),
                                 [Item(args[1])], tone="warn", label="/memory delete")
        if sub == "clear":
            # Workspace only, and named as such: the global memory is every other
            # workspace's too, so this command does not wipe it on a bare word.
            # Irreversible, and deliberately typed in full by the person whose memory
            # it is; the count is reported, since a wipe that says nothing reads as a
            # wipe that did not happen.
            payload = await host.call_tool("memory_clear", {"scope": "workspace"})
            if (failed := _failure(payload, "clear")):
                return failed
            n = payload.get("cleared", 0)
            return CommandResult(
                f"Cleared {_plural(n, 'workspace memory', 'workspace memories')}",
                note="This cannot be undone. Global memory is untouched.",
                tone="warn", label="/memory clear")
        return self.usage()


def _value(v: object) -> str:
    return "?" if v is None else f"{v:.4g}" if isinstance(v, float) else str(v)


def _bench_line(b: dict) -> str:
    """One bench as a line: its best against its baseline, its trials, a trial running."""
    if b.get("error"):
        return str(b["error"])
    if not b.get("campaign") or (b["campaign"] or {}).get("status") != "active":
        return "no campaign open"
    best, goal = b.get("best") or {}, b.get("goal") or {}
    line = (f"{goal.get('metric', '?')} {_value(best.get('value'))} (trial {best.get('trial', '?')}), "
            f"baseline {_value(b.get('baseline'))}, {_plural(int(b.get('trials') or 0), 'trial', 'trials')}")
    return line + (f", trial {b['running']} running" if b.get("running") is not None else "")


class BenchCommand(Command):
    """Where each bench stands, read without a round trip through the model, and a
    campaign closed, or a bench cleaned or deleted, by the person who opened it."""
    name = "bench"
    help = (("list", "every bench of this workspace, its best against its baseline"),
            ("status <name>", "one bench: goal, target, campaign, best, last trial"),
            ("usage", "the disk the benches take, and where"),
            ("stop <name>", "end the trial running, here or on a scheduler"),
            ("end <name>", "check a bench's best once more and close its campaign"),
            ("clean <name>", "drop a bench's closed campaigns but the last, and the snapshots nothing names"),
            ("delete <name>", "remove a bench and all it kept, once no campaign is open; the files stay"),
            ("doctor <name>", "check a bench's paths, store, nodes, GPUs, budget and commands"),
            ("import [path]", "what each proxy of a proxy_bench/ becomes as a bench"))

    async def run(self, host: CommandHost, args: list[str]) -> CommandResult:
        sub = args[0] if args else ""
        if sub == "list":
            payload = await host.call_tool("bench_status", {})
            if (failed := _failure(payload, "list")):
                return failed
            rows = payload.get("benches") or []
            return CommandResult(
                _plural(len(rows), "bench", "benches") if rows else "No bench in this workspace",
                [Item(r.get("bench", "?"), _bench_line(r)) for r in rows],
                note=f"Kept in {payload.get('dir')}" if payload.get("dir") else "",
                tone="ok" if rows else "empty", label="/bench list")
        if sub == "status" and len(args) >= 2:
            payload = await host.call_tool("bench_status", {"name": args[1]})
            if (failed := _failure(payload, "status")):
                return failed
            last = payload.get("last") or {}
            items = [Item("standing", _bench_line(payload)),
                     Item("target", str(payload.get("target", "?"))),
                     Item("workspace", str(payload.get("workspace", "?")))]
            if last:
                items.append(Item("last trial", f"{last.get('trial')}: {last.get('verdict')} ({last.get('kind')})"
                                                + (f" — {last['note']}" if last.get("note") else "")))
            return CommandResult(f"Bench '{args[1]}'", items, label="/bench status")
        if sub == "usage":
            payload = await host.call_tool("bench_status", {"what": "usage"})
            if (failed := _failure(payload, "usage")):
                return failed
            per = payload.get("benches") or {}
            return CommandResult(
                f"{(payload.get('bytes') or 0) / 1024**2:.1f} MB in {payload.get('dir', '?')}",
                [Item(name, f"{(row.get('bytes') or 0) / 1024**2:.1f} MB") for name, row in sorted(per.items())],
                note="MIMIR_BENCH_DIR or MIMIR_STATE_HOME moves it.", label="/bench usage")
        if sub == "import":
            payload = await host.call_tool("bench_status", {"what": "import", "path": " ".join(args[1:])})
            if (failed := _failure(payload, "import")):
                return failed
            rows = payload.get("proxies") or []
            items = [Item(r.get("proxy", "?"), r["error"] if r.get("error") else
                          f"bench {r.get('bench')}, {_plural(int(r.get('session_runs') or 0), 'run', 'runs')} kept in "
                          f"lab/history" + (f"; to complete: {'; '.join(r['untranslated'])}" if r.get("untranslated")
                                            else "")) for r in rows]
            return CommandResult(
                f"{_plural(len(rows), 'proxy', 'proxies')} in {payload.get('store', '?')} "
                f"({(payload.get('bytes') or 0) / 1024**2:.0f} MB)", items,
                note=("Ask the model to set each up: bench_setup(name=<proxy>, from_proxy=<this store>) writes "
                      "its bench.toml, keeps its sessions' records and measures its baseline. Remove the "
                      "directory once the benches stand."), label="/bench import")
        if sub == "stop" and len(args) >= 2:
            payload = await host.call_tool("bench_decide", {"name": args[1], "action": "stop"})
            if (failed := _failure(payload, "stop")):
                return failed
            stopped = payload.get("stopped", payload.get("trial"))
            return CommandResult(f"Bench '{args[1]}': " + ("nothing was running" if stopped is None else
                                 "the last checks are stopped" if "final" in (stopped, payload.get("what")) else
                                 f"trial {stopped} is stopped"),
                                 tone="empty" if stopped is None else "warn", label="/bench stop")
        if sub == "end" and len(args) >= 2:
            payload = await host.call_tool("bench_decide", {"name": args[1], "action": "end"})
            if (failed := _failure(payload, "end")):
                return failed
            best = payload.get("best") or {}
            return CommandResult(f"Ended the campaign of bench '{args[1]}'",
                                 [Item("best", f"{_value(best.get('value'))} (trial {best.get('trial', '?')})"),
                                  Item("baseline", _value(payload.get("baseline"))),
                                  Item("gain", f"{_value(payload.get('gain_pct'))} %"),
                                  *(Item(str(c.get("check", "?")), f"{c.get('status')}: {c.get('why')}")
                                    for c in (payload.get("final") or {}).get("checks") or [])],
                                 tone="warn", label="/bench end")
        if sub == "doctor" and len(args) >= 2:
            payload = await host.call_tool("bench_status", {"name": args[1], "what": "doctor"})
            if (failed := _failure(payload, "doctor")):
                return failed
            checks = payload.get("checks") or []
            bad = [c for c in checks if not c.get("ok")]
            return CommandResult(f"Bench '{args[1]}': " + (f"{len(bad)} check(s) failing" if bad else "every check passes"),
                                 [Item(str(c.get("check", "?")), ("ok: " if c.get("ok") else "failing: ")
                                       + (c["detail"] if isinstance(c.get("detail"), str) else json.dumps(c.get("detail"))))
                                  for c in checks],
                                 tone="warn" if bad else "ok", label="/bench doctor")
        if sub == "clean" and len(args) >= 2:
            payload = await host.call_tool("bench_decide", {"name": args[1], "action": "clean"})
            if (failed := _failure(payload, "clean")):
                return failed
            removed = payload.get("removed") or []
            return CommandResult(f"Cleaned bench '{args[1]}'",
                                 [Item("campaigns removed", ", ".join(removed) or "none"),
                                  Item("campaigns kept", ", ".join(payload.get("kept") or []) or "none"),
                                  Item("freed", f"{(payload.get('freed_bytes') or 0) / 1024**2:.1f} MB of snapshots")],
                                 tone="warn", label="/bench clean")
        if sub == "delete" and len(args) >= 2:
            payload = await host.call_tool("bench_decide", {"name": args[1], "action": "delete"})
            if (failed := _failure(payload, "delete")):
                return failed
            return CommandResult(f"Deleted bench '{args[1]}'",
                                 [Item("freed", f"{(payload.get('freed_bytes') or 0) / 1024**2:.1f} MB")],
                                 note="The workspace's files are untouched.", tone="warn", label="/bench delete")
        return self.usage()


_NO_CATALOGUE = ("The platform server is not connected, so there is no module "
                 "catalogue. Enable it with: /servers on platform")


def _catalogue_status(payload: dict) -> CommandResult:
    if not payload.get("indexed"):
        return CommandResult(
            "Module catalogue: not indexed",
            [Item("module system", str(payload.get("module_system", "?")))],
            note=payload.get("note", ""), tone="empty")
    digest = payload.get("digest") or {}
    items = [
        Item("host", str(payload.get("hostname", "?"))),
        Item("module system", str(payload.get("module_system", "?"))),
        Item("entries", str(payload.get("count", 0))),
        Item("detail level", f"{payload.get('tier', '?')}"
             + (" (partial)" if payload.get("partial") else "")),
        Item("built", str(payload.get("built_at", "?"))),
        Item("up to date", "yes" if payload.get("signal_fresh")
             else "no — rebuilds on next search"),
    ]
    if payload.get("enriching"):
        items.append(Item("enriching", "in progress"))
    node_types = digest.get("node_types") or []
    if node_types:
        items.append(Item("node types", f"{len(node_types)} distinct hardware signatures"))
    return CommandResult("Module catalogue", items,
                         note="/modules refresh to rebuild, /modules <term> to search.")


def _module_hits(payload: dict) -> CommandResult:
    modules = payload.get("modules") or []
    if not modules:
        return CommandResult("No module matched", tone="empty")
    items = [Item(entry.get("load", "") + (" (default)" if entry.get("default") else ""),
                  (entry.get("description") or "").strip()) for entry in modules]
    note = "Load one with: module load <name>"
    if (payload.get("catalogue") or {}).get("enriching"):
        note = "Descriptions are still being indexed in the background. " + note
    return CommandResult(
        f"{len(modules)} of {payload.get('total_indexed', '?')} indexed modules",
        items, note=note)


def _catalogue_failure(payload: dict) -> CommandResult | None:
    failed = _failure(payload, "catalogue")
    if failed is not None and "not connected" in failed.title:
        return CommandResult.error(_NO_CATALOGUE)
    return failed


class ModulesCommand(Command):
    name = "modules"
    help = (("", "environment-module catalogue: index status"),
            ("refresh", "force a rebuild of the catalogue"),
            ("<term>", "search the catalogue"))

    async def run(self, host: CommandHost, args: list[str]) -> CommandResult:
        if not args:
            payload = await host.call_tool("platform_catalogue_status", {})
            return _catalogue_failure(payload) or _catalogue_status(payload)
        if args[0].lower() == "refresh":
            payload = await host.call_tool(
                "platform_search", {"query": "*", "limit": 1, "refresh": True})
            if (failed := _catalogue_failure(payload)):
                return failed
            catalogue = payload.get("catalogue") or {}
            return CommandResult(
                f"Rebuilt: {payload.get('total_indexed', 0)} modules indexed "
                f"(detail level: {catalogue.get('tier', '?')})",
                note=("Descriptions are being filled in in the background."
                      if catalogue.get("enriching") else ""))
        payload = await host.call_tool(
            "platform_search", {"query": " ".join(args), "limit": 20})
        if (failed := _catalogue_failure(payload)):
            return failed
        if payload.get("module_system") == "none":
            return CommandResult(payload.get("note", "No module system on this host."),
                                 tone="empty")
        return _module_hits(payload)


HOUSEKEEPING_COMMANDS: tuple[Command, ...] = (MemoryCommand(), BenchCommand(), ModulesCommand())
