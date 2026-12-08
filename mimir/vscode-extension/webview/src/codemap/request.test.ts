import { describe, expect, it } from "vitest";
import { axisTag, newDraft, ready, requestArgs, targetLabel, tiersOf, toggleComponents, touches, variantRows, withTarget, type Request } from "./request";
import { formHtml, requestDetail, requestsSection, tierButtons } from "./requestView";

const draft = () => ({
  ...newDraft([{ file: "pkg/solver.py", function: "relax", line: 12 }], "tok123"),
  mode: "try" as const, idea: "multigrid instead of Jacobi", variants: "V-cycle\n\n W-cycle ",
});

describe("what the request asks", () => {
  it("sends the draft as the server's args, each target with its share", () => {
    expect(requestArgs(draft(), () => 0.3)).toEqual({
      token: "tok123", mode: "try", kind: "method", idea: "multigrid instead of Jacobi",
      targets: [{ file: "pkg/solver.py", function: "relax", line: 12, share: 0.3 }],
      variants: ["V-cycle", "W-cycle"],
    });
  });

  it("gives the source only for external code, and the findings only for a refactor", () => {
    const ext = { ...draft(), kind: "external", source: " petsc4py " };
    expect(requestArgs(ext).source).toBe("petsc4py");
    expect(requestArgs({ ...draft(), source: "petsc4py" })).not.toHaveProperty("source");
    const r = { ...draft(), kind: "refactor", targets: [{ all: true }] };
    expect(requestArgs(r, () => null, ["module cycle: a → b → a"]).findings).toEqual(["module cycle: a → b → a"]);
    expect(requestArgs(draft(), () => null, ["module cycle: a → b → a"])).not.toHaveProperty("findings");
  });

  it("is ready with an idea and a target, and adds a target once", () => {
    expect(ready(draft())).toBe(true);
    expect(ready({ ...draft(), targets: [] })).toBe(false);
    const t = { module: "pkg/mesh" };
    expect(withTarget(withTarget([], t), { module: "pkg/mesh" })).toHaveLength(1);
    expect(targetLabel(t)).toBe("module pkg/mesh");
  });
});

const request: Request = {
  id: "R3", mode: "try", kind: "method", status: "trying", idea: "solvers",
  targets: [{ file: "pkg/solver.py", function: "relax" }, { component: "mesh" }],
  variants: ["CG", "BiCGStab", "GMRES"], metric: "time_s", start_value: 10,
  steps: [
    { run_id: "r1", variant: 1, axis: "[R3.1] CG", verdict: "accept", value: 8, delta: -0.2 },
    { run_id: "r2", variant: 2, axis: "[R3.2] BiCGStab", verdict: "reject", value: 9, delta: -0.1 },
    { run_id: "r5", variant: null, axis: "[R3] tweak", verdict: "reject", value: 11, delta: 0.1 },
  ],
};

describe("a recorded request", () => {
  it("reads its axis tag", () => {
    expect(axisTag("[R3.2] BiCGStab")).toEqual({ id: "R3", variant: 2 });
    expect(axisTag("[R12] x")).toEqual({ id: "R12", variant: null });
    expect(axisTag("tiling")).toBeNull();
  });

  it("lines its variants up with their runs, then the runs that named none", () => {
    expect(variantRows(request).map((r) => [r.label, r.step?.run_id ?? null])).toEqual([
      ["1. CG", "r1"], ["2. BiCGStab", "r2"], ["3. GMRES", null], ["tweak", "r5"],
    ]);
  });

  it("is drawn on the modules it targets", () => {
    expect(touches(request, "pkg/solver", "pkg", new Set(["pkg/solver.py"]))).toBe(true);
    expect(touches(request, "mesh/io", "mesh", new Set(["mesh/io.py"]))).toBe(true);
    expect(touches(request, "pkg/other", "pkg", new Set(["pkg/other.py"]))).toBe(false);
  });

  it("shows its variants against the start, a click on one selecting its step", () => {
    const html = requestDetail(request, (t) => targetLabel(t), (id) => (id === "r1" ? 4 : null));
    expect(html).toContain("Variants against the start (time_s 10)");
    expect(html).toContain('<tr data-step-n="4" tabindex="0"><td>1. CG</td><td><span class="is-ok">✓ kept</span></td><td>−20%</td></tr>');
    expect(html).toContain("<td>3. GMRES</td><td><span class=\"empty\">not run</span>");
    expect(html).not.toContain("data-ask=");
  });

  it("offers what the server offers of it, and only that", () => {
    const drop = { id: "drop", prompt: "drop_request", args: { request_id: "R3" } };
    const html = requestDetail({ ...request, actions: [drop] }, (t) => targetLabel(t), () => null);
    expect(html).toContain(">Drop</button>");
    expect(html).not.toContain("Try it");
    expect(html).toContain("&quot;prompt&quot;:&quot;drop_request&quot;");
  });

  it("points to the chat for what the agent found, rather than repeating it", () => {
    const study: Request = { ...request, mode: "study", status: "proposed", token: "tok9", session: "s-42",
      summary: "a long analysis", conclusion: "an outcome", steps: [] };
    const html = requestDetail(study, (t) => targetLabel(t), () => null);
    expect(html).toContain('data-reveal="tok9" data-session="s-42">See the study in the chat</button>');
    expect(html).not.toContain("a long analysis");
    expect(html).not.toContain("an outcome");
  });

  it("lists the ones sent before the recorded ones", () => {
    const html = requestsSection([request], [{ token: "t", idea: "fft", mode: "study", targets: [] }]);
    expect(html.indexOf("fft")).toBeLessThan(html.indexOf("R3"));
    expect(html).toContain('st-sent');
  });
});

describe("the form", () => {
  it("asks for a source only for external code, and can be sent once ready", () => {
    expect(formHtml(draft(), "", [])).not.toContain("rq-source");
    expect(formHtml({ ...draft(), kind: "external" }, "", [])).toContain("rq-source");
    expect(formHtml(draft(), "", [])).toContain("<button class=\"open\" data-send>");
    // Nothing to send through while the server offers no request.
    expect(formHtml(draft(), "", [], false)).toContain("data-send disabled title=");
    expect(formHtml({ ...draft(), idea: "" }, "", [])).toContain("data-send disabled");
  });
});

describe("whole tiers in the targets", () => {
  const comps = [{ id: "low", tier: 0 }, { id: "app", tier: 2 }, { id: "ui", tier: 2 }];

  it("lists the components by tier, highest first, tier 0 included", () => {
    expect(tiersOf(comps)).toEqual([[2, ["app", "ui"]], [0, ["low"]]]);
  });

  it("adds a tier's components once, keeps the other targets, and takes them off again", () => {
    const start = [{ file: "a.py" }, { component: "app" }];
    const all = toggleComponents(start, ["app", "ui"]);
    expect(all).toEqual([{ file: "a.py" }, { component: "app" }, { component: "ui" }]);
    expect(toggleComponents(all, ["app", "ui"])).toEqual([{ file: "a.py" }]);
  });

  it("shows a button per tier, pressed when all its components are targets; none for one tier", () => {
    const html = tierButtons(tiersOf(comps), [{ component: "low" }]);
    expect(html).toContain('data-tier="2" aria-pressed="false" title="app, ui">Tier 2 · 2');
    expect(html).toContain('data-tier="0" aria-pressed="true"');
    expect(tierButtons(tiersOf(comps.slice(1)), [])).toBe("");
  });
});
