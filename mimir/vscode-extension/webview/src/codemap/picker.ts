// The bench picker in the map's header: one line per bench with a session (where it ran,
// how many runs, its gain so far, what a merge merges), grouped as running, merges and
// frozen; a click on a line shows one, ticks show several together (all of them, or a
// group's, at once), and the ticked ones can be merged. Below them, the user's other trees
// holding benches: a click moves the map to one, its code and its benches.

import { esc, pct } from "./format";
import type { Session } from "./session";

/** One bench as the server describes it for the picker. */
export interface BenchMeta {
  name: string; branch: string; metric: string; goal: string; steps: number;
  /** 1 − best/baseline whatever the goal: 0.2 is a fifth better. */
  gain: number | null;
  /** Why it was frozen (cleaned, rebaselined), empty while it runs. */
  frozen: string;
  merge: boolean; sources: string[];
}

/** Another tree the map can move to, as the server lists it: the workspace's (*here*) or
 *  one where benches live, with their names. */
export interface Tree { root: string; here: boolean; benches: string[] }

/** Whose steps the map shows: "" the latest session's, a bench's name, ALL for every
 *  bench, or the ticked ones joined by commas. */
export const ALL = "*";

/** A tree as the picker names it: its directory's name. */
export function treeName(root: string): string {
  return root.replace(/\/+$/, "").split("/").pop() || root;
}

/** The benches a pick ticks together; none for one bench or every bench. */
export function ticked(pick: string): string[] {
  return pick.includes(",") ? pick.split(",").filter(Boolean) : [];
}

/** What a merge bench merges: "pa + pb". */
export function mergeOf(m: BenchMeta | undefined): string {
  return m?.merge && m.sources.length ? m.sources.join(" + ") : "";
}

/** What the picker's button says for *pick*: a merge says what it merges. */
export function pickLabel(pick: string, latest: string, meta: BenchMeta[] = []): string {
  if (pick === ALL) return "Every bench";
  const t = ticked(pick);
  if (t.length) return t.length > 3 ? t.length + " benches" : t.join(" + ");
  const name = pick || latest || "latest session";
  const of = mergeOf(meta.find((m) => m.name === name));
  return of ? name + " · merge of " + of : name;
}

/** A gain as the picker shows it: "20% better", "3% worse". */
export function gainText(g: number | null): string {
  if (g === null || !isFinite(g)) return "";
  return g > 0 ? pct(g) + " better" : g < 0 ? pct(g) + " worse" : "even";
}

/** A checkbox that ticks every bench of *names* at once: ticked when all are, half when some are. */
function tickAll(names: string[], ticks: Set<string>, attr: string, label: string): string {
  const n = names.filter((x) => ticks.has(x)).length;
  return '<input type="checkbox" ' + attr + (n && n === names.length ? " checked" : "")
    + (n && n < names.length ? " data-some" : "") + ' aria-label="' + esc(label) + '">';
}

function row(m: BenchMeta, pick: string, ticks: Set<string>, latest: string): string {
  const value = m.name === latest ? "" : m.name;
  const cur = pick === value;
  const badges = (m.merge ? '<span class="badge merge" title="Merges ' + esc(m.sources.join(", ")) + '">merge</span>' : "")
    + (m.frozen ? '<span class="badge">' + esc(m.frozen) + "</span>" : "");
  const g = m.gain;
  return '<div class="pick-row' + (cur ? " is-cur" : "") + '">'
    + '<input type="checkbox" data-tick="' + esc(m.name) + '"' + (ticks.has(m.name) ? " checked" : "")
    + ' aria-label="Show ' + esc(m.name) + ' with the others ticked">'
    + '<button class="pick-name" data-pick="' + esc(value) + '" aria-current="' + cur + '" title="Show '
    + esc(m.name) + "'s steps alone" + '">' + esc(m.name) + "</button>"
    + badges
    + (mergeOf(m) ? '<span class="pick-src" title="Merges ' + esc(m.sources.join(", ")) + '">of ' + esc(mergeOf(m)) + "</span>" : "")
    + (m.branch ? '<span class="pick-branch" title="Branch">' + esc(m.branch) + "</span>" : "")
    + '<span class="pick-steps">' + m.steps + (m.steps === 1 ? " trial" : " trials") + "</span>"
    + '<span class="pick-gain' + (g === null ? "" : g > 0 ? " good" : g < 0 ? " bad" : "") + '" title="Best against its baseline, '
    + esc(m.metric) + '">' + esc(gainText(g) || "–") + "</span></div>";
}

/** A line of the other trees: a click moves the map there ("" for the workspace). */
function treeRow(t: Tree): string {
  const n = t.benches.length;
  return '<div class="pick-row">'
    + '<button class="pick-name" data-root="' + esc(t.here ? "" : t.root) + '" title="Map ' + esc(t.root)
    + (n ? " and its benches" : "") + '">' + esc(t.here ? "this workspace" : treeName(t.root)) + "</button>"
    + '<span class="pick-branch" title="' + esc(t.root) + '">' + esc(t.root) + "</span>"
    + '<span class="pick-steps">' + (n ? n + (n === 1 ? " bench" : " benches") : "no bench") + "</span></div>";
}

/** The picker's groups, in the order it lists them. */
function groups(meta: BenchMeta[]): [string, BenchMeta[]][] {
  return [
    ["Running", meta.filter((m) => !m.frozen && !m.merge)],
    ["Merges", meta.filter((m) => !m.frozen && m.merge)],
    ["Frozen", meta.filter((m) => m.frozen)],
  ];
}

/** The picker: its button and, when *open*, the list, whose Merge button takes the ticks:
 *  what cannot be merged is the agent's to say; then the other *trees* the map can move
 *  to from *root* ("" the workspace). */
export function pickerHtml(meta: BenchMeta[], pick: string, latest: string, open: boolean, ticks: Set<string>,
                           root = "", trees: Tree[] = []): string {
  const n = ticks.size;
  const list = groups(meta).filter(([, ms]) => ms.length).map(([title, ms]) =>
    '<label class="pick-group">' + tickAll(ms.map((m) => m.name), ticks, 'data-tick-group="' + esc(title) + '"', "Tick every " + title.toLowerCase() + " bench")
    + esc(title) + "</label>" + ms.map((m) => row(m, pick, ticks, latest)).join("")).join("");
  const label = (meta.length ? pickLabel(pick, latest, meta) : "no bench") + (root ? " · " + treeName(root) : "");
  const several = meta.length > 1;
  return '<button class="pick-btn" aria-haspopup="true" aria-expanded="' + open + '" title="Whose trials the map shows'
    + (root ? ", in " + esc(root) : "") + '">'
    + '<span class="pick-label" title="' + esc(label) + '">' + esc(label) + '</span><span class="caret">▾</span></button>'
    + '<div class="pick-panel" role="group" aria-label="Benches"' + (open ? "" : " hidden") + ">"
    + (several ? '<div class="pick-row pick-every' + (pick === ALL ? " is-cur" : "") + '">'
      + tickAll(meta.map((m) => m.name), ticks, "data-tick-all", "Tick every bench")
      + '<button class="pick-name pick-all" data-pick="' + ALL + '">Every bench, together'
      + '<span class="hint">each against its own baseline; tick to merge them</span></button></div>' : "")
    + list
    + (several ? '<div class="pick-foot"><span class="hint">' + (ticks.size > 1 ? ticks.size + " ticked, drawn together" : "Tick two or more to draw them together")
      + '</span><button class="open" data-merge' + (n > 1 ? "" : " disabled")
      + ' title="' + (n > 1 ? "Ask the agent to merge their kept edits into the bench they were forked from, each one measured" : "Tick two benches or more to merge them")
      + '">Merge' + (n > 1 ? " " + n : "")
      + "</button></div>" : "")
    + (trees.length ? '<div class="pick-group">Other trees</div>' + trees.map(treeRow).join("") : "")
    + "</div>";
}

/** What the picker reads of an answer. */
export type Answer = Pick<Session, "bench" | "latest" | "combined" | "selected" | "benches" | "benches_meta"
  | "root" | "here" | "trees">;

/** The tree an answer draws, written as the picker keeps it: "" for the workspace's. */
export function rootOf(s: Partial<Answer> | undefined): string {
  return s?.here === false ? s.root ?? "" : "";
}

/** Whose steps an answer holds, written as a pick writes it. */
export function picked(s: Partial<Answer> | undefined): string {
  if (s?.selected && s.selected.length > 1) return s.selected.join(",");
  if (s?.combined) return ALL;
  return !s?.bench || s.bench === s.latest ? "" : s.bench;
}

/** *p* as the server can answer it, offering *benches*: the latest bench named is the
 *  empty pick, a bench it no longer has is dropped. */
export function reachable(p: string, benches: string[], latest: string): string {
  if (p === ALL) return benches.length > 1 ? ALL : "";
  const t = ticked(p);
  if (t.length) {
    const there = t.filter((x) => benches.includes(x));
    return there.length > 1 ? there.join(",") : reachable(there[0] ?? "", benches, latest);
  }
  return p && p !== latest && benches.includes(p) ? p : "";
}

/** What the tab is told when the pick moves (to ask the server for it) or Merge is pressed. */
export interface PickerHost { choose(): void; merge(benches: string[]): void }

/** A tree and a pick in it, as one value to compare. */
const at = (root: string, pick: string) => root + "\n" + pick;

/** The picker in the map's header: the tree the map draws ("" the workspace), the pick,
 *  the benches and other trees offered, the list open or not and the benches ticked in it
 *  (two or more are the pick). */
export class Picker {
  private el: HTMLElement | null = null;
  private open = false;
  private ticks: Set<string>;
  private benches: string[] = [];
  private meta: BenchMeta[] = [];
  private trees: Tree[] = [];
  private latest = "";
  /** The tree and pick last asked again for an answer that did not hold them, until one does. */
  private reasked: string | null = null;

  constructor(public pick: string, private host: PickerHost, public root = "") {
    this.ticks = new Set(ticked(pick));
  }

  /** What to ask the server for the pick's steps, in the tree drawn. */
  query(): { benches?: string[]; combined?: boolean; bench?: string; root?: string } {
    const t = ticked(this.pick);
    const where = this.root ? { root: this.root } : {};
    return { ...where, ...(t.length ? { benches: t } : this.pick === ALL ? { combined: true } : this.pick ? { bench: this.pick } : {}) };
  }

  /** Takes an answer: "again" when it holds another tree or other steps than the ones
   *  picked (the drawer opens the workspace's latest session) and they are to be asked
   *  again, once; "moved" when the pick follows what it holds. */
  answer(s: Partial<Answer> | undefined): "again" | "moved" | "same" {
    this.benches = s?.benches ?? [];
    this.meta = s?.benches_meta ?? [];
    this.trees = s?.trees ?? [];
    this.latest = s?.latest ?? "";
    const there = rootOf(s);
    // The benches an answer offers are its tree's: a pick is checked against them in that tree only.
    const wanted = there === this.root ? reachable(this.pick, this.benches, this.latest) : this.pick;
    const want = at(this.root, wanted), got = at(there, picked(s));
    // Once: an answer that still differs is what the server can give, and is drawn.
    if (want !== got && this.reasked !== want) { this.pick = wanted; this.reasked = want; return "again"; }
    this.reasked = null;
    const moved = at(this.root, this.pick) !== got;
    if (there !== this.root) this.ticks = new Set();
    this.root = there;
    this.pick = picked(s);
    // The ticks follow the pick the answer holds (a single tick is that bench alone), and
    // only name benches it still offers.
    if (ticked(got).length) this.ticks = new Set(ticked(got));
    else if (this.ticks.size > 1) this.ticks = new Set();
    this.ticks = new Set([...this.ticks].filter((t) => this.benches.includes(t)));
    return moved ? "moved" : "same";
  }

  mount(el: HTMLElement): void {
    this.el = el;
    el.addEventListener("click", (e) => this.onClick(e));
    el.addEventListener("change", (e) => this.onTick(e));
    el.addEventListener("keydown", (e) => this.onKey(e));
    // A click anywhere else closes the list.
    document.addEventListener("click", (e) => {
      if (this.open && !el.contains(e.target as Node | null)) this.close();
    });
  }

  /** Move the map to another tree ("" the workspace), on its latest session. */
  leave(root: string): void {
    this.root = root;
    this.pick = "";
    this.ticks = new Set();
    this.open = false;
  }

  render(): void {
    const el = this.el;
    if (!el) return;
    el.hidden = this.benches.length < 2 && !this.trees.length;
    if (el.hidden) { this.open = false; return; }
    // Rebuilt with each answer: the focus goes back to the control that had it.
    const had = document.activeElement instanceof HTMLElement && el.contains(document.activeElement) ? document.activeElement : null;
    const again = had?.dataset.tick !== undefined ? '[data-tick="' + CSS.escape(had.dataset.tick) + '"]'
      : had?.dataset.tickGroup !== undefined ? '[data-tick-group="' + CSS.escape(had.dataset.tickGroup) + '"]'
      : had?.hasAttribute("data-tick-all") ? "[data-tick-all]"
      : had?.dataset.pick !== undefined ? '[data-pick="' + had.dataset.pick + '"]'
      : had?.dataset.root !== undefined ? '[data-root="' + CSS.escape(had.dataset.root) + '"]' : had ? ".pick-btn" : "";
    // The list stays where it was scrolled: a tick must not move the line under the cursor.
    const top = el.querySelector(".pick-panel")?.scrollTop ?? 0;
    el.innerHTML = pickerHtml(this.meta, reachable(this.pick, this.benches, this.latest), this.latest, this.open, this.ticks,
      this.root, this.trees);
    el.querySelectorAll<HTMLInputElement>("[data-some]").forEach((b) => { b.indeterminate = true; });
    const panel = el.querySelector(".pick-panel");
    if (panel) panel.scrollTop = top;
    if (again) el.querySelector<HTMLElement>(again)?.focus({ preventScroll: true });
  }

  private close(): void {
    this.open = false;
    this.render();
  }

  /** Show *p*'s steps, the list closed or not. */
  private choose(p: string, close: boolean): void {
    this.pick = p;
    if (close) this.open = false;
    this.host.choose();
  }

  private onClick(e: Event): void {
    // The list is rebuilt under the click: the document's "click outside" must not see it.
    e.stopPropagation();
    const t = e.target as HTMLElement;
    if (t.closest(".pick-btn")) {
      this.open = !this.open;
      this.render();
      if (this.open) this.el?.querySelector<HTMLElement>(".pick-panel button, .pick-panel input")?.focus();
      return;
    }
    // Another tree's line moves the map there.
    const tree = t.closest<HTMLElement>("[data-root]")
      ?? t.closest(".pick-row")?.querySelector<HTMLElement>("[data-root]");
    if (tree) { this.leave(tree.dataset.root ?? ""); this.host.choose(); return; }
    // A bench's line picks it wherever it is clicked, but on its tick.
    const name = t.closest<HTMLElement>("[data-pick]")
      ?? (t.closest("input") ? null : t.closest(".pick-row")?.querySelector<HTMLElement>("[data-pick]"));
    if (name) { this.ticks = new Set(); this.choose(name.dataset.pick ?? "", true); return; }
    if (t.closest("[data-merge]")) {
      const names = [...this.ticks];
      if (names.length < 2) return;
      this.close();
      this.host.merge(names);
    }
  }

  private onTick(e: Event): void {
    const box = e.target as HTMLInputElement;
    const names = box.dataset.tick !== undefined ? [box.dataset.tick]
      : box.hasAttribute("data-tick-all") ? this.meta.map((m) => m.name)
      : box.dataset.tickGroup !== undefined ? this.groupOf(box.dataset.tickGroup) : null;
    if (!names) return;
    for (const name of names) if (box.checked) this.ticks.add(name); else this.ticks.delete(name);
    // Two or more are drawn together; one alone is that bench's steps.
    const t = [...this.ticks];
    if (t.length > 1) this.choose(t.join(","), false);
    else if (t.length === 1) this.choose(t[0] === this.latest ? "" : t[0], false);
    // Every tick taken off at once: back to the latest session.
    else if (ticked(this.pick).length) this.choose("", false);
    // At once, without waiting for the answer: the button and the Merge count follow the ticks.
    this.render();
  }

  /** The benches of the group *title* lists. */
  private groupOf(title: string): string[] {
    return groups(this.meta).find(([t]) => t === title)?.[1].map((m) => m.name) ?? [];
  }

  /** Escape closes the list, the arrows move between its lines. */
  private onKey(e: KeyboardEvent): void {
    if (e.key === "Escape" && this.open) {
      e.stopPropagation();
      this.close();
      this.el?.querySelector<HTMLElement>(".pick-btn")?.focus();
      return;
    }
    if (!this.open || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
    e.preventDefault();
    const lines = Array.from(this.el?.querySelectorAll<HTMLElement>(".pick-name, [data-merge]:not([disabled])") ?? []);
    // From a tick, the line it is on.
    const focused = document.activeElement as HTMLElement | null;
    const here = focused?.closest(".pick-row")?.querySelector<HTMLElement>(".pick-name") ?? focused;
    const at = here ? lines.indexOf(here) : -1;
    lines[(at + (e.key === "ArrowDown" ? 1 : lines.length - 1)) % lines.length]?.focus();
  }
}
