"""What the code map asks the model, worded here: the prompts the server publishes and the
states offer as actions (``{"id", "prompt", "args"}``). A frontend names the prompt and adds
what the reader chose; the calls and skills it names stay this server's own."""
from __future__ import annotations

import json
from typing import Any

# How a request's kind reads to the model, one per ``requests.KINDS``.
KIND_WORDS = {"method": "numerical method", "algorithm": "algorithm", "external": "external code",
              "parallel": "parallelism / HPC", "layout": "data layout", "precision": "precision",
              "refactor": "architecture / refactor", "other": "other"}


def _js(value: Any) -> str:
    """*value* as the call writes it: compact JSON, its text as typed."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def offer(action_id: str, prompt: str, **args: Any) -> dict:
    """An action asking the model through *prompt*, *args* fixed by the server."""
    return {"id": action_id, "prompt": prompt, **({"args": args} if args else {})}


def parsed(value: Any, default: Any) -> Any:
    """A prompt argument as sent (MCP's are strings): JSON when it reads as JSON."""
    if not isinstance(value, str):
        return default if value is None else value
    try:
        return json.loads(value)
    except ValueError:
        return value or default


def profile_session(proxy: str = "") -> str:
    """Profile the session's code as it is now, of *proxy* when several are drawn."""
    named = f", proxy_name='{proxy}'" if proxy else ""
    return ("Profile the optimisation session's code as it stands now with "
            f"proxy_eval(op='profile'{named}, confirm=True), then tell me where its time goes.")


def merge_proxies(proxies: Any) -> str:
    """Merge the kept optimisations of *proxies* with git and measure the whole."""
    names = [str(p) for p in parsed(proxies, [])]
    quoted = ", ".join(f"'{n}'" for n in names)
    return ("Merge the kept optimisations of the proxies " + ", ".join(names) + " with git and measure the whole: "
            f"proxy_merge(op='plan', proxies=[{quoted}]), then follow the proxy-merge skill. The merge runs "
            "on a branch of its own in my workspace, which comes back to my branch once it is measured. Resolve the "
            "trivial conflicts, ask me about a choice of method.")


def _share(value: Any) -> str:
    """A share of the baseline's time, as the map writes it."""
    v = float(value)
    return (f"{v * 100:.0f}%" if v >= 0.0995 else f"{v * 100:.1f}%" if v >= 0.001
            else "<0.1%" if v > 0 else "–")


def _where(t: dict) -> str:
    if t.get("function"):
        return f"{t.get('file', '')}: {t['function']}" + (f" (line {t['line']})" if t.get("line") else "")
    if t.get("all"):
        return "the whole code"
    if t.get("file"):
        return str(t["file"])
    return f"module {t['module']}" if t.get("module") else f"component {t.get('component', '')}"


def open_request(token: str, mode: str, kind: str, targets: Any, idea: str, variants: Any = None,
                 source: str = "", constraints: str = "", findings: Any = None) -> str:
    """A request from the map's form: what to do, on what, and the call that records it
    first. A target may carry its ``share`` of the baseline's time; *findings* are what the
    map finds around a refactor's targets."""
    aimed = [t for t in parsed(targets, []) if isinstance(t, dict)]
    tried = [str(v) for v in parsed(variants, []) if str(v).strip()]
    found = [str(f) for f in parsed(findings, [])]
    idea, source, constraints = idea.strip(), (source or "").strip(), (constraints or "").strip()
    lines = [f"Request from the code map (token {token}): {'study' if mode == 'study' else 'try'} — "
             f"{KIND_WORDS.get(kind, kind)}.", "", "Targets:"]
    lines += [f"- {_where(t)}" + (f", {_share(t['share'])} of the baseline's time" if t.get("share") is not None else "")
              for t in aimed]
    lines += ["", f"Idea: {idea}"]
    if tried:
        lines += ["", "Variants, each measured from the same start:", *(f"{i}. {v}" for i, v in enumerate(tried, 1))]
    if kind == "refactor" and found:
        lines += ["", "What the map finds there:", *(f"- {f}" for f in found)]
    if kind == "external" and source:
        lines += ["", f"External code: {source} (anything to install or clone, ask me first)"]
    if constraints:
        lines += ["", f"Constraints: {constraints}"]
    recorded = [{k: v for k, v in t.items() if k != "share"} for t in aimed]
    args = ["op='open'", f"token={_js(token)}", f"mode={_js(mode)}", f"kind={_js(kind)}",
            f"targets={_js(recorded)}", f"idea={_js(idea)}",
            *([f"variants={_js(tried)}"] if tried else []),
            *([f"source={_js(source)}"] if kind == "external" and source else []),
            *([f"constraints={_js(constraints)}"] if constraints else [])]
    lines += ["", f"Record it first with proxy_request({', '.join(args)}), then follow the map-request skill."
              + (" Study only: change no file." if mode == "study" else "")]
    return "\n".join(lines)


def try_request(request_id: str) -> str:
    """Try a request the model studied, each variant from its start."""
    return (f"Try request {request_id} as proposed, following the map-request skill: each variant from its start "
            f"(proxy_eval(op='reset_to_request', request_id='{request_id}')), its runs tagged [{request_id}.k].")


def drop_request(request_id: str) -> str:
    """Drop a request, leaving the code as the session's best."""
    return (f"Drop request {request_id}: proxy_request(op='update', request_id='{request_id}', status='dropped', "
            "summary='dropped from the code map'). Leave the code as the session's best.")


PROMPTS = (profile_session, merge_proxies, open_request, try_request, drop_request)
