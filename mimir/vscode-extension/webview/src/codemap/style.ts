// The code map's look. The MIMIR skin is black, each part keyed to a colour of the logo's
// ribbon (cyan, blue, violet, crimson, coral); the light skin is its daylight twin. Both use
// the editor's fonts. One hue per kind of edge, so no two are told apart by a dash alone.
// Motion is short and eased, and stops for whoever asks for reduced motion.

export const STYLE = `
:root {
  --c-cyan: #33d6f2; --c-blue: #3d7bf0; --c-violet: #a565d6; --c-crimson: #e8364f; --c-coral: #f2663a;
  --page: #000000; --bg: #070708; --side: #0b0b0d;
  --surface-1: #111114; --surface-2: #17171b; --hover: #1d1d22;
  --fg: #ececef; --fg-dim: #8b8b95;
  --border: #26262c; --border-soft: #19191d;
  --accent: #4a8bff; --accent-fg: #ffffff; --focus: var(--c-cyan);
  --warn: #e3b341;
  --edge: #8b8b95; --e-break: #ff5a5f; --e-cycle: #b884e0;
  --e-binding: var(--c-cyan); --e-added: #3fd07a; --ok: #3fd07a;
  --time: var(--c-coral); --gpu: #4c9aff; --mem: #2fbfa0; --pill-fg: #0a0a0a; --track: #222228;
  --band-bar: var(--c-violet);
  --mimir-gradient: linear-gradient(90deg, #33d6f2, #1a5fd8 30%, #7a2c9e 52%, #d8203c 72%, #f2663a);
  --r-sm: 6px; --r-md: 10px; --r-lg: 14px; --r-pill: 999px;
  --ease: cubic-bezier(.2, .8, .2, 1);
  --t-fast: .14s; --t-med: .24s; --t-slow: .42s;
  --shadow: 0 12px 32px rgba(0, 0, 0, .55), 0 2px 6px rgba(0, 0, 0, .4);
  --font: var(--vscode-font-family, -apple-system, BlinkMacSystemFont, "Segoe WPC", "Segoe UI", "Ubuntu", "Droid Sans", sans-serif);
  --mono: var(--vscode-editor-font-family, "Droid Sans Mono", "Cascadia Code", monospace);
  color-scheme: dark;
}
:root[data-skin="light"] {
  --c-cyan: #0598bc; --c-blue: #1a5fd8; --c-violet: #8250df; --c-crimson: #cf222e; --c-coral: #e0531f;
  --page: #f4f4f6; --bg: #ffffff; --side: #fbfbfc;
  --surface-1: #ffffff; --surface-2: #f1f1f4; --hover: #eeeef2;
  --fg: #1f1f24; --fg-dim: #6a6a75; --border: #dcdce2; --border-soft: #e9e9ee;
  --accent: #1a5fd8; --accent-fg: #ffffff; --focus: #1a5fd8; --warn: #9a6700;
  --edge: #8c8c96; --e-break: #cf222e; --e-cycle: #8250df; --e-binding: #0598bc; --band-bar: #8250df;
  --e-added: #1a7f37; --ok: #1a7f37; --time: #e0531f; --gpu: #0969da; --mem: #0f8a74; --pill-fg: #ffffff; --track: #e6e6ec;
  --shadow: 0 12px 32px rgba(20, 20, 40, .14), 0 2px 6px rgba(20, 20, 40, .08);
  color-scheme: light;
}
* { box-sizing: border-box; }
html { background: var(--page); }
body { margin: 0; background: var(--page); color: var(--fg); font: 13px/1.5 var(--font);
  transition: background var(--t-med) var(--ease), color var(--t-med) var(--ease); }
::selection { background: color-mix(in srgb, var(--accent) 35%, transparent); }
* { scrollbar-width: thin; scrollbar-color: var(--border) transparent; }
::-webkit-scrollbar { width: 10px; height: 10px; }
::-webkit-scrollbar-thumb { background: var(--border); border-radius: var(--r-pill); border: 3px solid transparent; background-clip: padding-box; }
::-webkit-scrollbar-thumb:hover { background-color: var(--fg-dim); }
::-webkit-scrollbar-track, ::-webkit-scrollbar-corner { background: transparent; }
#root { padding: 0 18px 28px; display: grid; gap: 16px; }
#root > * { min-width: 0; }

/* The header stays in view, over the page it scrolls; the ribbon underlines it. */
header { position: sticky; top: 0; z-index: 10; display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px;
  margin: 0 -18px; padding: 12px 18px 13px;
  background: color-mix(in srgb, var(--page) 82%, transparent); backdrop-filter: blur(14px) saturate(1.3); }
h1 { font-size: 12px; font-weight: 650; letter-spacing: .08em; text-transform: uppercase; margin: 0;
  display: inline-flex; align-items: center; gap: 8px; }
h1::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--mimir-gradient); }
.meta { font: 11.5px var(--mono); color: var(--fg-dim); }
.push { margin-left: auto; }
.ribbon { position: absolute; left: 0; right: 0; bottom: 0; height: 1px; background: var(--mimir-gradient); opacity: .55; }

button { transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
  border-color var(--t-fast) var(--ease), opacity var(--t-fast) var(--ease), transform var(--t-fast) var(--ease); }
.seg { display: inline-flex; gap: 2px; padding: 2px; border: 1px solid var(--border-soft); border-radius: var(--r-pill); background: var(--surface-1); }
.seg button { font: 12px var(--font); padding: 3px 11px; border: 0; border-radius: var(--r-pill); background: transparent; color: var(--fg-dim); cursor: pointer; }
.seg button:hover { color: var(--fg); }
.seg button[aria-pressed="true"] { background: var(--surface-2); color: var(--fg); box-shadow: inset 0 0 0 1px var(--border); }
.toggle { font: 12px var(--font); padding: 4px 12px; border: 1px solid var(--border); border-radius: var(--r-pill);
  background: transparent; color: var(--fg-dim); cursor: pointer; }
.toggle:hover { color: var(--fg); border-color: color-mix(in srgb, var(--fg-dim) 60%, var(--border)); }
.toggle[aria-pressed="true"] { background: color-mix(in srgb, var(--accent) 16%, transparent); color: var(--fg);
  border-color: color-mix(in srgb, var(--accent) 70%, transparent); }
.icon { display: inline-grid; place-items: center; width: 28px; height: 28px; border: 1px solid var(--border); border-radius: 50%;
  background: transparent; color: var(--fg-dim); font-size: 14px; cursor: pointer; padding: 0; }
.icon:hover { color: var(--fg); background: var(--surface-1); }
.icon.is-busy { animation: spin 0.9s linear infinite; color: var(--c-cyan); border-color: color-mix(in srgb, var(--c-cyan) 50%, transparent); cursor: progress; }
@keyframes spin { to { transform: rotate(360deg); } }
.status.is-warn { color: var(--warn); }
.status.flash { animation: status-in 1.6s ease-out; }
@keyframes status-in { 0% { color: var(--c-cyan); } 100% { color: var(--fg-dim); } }
button:focus-visible, [tabindex]:focus-visible { outline: 1.5px solid var(--focus); outline-offset: 2px; }
button:active:not([disabled]) { transform: scale(.97); }
.m:focus, .m:focus-visible { outline: none; }
.m:focus-visible rect.box { stroke: var(--focus); stroke-width: 2; }

/* The map and the pane beside it. */
.tab { display: grid; grid-template-columns: minmax(0, 1fr) clamp(290px, 27vw, 380px); background: var(--bg);
  border: 1px solid var(--border-soft); border-radius: var(--r-lg); min-width: 0; overflow: clip; }
@media (max-width: 820px) { .tab { grid-template-columns: minmax(0, 1fr); } .tab-map { border-right: 0; border-bottom: 1px solid var(--border-soft); } }
.tab-map { padding: 16px; min-width: 0; border-right: 1px solid var(--border-soft); user-select: none; }
.tab-side { padding: 14px; display: grid; gap: 12px; align-content: start; min-width: 0; background: var(--side); }
/* The pane rises in when it turns to something else, not when the same thing is drawn again. */
.tab-side.is-turned > * { animation: rise var(--t-med) var(--ease) both; }
@keyframes rise { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: none; } }
.lmap { overflow-x: auto; }
.lmap svg { display: block; overflow: visible; }
.lmap svg.is-fresh { animation: fade-in var(--t-slow) var(--ease) both; }
@keyframes fade-in { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }

/* A band per component, keyed to its tier's colour of the ribbon (--band). */
.band-bg { fill: color-mix(in srgb, var(--band, var(--band-bar)) 4%, var(--side)); stroke: color-mix(in srgb, var(--band, var(--band-bar)) 14%, transparent);
  stroke-width: 1; cursor: pointer; transition: fill var(--t-med) var(--ease), stroke var(--t-med) var(--ease); }
.band-bg:hover { fill: color-mix(in srgb, var(--band, var(--band-bar)) 7%, var(--side)); }
.band-bg.is-sel { stroke: var(--band, var(--accent)); stroke-width: 1.5; fill: color-mix(in srgb, var(--band, var(--band-bar)) 9%, var(--side)); }
.band-name { font: 650 11px var(--font); letter-spacing: .07em; text-transform: uppercase; fill: var(--fg); pointer-events: none; }
.band-sub { font: 10.5px var(--font); fill: var(--fg-dim); }
.band-bar { fill: var(--band, var(--band-bar)); }
.m { transition: opacity var(--t-med) var(--ease); }
.m rect.box { fill: var(--surface-1); stroke: var(--border); cursor: pointer;
  transition: fill var(--t-fast) var(--ease), stroke var(--t-fast) var(--ease), stroke-width var(--t-fast) var(--ease); }
.m:hover rect.box { fill: var(--surface-2); stroke: color-mix(in srgb, var(--accent) 70%, var(--border)); }
.m.is-sel rect.box { fill: color-mix(in srgb, var(--accent) 9%, var(--surface-1)); stroke: var(--accent); stroke-width: 1.5; }
.m.is-dim { opacity: .28; }
.m text { pointer-events: none; }
.m .mname { font: 11.5px var(--mono); fill: var(--fg); }
.m .msub { font: 10.5px var(--font); fill: var(--fg-dim); }
.dot-cycle { fill: var(--e-cycle); }
.dot-break { fill: var(--e-break); }
.edge { fill: none; stroke: var(--edge); stroke-opacity: .22; stroke-linecap: round;
  transition: stroke-opacity var(--t-med) var(--ease), stroke var(--t-med) var(--ease); }
.edge.is-deferred { stroke-opacity: .1; }
.edge.is-binding { stroke: var(--e-binding); stroke-opacity: .8; }
.edge.is-binding.is-byname { stroke-opacity: .38; }
.edge.is-break { stroke: var(--e-break); stroke-opacity: 1; }
.edge.is-cycle { stroke: var(--e-cycle); stroke-opacity: .9; }
/* A lit edge flows from the module that depends to the one it depends on. */
.edge.is-hot { stroke: var(--fg); stroke-opacity: .95; }
.edge.is-hot:not(.is-removed) { stroke-dasharray: 7 5; animation: flow .9s linear infinite; }
.edge.is-binding.is-hot { stroke: var(--e-binding); stroke-width: 2.5; }
.edge.is-faded { stroke-opacity: .035; }
@keyframes flow { to { stroke-dashoffset: -24; } }
.xmark { fill: var(--e-break); font: 700 12px var(--font); }
.legend { display: flex; flex-wrap: wrap; gap: 6px 16px; margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--border-soft);
  font-size: 11.5px; color: var(--fg-dim); align-items: center; }
.sw { display: inline-block; width: 16px; border-top: 2px solid; border-radius: 2px; vertical-align: middle; margin-right: 6px; }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; vertical-align: middle; }

/* Cards in the pane, each titled by a dot of its part's colour. */
.section { background: var(--surface-1); border: 1px solid var(--border-soft); border-radius: var(--r-md); padding: 12px 13px 10px; min-width: 0;
  transition: border-color var(--t-med) var(--ease); }
.section:hover { border-color: var(--border); }
.title { display: flex; align-items: center; gap: 8px; font-size: 11px; font-weight: 650; letter-spacing: .07em; text-transform: uppercase; margin-bottom: 9px; }
.title::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--band-bar); flex-shrink: 0; }
.section.sel .title::before { background: var(--c-cyan); }
.section.flags .title::before { background: var(--c-crimson); }
.section.bind .title::before { background: var(--e-binding); }
.line { display: flex; justify-content: space-between; gap: 10px; font-size: 12.5px; padding: 3px 0; }
.line > span:first-child { color: var(--fg-dim); max-width: 55%; }
.line > span:last-child { text-align: right; font-variant-numeric: tabular-nums; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.is-warn { color: var(--warn); } .is-cycle { color: var(--e-cycle); }
.path { font: 11.5px var(--mono); color: var(--fg-dim); word-break: break-all; margin-bottom: 6px; }
.list { display: grid; gap: 1px; max-height: 220px; overflow: auto; }
.row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px; align-items: center;
  font: 11.5px var(--mono); padding: 2px 6px; margin: 0 -4px; border-radius: var(--r-sm); transition: background var(--t-fast) var(--ease); }
.row:hover { background: var(--hover); }
.row > span { color: var(--fg-dim); }
.row .go { all: unset; cursor: pointer; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--fg);
  display: flex; gap: 6px; min-width: 0; transition: color var(--t-fast) var(--ease); }
.row .nm { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row .sub { flex: 0 1 auto; max-width: 45%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--fg-dim); }
.row .go:hover { color: var(--accent); }
.cap { font-size: 10.5px; font-weight: 650; letter-spacing: .07em; text-transform: uppercase; color: var(--fg-dim); margin: 10px 0 4px; }
.flag { font-size: 12px; padding: 6px 8px; border-left: 2px solid; margin-top: 6px; border-radius: 0 var(--r-sm) var(--r-sm) 0; background: var(--bg); }
.flag.danger { border-color: var(--e-break); background: color-mix(in srgb, var(--e-break) 7%, var(--bg)); }
.flag.cycle { border-color: var(--e-cycle); background: color-mix(in srgb, var(--e-cycle) 7%, var(--bg)); }
.empty { font-size: 12px; color: var(--fg-dim); }
.back, .link { all: unset; cursor: pointer; font-size: 12px; color: var(--accent); transition: opacity var(--t-fast) var(--ease); }
.back { display: inline-flex; padding: 2px 0; }
.back:hover, .link:hover { opacity: .8; }
.open { margin-top: 10px; font: 500 12px var(--font); padding: 5px 13px; background: var(--accent); color: var(--accent-fg);
  border: 1px solid transparent; border-radius: var(--r-pill); cursor: pointer; }
.open:hover:not([disabled]) { background: color-mix(in srgb, var(--accent) 85%, var(--fg)); }

/* The session: the best value as it went, one stop per step. */
.session { background: var(--bg); border: 1px solid var(--border-soft); border-radius: var(--r-lg); padding: 14px 16px 14px; display: grid; gap: 10px; min-width: 0;
  animation: rise var(--t-med) var(--ease) both; }
.session[hidden] { display: none; }
.session-head { display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: center; }
.session-head .title { margin: 0; }
.merge-go { margin: 0 0 0 auto; }
.merge .sum .warn { color: var(--time); }
.session .title::before { background: var(--c-crimson); }
.sum { font-size: 12px; color: var(--fg-dim); font-variant-numeric: tabular-nums; }
.sum b { color: var(--fg); font-weight: 600; }
/* Drawn at least so wide: a narrow tab scrolls it sideways rather than cutting it. */
.chart-wrap { min-width: 0; overflow-x: auto; overflow-y: hidden; }
.chart { display: block; }
.chart .grid { stroke: var(--border-soft); stroke-width: 1; }
.chart .tick, .chart .xl { font: 10.5px var(--mono); fill: var(--fg-dim); }
.chart .base-line { stroke: var(--fg-dim); stroke-width: 1; stroke-dasharray: 3 5; opacity: .6; }
.chart .base-label { font: 10.5px var(--font); fill: var(--fg-dim); }
.chart .best { fill: none; stroke: var(--time); stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
.chart .best-area { fill: url(#best-fill); stroke: none; }
.chart .best-stop { stop-color: var(--time); }
.chart .dot { cursor: pointer; }
.chart .dot .hit { fill: transparent; }
.chart .dot .mark { stroke-width: 2; transition: r var(--t-fast) var(--ease), stroke var(--t-fast) var(--ease); }
.chart .dot.base .mark { fill: var(--bg); stroke: var(--fg); }
.chart .dot.kept .mark { fill: var(--ok); stroke: var(--ok); }
.chart .dot.rej .mark { fill: var(--bg); stroke: var(--fg-dim); }
.chart .dot .ring { fill: none; stroke: var(--accent); stroke-width: 1.5; stroke-opacity: .9; }
.chart .dot.is-after { opacity: .45; }
.chart .dot:hover .mark { stroke: var(--accent); r: 6.5px; }
.chips { display: flex; flex-wrap: wrap; gap: 5px; }
.chip { font: 11.5px var(--font); padding: 3px 10px; border: 1px solid var(--border-soft); border-radius: var(--r-pill);
  background: var(--surface-1); color: var(--fg-dim); cursor: pointer; font-variant-numeric: tabular-nums; }
.chip b { font-weight: 600; }
.chip.kept b { color: var(--ok); } .chip.rej b { color: var(--fg-dim); } .chip.base b { color: var(--fg); }
.chip:hover { background: var(--hover); color: var(--fg); border-color: var(--border); }
.chip[aria-current="true"] { border-color: color-mix(in srgb, var(--accent) 75%, transparent); background: color-mix(in srgb, var(--accent) 16%, var(--surface-1)); color: var(--fg); }
.chip.is-after { opacity: .5; }
.edge.is-added { stroke: var(--e-added); stroke-opacity: 1; }
.edge.is-removed { stroke: var(--edge); stroke-opacity: .9; stroke-dasharray: 10 6; }
.m.is-touched rect.box { stroke: var(--ok); stroke-width: 2; fill: color-mix(in srgb, var(--ok) 7%, var(--surface-1)); }
.m.is-touched-old rect.box { stroke: color-mix(in srgb, var(--ok) 45%, var(--border)); stroke-width: 1.5; }
.pill rect.ok { fill: var(--ok); } .pill rect.no { fill: var(--e-break); }
.pill text { font: 650 10px var(--font); fill: var(--pill-fg); }
.section.step .title::before { background: var(--c-coral); }
.is-ok { color: var(--ok); } .is-danger { color: var(--e-break); }
.sw.dash { border-top-style: dashed; }
.sw.bar { border-top-width: 4px; border-radius: 2px; border-color: var(--time); }
.m .track { fill: var(--track); }
.m .fill { fill: var(--time); }
.m .pct { font: 10px var(--font); fill: var(--fg); font-variant-numeric: tabular-nums; }
.hatch { fill: var(--time); }
.m .fill.gpu, .hatch.gpu { fill: var(--gpu); }
.m .pct.gpu { fill: var(--gpu); }
.m .fn { font: 10.5px var(--mono); fill: var(--fg); }
.m .fn-pct { font: 10px var(--font); fill: var(--fg-dim); }
.m .fill.fn-bar { fill: color-mix(in srgb, var(--time) 65%, var(--surface-1)); }
.sw.bar.gpu { border-color: var(--gpu); }
.section.time .title::before { background: var(--c-coral); }
.open[disabled] { opacity: .45; cursor: default; }

/* R&D requests: the form, their status, their variants */
.section.req-form .title::before, .section.reqs .title::before, .section.rq .title::before { background: var(--c-violet); }
/* One track that cannot grow past the pane: a long path wraps or is cut, never widens it. */
.section.req-form { display: grid; grid-template-columns: minmax(0, 1fr); gap: 7px;
  border-color: color-mix(in srgb, var(--c-violet) 55%, transparent); background: color-mix(in srgb, var(--c-violet) 5%, var(--surface-1)); }
.section.req-form > * { min-width: 0; }
/* Just opened: one pulse of its colour, so the eye finds it. */
.section.req-form.is-new { animation: rq-open 1.4s var(--ease); scroll-margin: 72px; }
@keyframes rq-open { 0% { box-shadow: 0 0 0 4px color-mix(in srgb, var(--c-violet) 50%, transparent); } 100% { box-shadow: 0 0 0 0 transparent; } }
.section.req-form .title { margin-bottom: 2px; }
.hint { font-size: 11.5px; color: var(--fg-dim); font-style: normal; }
.cap .hint { text-transform: none; letter-spacing: 0; font-weight: 400; }
.fl { display: grid; gap: 4px; font-size: 11.5px; color: var(--fg-dim); }
.fl select, .fl input, .fl textarea, .tsearch input { font: 12.5px var(--font); color: var(--fg);
  background: var(--bg); border: 1px solid var(--border); border-radius: var(--r-sm); padding: 6px 8px; width: 100%; resize: vertical;
  transition: border-color var(--t-fast) var(--ease), box-shadow var(--t-fast) var(--ease); }
.fl select:hover, .fl input:hover, .fl textarea:hover, .tsearch input:hover { border-color: color-mix(in srgb, var(--fg-dim) 50%, var(--border)); }
.fl select:focus, .fl input:focus, .fl textarea:focus, .tsearch input:focus { outline: none; border-color: var(--focus);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--focus) 20%, transparent); }
.tchips { display: flex; flex-wrap: wrap; gap: 5px; }
.tchip { display: inline-flex; align-items: center; gap: 2px; max-width: 100%; min-width: 0; font: 11.5px var(--mono);
  padding: 2px 3px 2px 9px; border: 1px solid var(--border); border-radius: var(--r-pill); background: var(--bg); }
.tchip .tl { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; direction: rtl; text-align: left; }
.tchip .x { flex-shrink: 0; }
.tchip .x { all: unset; cursor: pointer; padding: 0 6px; border-radius: var(--r-pill); color: var(--fg-dim); transition: color var(--t-fast) var(--ease); }
.tchip .x:hover { color: var(--e-break); }
.tsearch { display: grid; gap: 4px; }
.thits:empty { display: none; }
.thits .is-cur { outline: 1px solid var(--focus); outline-offset: -1px; border-radius: var(--r-sm); }
.ttiers { display: flex; flex-wrap: wrap; gap: 5px; }
.ttier { all: unset; cursor: pointer; font-size: 11.5px; padding: 2px 10px; border: 1px solid var(--border); border-radius: var(--r-pill); color: var(--fg-dim);
  transition: color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease); }
.ttier:hover { color: var(--fg); }
.ttier:focus-visible { outline: 1.5px solid var(--focus); }
.ttier[aria-pressed="true"] { color: var(--fg); border-color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, transparent); }
.finds { margin: 0; padding-left: 16px; font-size: 11.5px; color: var(--fg); display: grid; gap: 3px; overflow-wrap: anywhere; }
.actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 10px; }
.actions .open { margin-top: 0; }
.open.ghost { background: transparent; color: var(--fg); border: 1px solid var(--border); }
.open.ghost:hover:not([disabled]) { background: var(--hover); border-color: color-mix(in srgb, var(--accent) 60%, var(--border)); }
.st { display: inline-block; font: 650 10px var(--font); letter-spacing: .04em; text-transform: uppercase; padding: 1px 8px;
  border-radius: var(--r-pill); color: var(--pill-fg); background: var(--fg-dim); }
.st-studying { background: var(--gpu); } .st-proposed { background: var(--e-cycle); } .st-trying { background: var(--time); }
.st-done { background: var(--ok); } .st-dropped { background: transparent; color: var(--fg-dim); border: 1px solid var(--border); }
.rq-row { grid-template-columns: minmax(0, 1fr) auto; }
.row > span.st { color: var(--pill-fg); } .row > span.st-dropped { color: var(--fg-dim); }
.rq-row .go b { color: var(--c-violet); font-weight: 650; }
.section.rq .idea { font-size: 12.5px; margin: 6px 0 2px; overflow-wrap: anywhere; }
.vt { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 12px; }
.vt td:first-child { width: 52%; overflow-wrap: anywhere; }
.vt td { padding: 4px 4px; border-bottom: 1px solid var(--border-soft); }
.vt td:last-child { text-align: right; font-variant-numeric: tabular-nums; }
.vt tr[data-step-n] { cursor: pointer; transition: background var(--t-fast) var(--ease); }
.vt tr[data-step-n]:hover { background: var(--hover); }
.rq-pill { cursor: pointer; }
.rq-pill rect { fill: var(--fg-dim); transition: opacity var(--t-fast) var(--ease); }
.rq-pill:hover rect { opacity: .85; }
.rq-pill text { font: 650 10px var(--font); fill: var(--pill-fg); }
.rq-pill.st-studying rect { fill: var(--gpu); } .rq-pill.st-proposed rect { fill: var(--e-cycle); }
.rq-pill.st-trying rect { fill: var(--time); } .rq-pill.st-done rect { fill: var(--ok); }
.chip .rq { font: 650 10px var(--font); color: var(--c-violet); }

/* A profile in the side pane: a bar behind each row on its list's largest, the GPU's time as
   one stacked bar, the counters as tiles, fractions of a peak as gauges, notes set apart. */
.row.meter { --bar: color-mix(in srgb, var(--time) 70%, transparent); padding-bottom: 4px;
  background: linear-gradient(var(--bar), var(--bar)) no-repeat 6px 100% / calc(var(--w) - 12px) 2px; }
.row.meter:hover { background: linear-gradient(var(--bar), var(--bar)) no-repeat 6px 100% / calc(var(--w) - 12px) 2px, var(--hover); }
.row.meter.gpu { --bar: color-mix(in srgb, var(--gpu) 75%, transparent); }
.row.meter.mem { --bar: color-mix(in srgb, var(--mem) 75%, transparent); }
.row.meter > span:last-child { color: var(--fg); font-variant-numeric: tabular-nums; }
.row > .nm { color: var(--fg); }
.row.two .go { flex-direction: column; gap: 0; }
.row.two .sub { max-width: 100%; font-size: 10.5px; }
.line.kv { font-size: 11.5px; padding: 1px 0; }
.meta-line { display: flex; flex-wrap: wrap; gap: 0 6px; font: 11px var(--mono); color: var(--fg-dim); margin-bottom: 4px; }
.meta-line span + span::before { content: "·"; margin-right: 6px; }
.note { font-size: 11.5px; line-height: 1.45; color: var(--fg-dim); border-left: 2px solid var(--border); padding: 1px 0 1px 8px; margin: 6px 0 2px; }
.stack { display: flex; height: 8px; border-radius: var(--r-pill); overflow: hidden; background: var(--track); margin: 3px 0 6px; }
.stack i, .keys i { display: block; }
.stack .k, .keys .k { background: var(--gpu); }
.stack .c, .keys .c { background: color-mix(in srgb, var(--gpu) 45%, var(--track)); }
.stack .i, .keys .i { background: var(--track); }
.keys { display: flex; flex-wrap: wrap; gap: 2px 12px; font-size: 11.5px; color: var(--fg-dim); margin-bottom: 4px; }
.keys span { display: inline-flex; align-items: center; gap: 5px; }
.keys i { width: 8px; height: 8px; border-radius: 50%; }
.keys b { color: var(--fg); font-weight: 600; font-variant-numeric: tabular-nums; }
.tiles { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 5px; margin-bottom: 6px; }
.tile { display: flex; align-items: baseline; justify-content: space-between; gap: 6px; background: var(--bg);
  border: 1px solid var(--border-soft); border-radius: var(--r-sm); padding: 5px 8px; min-width: 0; }
.tile b { order: 2; font: 600 13px var(--font); font-variant-numeric: tabular-nums; }
.tile span { font-size: 11px; color: var(--fg-dim); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.gauge { margin: 5px 0 7px; }
.gauge .gl { display: flex; justify-content: space-between; gap: 8px; font-size: 11.5px; color: var(--fg-dim); margin-bottom: 4px; }
.gauge .gl b { color: var(--fg); font-weight: 600; font-variant-numeric: tabular-nums; white-space: nowrap; }
.gauge .gt { height: 5px; border-radius: var(--r-pill); background: var(--track); overflow: hidden; }
.gauge .gt i { display: block; height: 100%; border-radius: var(--r-pill); background: var(--gpu); }
.tab-side.is-turned .gauge .gt i { animation: grow var(--t-slow) var(--ease) both; transform-origin: left; }
@keyframes grow { from { transform: scaleX(0); } to { transform: none; } }
.gauge.is-warn .gt i { background: var(--warn); }
.gauge.is-warn .gl b { color: var(--warn); }
.kname { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 4px; }
.kname > span:first-child { font: 11.5px var(--mono); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.bound { flex-shrink: 0; font: 650 10px var(--font); letter-spacing: .04em; text-transform: uppercase; padding: 1px 8px;
  border-radius: var(--r-pill); color: var(--pill-fg); background: var(--fg-dim); }
.bound.memory { background: var(--warn); } .bound.compute { background: var(--time); } .bound.latency { background: var(--e-cycle); }
.section.time .cap:first-of-type { margin-top: 4px; }

/* The bench picker: a pill that drops a floating panel. */
.picker { position: relative; }
/* One width whatever it names: the list hung under it does not move as benches are ticked. */
.pick-btn { display: inline-flex; align-items: center; justify-content: space-between; gap: 8px; width: 260px; font: 12px var(--font); padding: 4px 10px 4px 12px;
  border: 1px solid var(--border); border-radius: var(--r-pill); background: var(--surface-1); color: var(--fg); cursor: pointer; }
.pick-btn:hover { background: var(--hover); }
.pick-btn[aria-expanded="true"] { border-color: var(--focus); }
.pick-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-family: var(--mono); font-size: 11.5px; }
.pick-btn .caret { color: var(--fg-dim); font-size: 10px; transition: transform var(--t-med) var(--ease); }
.pick-btn[aria-expanded="true"] .caret { transform: rotate(180deg); }
.pick-panel { position: absolute; right: 0; top: calc(100% + 6px); z-index: 20; width: min(520px, 92vw); max-height: 60vh; overflow: auto;
  background: color-mix(in srgb, var(--surface-1) 92%, transparent); backdrop-filter: blur(16px);
  border: 1px solid var(--border); border-radius: var(--r-md); box-shadow: var(--shadow); padding: 6px 0;
  animation: drop var(--t-med) var(--ease) both; transform-origin: top right; }
@keyframes drop { from { opacity: 0; transform: translateY(-4px) scale(.98); } to { opacity: 1; transform: none; } }
.pick-group { display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: 10.5px; font-weight: 650; letter-spacing: .07em; text-transform: uppercase; color: var(--fg-dim); padding: 9px 14px 4px; }
.pick-row { display: flex; align-items: center; gap: 8px; padding: 4px 14px; margin: 0 6px; border-radius: var(--r-sm); font-variant-numeric: tabular-nums; cursor: pointer;
  transition: background var(--t-fast) var(--ease); }
.pick-row:hover { background: var(--hover); }
.pick-row.is-cur { background: color-mix(in srgb, var(--accent) 16%, transparent); }
.pick-row input, .pick-group input { margin: 0; accent-color: var(--accent); cursor: pointer; }
.pick-name { all: unset; cursor: pointer; font: 12px var(--mono); color: var(--fg); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pick-name:focus-visible { outline: 1.5px solid var(--focus); outline-offset: 2px; }
.pick-every { padding: 6px 14px; }
.pick-all { display: flex; flex-direction: column; flex: 1; font-family: var(--font); }
.pick-all .hint, .pick-foot .hint { font-size: 11px; color: var(--fg-dim); }
.pick-src { font: 11px var(--mono); color: var(--e-cycle); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pick-path { font: 11px var(--mono); color: var(--fg-dim); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pick-steps { margin-left: auto; font-size: 11px; color: var(--fg-dim); white-space: nowrap; }
.pick-gain { min-width: 76px; text-align: right; font-size: 11.5px; color: var(--fg-dim); white-space: nowrap; }
.pick-gain.good { color: var(--ok); } .pick-gain.bad { color: var(--warn); }
.badge { flex-shrink: 0; font: 650 9.5px var(--font); letter-spacing: .05em; text-transform: uppercase; padding: 1px 7px;
  border-radius: var(--r-pill); border: 1px solid var(--border); color: var(--fg-dim); }
.badge.on { border-color: var(--accent); color: var(--accent); } .badge.merge { border-color: var(--e-cycle); color: var(--e-cycle); }
.pick-foot { display: flex; align-items: center; gap: 10px; border-top: 1px solid var(--border-soft); margin-top: 6px; padding: 8px 14px 4px; }
.pick-foot .open { margin: 0 0 0 auto; }

/* A merge: its benches, the code they share, the whole they make. */
.merge { display: grid; gap: 8px; padding-bottom: 10px; border-bottom: 1px solid var(--border-soft); }
.merge .title::before { background: var(--c-violet); }
.mgraph .box { fill: var(--surface-1); stroke: var(--border); }
.mgraph .sname, .mgraph .wname { font: 11.5px var(--mono); fill: var(--fg); }
.mgraph .wname { font-weight: 600; }
.mgraph .sgain, .mgraph .wsub { font: 10.5px var(--font); fill: var(--fg-dim); }
.mgraph .wsub.good { fill: var(--ok); } .mgraph .wsub.short { fill: var(--warn); }
.mgraph .sgain .v { fill: var(--fg); font-weight: 600; }
.mgraph .sstate { font: 10.5px var(--font); fill: var(--fg-dim); }
.mgraph .sstate.kept { fill: var(--ok); } .mgraph .sstate.conflict { fill: var(--e-break); }
.mgraph .sstate.flagged, .mgraph .sstate.waiting { fill: var(--time); }
.mgraph .src.is-out .box, .mgraph .src.is-out .sname, .mgraph .src.is-out .sgain { opacity: .55; }
.mgraph .whole .box { stroke: var(--e-cycle); stroke-width: 1.5; fill: color-mix(in srgb, var(--e-cycle) 6%, var(--surface-1)); }
.mgraph .arc, .mgraph .mlink { fill: none; stroke-linecap: round; }
.mgraph .arc.shared { stroke: var(--edge); stroke-width: 1.4; }
.mgraph .arc.conflict { stroke: var(--e-break); stroke-width: 1.6; stroke-dasharray: 4 3; }
.mgraph .arc.resolved { stroke: var(--ok); stroke-width: 1.6; stroke-dasharray: 4 3; }
.mgraph .mlink { stroke: var(--edge); stroke-width: 1.4; stroke-opacity: .7; }
.mgraph .mlink.kept { stroke: var(--ok); stroke-opacity: 1; stroke-width: 2; }
.mgraph .mlink.kept.syn, .mgraph .mlink.syn { stroke: var(--ok); }
.mgraph .mlink.intf { stroke: var(--time); stroke-opacity: 1; }
.mgraph .mlink.conflict, .mgraph .mlink.waiting { stroke: var(--e-break); stroke-dasharray: 3 4; }
.mgraph .mlink.dropped { stroke-dasharray: 3 4; stroke-opacity: .5; }
.mgraph .mlink.pending { stroke-dasharray: 2 3; animation: flow 1.4s linear infinite; }
.mlegend { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 11.5px; color: var(--fg-dim); align-items: center; }
.mlegend .sw { display: inline-block; width: 18px; margin-right: 6px; vertical-align: middle; border-top: 2px solid var(--edge); }
.mlegend .sw.arc-conflict { border-top: 2px dashed var(--e-break); }
.mlegend .sw.arc-resolved { border-top: 2px dashed var(--ok); }
.mlegend .sw.link-syn { border-top-color: var(--ok); } .mlegend .sw.link-intf { border-top-color: var(--time); }

/* The 2.0 look, shared with the chat panel: the night page of the harness map, its glows
   and grid; the cards as glass, a lit edge in their part's colour; the action in the
   ribbon's blue to violet. The light skin keeps its daylight colours and the same shapes. */
:root {
  --page: #070b18; --bg: #0b1122; --side: #0d1430;
  --surface-1: rgba(255, 255, 255, .045); --surface-2: rgba(255, 255, 255, .075); --hover: rgba(255, 255, 255, .07);
  --border: rgba(255, 255, 255, .11); --border-soft: rgba(255, 255, 255, .07);
  --fg: #e8ecf8; --fg-dim: #93a0c0; --track: rgba(255, 255, 255, .09);
  --glass: linear-gradient(180deg, rgba(255, 255, 255, .06), rgba(255, 255, 255, .025));
  --primary: linear-gradient(135deg, #6c8cff, #c77dff);
}
:root[data-skin="light"] {
  --glass: linear-gradient(180deg, rgba(40, 60, 140, .045), rgba(40, 60, 140, .015));
  --primary: linear-gradient(135deg, #3d6cf0, #8250df);
}
body { min-height: 100vh; }
:root:not([data-skin="light"]) body {
  background:
    radial-gradient(1100px 650px at 10% -10%, rgba(108, 140, 255, .16), transparent 60%),
    radial-gradient(900px 600px at 95% 10%, rgba(199, 125, 255, .12), transparent 60%),
    radial-gradient(900px 700px at 50% 110%, rgba(46, 230, 214, .08), transparent 60%),
    var(--page);
  background-attachment: fixed;
}
:root:not([data-skin="light"]) body::before { content: ""; position: fixed; inset: 0; pointer-events: none; z-index: -1;
  background-image: linear-gradient(rgba(255, 255, 255, .025) 1px, transparent 1px), linear-gradient(90deg, rgba(255, 255, 255, .025) 1px, transparent 1px);
  background-size: 44px 44px; mask-image: radial-gradient(circle at 50% 30%, #000 30%, transparent 80%); }
h1::before { box-shadow: 0 0 10px rgba(140, 130, 255, .8); }
.tab, .session { background: var(--glass); border-color: var(--border); border-radius: 20px;
  box-shadow: 0 30px 80px -34px rgba(0, 0, 0, .7), inset 0 1px 0 rgba(255, 255, 255, .06); }
:root[data-skin="light"] .tab, :root[data-skin="light"] .session { background: var(--bg); box-shadow: 0 24px 60px -30px rgba(30, 40, 80, .3); }
.tab-side { background: transparent; }
.section { position: relative; overflow: hidden; background: var(--glass); border-color: var(--border-soft); border-radius: var(--r-lg); }
.section::before { content: ""; position: absolute; inset: 0 0 auto 0; height: 2px; background: var(--band-bar); opacity: .75; }
.section.sel::before { background: var(--c-cyan); } .section.flags::before { background: var(--c-crimson); }
.section.bind::before { background: var(--e-binding); } .section.step::before, .section.time::before { background: var(--c-coral); }
.section.req-form::before, .section.reqs::before, .section.rq::before { background: var(--c-violet); }
.open { background: var(--primary); border-color: transparent; font-weight: 600; box-shadow: 0 10px 26px -12px rgba(140, 120, 255, .9); }
.open:hover:not([disabled]) { background: var(--primary); filter: brightness(1.08); }
.open.ghost { box-shadow: none; }
.seg { background: var(--surface-1); border-color: var(--border); }
.seg button[aria-pressed="true"] { background: var(--primary); color: #fff; box-shadow: 0 6px 18px -8px rgba(140, 120, 255, .9); }
.toggle[aria-pressed="true"] { box-shadow: 0 0 0 2px color-mix(in srgb, var(--c-cyan) 35%, transparent); }
.chip, .pick-btn { background: var(--surface-1); }
.pick-panel { border-radius: var(--r-lg); background: color-mix(in srgb, var(--side) 92%, transparent); }
.m rect.box { fill: color-mix(in srgb, var(--fg) 4%, var(--bg)); }
.m.is-sel rect.box { filter: drop-shadow(0 0 8px color-mix(in srgb, var(--accent) 60%, transparent)); }
.tile { background: var(--surface-1); }

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation: none !important; transition: none !important; }
  .edge.is-hot:not(.is-removed) { stroke-dasharray: none; }
}
`;
