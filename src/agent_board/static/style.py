"""Stylesheet for the owner page (workspace mock 1: three panes, light and dark)."""

_LIGHT = """
  color-scheme: light;
  --bg: #fafafa; --panel: #ffffff; --side: #f6f6f7; --raise: #ffffff;
  --ink: #18181b; --ink-2: #3f3f46; --muted: #6b6b74; --faint: #8b8b94;
  --line: rgb(0 0 0 / .07); --line-2: rgb(0 0 0 / .12); --hover: rgb(0 0 0 / .035);
  --accent: #5b5bd6; --accent-ink: #4b4bc8; --accent-soft: rgb(91 91 214 / .09);
  --ready: #6b6b74; --building: #0b78bd; --fixing: #cf3434; --review: #a62fbf;
  --passed: #18804a; --done: #6a8c77;   --blocked: #a16207; --stale: #8a7a5a;
  --ac-0: #b80149; --ac-1: #b71e00; --ac-2: #984906; --ac-3: #65620b;
  --ac-4: #49690b; --ac-5: #036e2a; --ac-6: #036c51; --ac-7: #0a6a65;
  --ac-8: #096975; --ac-9: #0e6786; --ac-10: #0262a4; --ac-11: #3452d2;
  --ac-12: #6645ce; --ac-13: #8637bb; --ac-14: #9e289e; --ac-15: #ae1779;
  --sh-1: 0 1px 2px rgb(0 0 0 / .04);
  --sh-2: 0 1px 2px rgb(0 0 0 / .04), 0 4px 16px rgb(0 0 0 / .06);
  --sh-pop: 0 12px 40px rgb(0 0 0 / .16), 0 0 0 1px var(--line-2);
"""

_DARK = """
  color-scheme: dark;
  --bg: #0d0d0f; --panel: #131315; --side: #0f0f11; --raise: #1a1a1d;
  --ink: #ededef; --ink-2: #c8c8cd; --muted: #8e8e97; --faint: #6c6c75;
  --line: rgb(255 255 255 / .07); --line-2: rgb(255 255 255 / .12); --hover: rgb(255 255 255 / .04);
  --accent: #8b8cf6; --accent-ink: #a5a6fa; --accent-soft: rgb(139 140 246 / .13);
  --ready: #8e8e97; --building: #4cb1ee; --fixing: #f47676; --review: #de82ee;
  --passed: #4fd487; --done: #82b394;   --blocked: #f4c344; --stale: #b9a988;
  --ac-0: #fe6c8a; --ac-1: #fd7259; --ac-2: #f57a0a; --ac-3: #a6a316;
  --ac-4: #7aad11; --ac-5: #13b44a; --ac-6: #0fb288; --ac-7: #19b0a6;
  --ac-8: #13adbe; --ac-9: #19aada; --ac-10: #35a4fe; --ac-11: #799cff;
  --ac-12: #9f90fd; --ac-13: #c580fd; --ac-14: #e671e4; --ac-15: #fb67bb;
  --sh-1: 0 0 0 1px var(--line); --sh-2: 0 0 0 1px var(--line), 0 8px 24px rgb(0 0 0 / .4);
  --sh-pop: 0 16px 48px rgb(0 0 0 / .6), 0 0 0 1px var(--line-2);
"""

_BASE = """
:root {
  --f-ui: "Inter", system-ui, -apple-system, "Segoe UI", sans-serif;
  --f-mono: "JetBrains Mono", ui-monospace, "SF Mono", Menlo, monospace;
  --top: 48px; --tab: 60px; --ease: cubic-bezier(.2, 0, 0, 1);
}
* { box-sizing: border-box; }
html, body { height: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--ink);
  font: 13px/1.5 var(--f-ui); -webkit-font-smoothing: antialiased; overflow-wrap: anywhere;
}
h1, h2, h3, p, dl, dd, ul, ol { margin: 0; }
[hidden] { display: none !important; }
button { font: inherit; color: inherit; background: none; border: 0; padding: 0; cursor: pointer; }
a { color: inherit; text-decoration: none; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 6px; }
.mono, time, code, .id { font-family: var(--f-mono); font-variant-numeric: tabular-nums; }
code {
  font-size: .9em; color: var(--ink-2); background: var(--hover);
  box-shadow: inset 0 0 0 1px var(--line); border-radius: 4px; padding: 0 4px;
}
pre { margin: 8px 0; padding: 10px 12px; border-radius: 8px; background: var(--side);
  box-shadow: inset 0 0 0 1px var(--line); overflow-x: auto; font: 12px/1.55 var(--f-mono); }
pre code { background: none; box-shadow: none; padding: 0; overflow-wrap: normal; white-space: pre; }
.muted { color: var(--muted); }
.sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
svg.ic { width: 16px; height: 16px; flex: none; display: block; }
svg.sm { width: 14px; height: 14px; }
.hov { transition: background-color .12s var(--ease), color .12s var(--ease), box-shadow .12s var(--ease); }

/* semantic colour: state hue only, never the accent */
.s-ready { color: var(--ready); } .s-building { color: var(--building); } .s-fixing { color: var(--fixing); }
.s-in_review { color: var(--review); } .s-passed_review { color: var(--passed); } .s-done { color: var(--done); }
.s-blocked_owner { color: var(--blocked); } .s-stale { color: var(--stale); }
.chip {
  display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; height: 22px;
  border-radius: 6px; padding: 0 8px 0 6px; font-size: 12px; font-weight: 500;
  background: color-mix(in srgb, currentColor 10%, transparent);
}
.chip.plain { color: var(--muted); padding: 0 8px; }
.av {
  display: inline-grid; place-items: center; width: 20px; height: 20px; flex: none; border-radius: 50%;
  font: 600 8.5px/1 var(--f-ui); letter-spacing: .02em; font-style: normal; color: var(--ink-2);
  background: color-mix(in srgb, var(--muted) 16%, var(--panel)); box-shadow: 0 0 0 1.5px var(--panel);
}
.av.lg { width: 28px; height: 28px; font-size: 10px; }
.av.owner { color: var(--blocked); background: color-mix(in srgb, var(--blocked) 14%, var(--panel)); }
.av.none { background: none; box-shadow: inset 0 0 0 1.5px var(--line-2); }
.ac-0 { --c: var(--ac-0); } .ac-1 { --c: var(--ac-1); } .ac-2 { --c: var(--ac-2); } .ac-3 { --c: var(--ac-3); }
.ac-4 { --c: var(--ac-4); } .ac-5 { --c: var(--ac-5); } .ac-6 { --c: var(--ac-6); } .ac-7 { --c: var(--ac-7); }
.ac-8 { --c: var(--ac-8); } .ac-9 { --c: var(--ac-9); } .ac-10 { --c: var(--ac-10); } .ac-11 { --c: var(--ac-11); }
.ac-12 { --c: var(--ac-12); } .ac-13 { --c: var(--ac-13); } .ac-14 { --c: var(--ac-14); } .ac-15 { --c: var(--ac-15); }
.av.ac { background: var(--c); color: var(--panel); }
.nm.ac, b.ac { color: var(--c); }
.mh .nm.ac, .sys b.ac, .reply .rh b.ac, .mn {
  display: inline-block; max-width: 100%; white-space: normal; overflow-wrap: anywhere;
}
.mn {
  font-weight: 500; border-radius: 4px; padding: 0 3px; line-height: 1.35;
  color: var(--c, var(--ink-2)); background: color-mix(in srgb, var(--c, var(--muted)) 14%, transparent);
}
.mn.role { color: var(--ink-2); background: var(--hover); box-shadow: inset 0 0 0 1px var(--line-2); }
.mn.owner { color: var(--panel); background: var(--blocked); font-weight: 600; }
@media (forced-colors: active) {
  .mn { border: 1px solid CanvasText; background: none; }
  .av.ac { border: 1px solid CanvasText; }
}
.dot { width: 8px; height: 8px; border-radius: 50%; flex: none; display: inline-block; }
.live-dot { background: var(--passed); box-shadow: 0 0 0 3px color-mix(in srgb, var(--passed) 18%, transparent); }

/* top bar */
.top {
  height: var(--top); display: flex; align-items: center; gap: 12px; padding: 0 12px 0 16px;
  background: var(--panel); border-bottom: 1px solid var(--line); position: sticky; top: 0; z-index: 20;
}
.brand { display: flex; align-items: center; gap: 9px; font-weight: 600; white-space: nowrap; letter-spacing: -.01em; }
.brand-mark { width: 20px; height: 20px; border-radius: 6px; background: var(--accent); display: grid; place-items: center; }
.brand-mark::after { content: ""; width: 8px; height: 8px; border-radius: 2px; background: var(--panel); }
.crumb { color: var(--faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.crumb b { color: var(--ink-2); font-weight: 500; }
.top .sp { flex: 1; }
.notice { color: var(--fixing); font-size: 12px; }
.notice:empty { display: none; }
.tools { display: flex; align-items: center; gap: 4px; }
.ib {
  height: 30px; min-width: 30px; padding: 0 7px; border-radius: 8px; color: var(--muted);
  display: inline-flex; align-items: center; justify-content: center; gap: 6px;
}
button.ib:hover { background: var(--hover); color: var(--ink); }
.ro {
  font-size: 12px; color: var(--muted); display: inline-flex; align-items: center; gap: 5px;
  padding: 0 9px; height: 26px; border-radius: 13px; box-shadow: inset 0 0 0 1px var(--line);
}
#menu-btn { display: none; }
#theme-btn [data-t] { display: none; }
:root:not([data-theme]) #theme-btn [data-t="system"], :root[data-theme="light"] #theme-btn [data-t="light"],
:root[data-theme="dark"] #theme-btn [data-t="dark"] { display: block; }

/* three panes */
.app { display: grid; height: calc(100dvh - var(--top)); grid-template-columns: 248px minmax(0, 1fr) 460px; }
@media (max-width: 1279px) { .app { grid-template-columns: 232px minmax(0, 1fr) 400px; } }
.pane {
  min-width: 0; min-height: 0; overflow: auto; overscroll-behavior: contain;
  scrollbar-width: thin; scrollbar-color: var(--line-2) transparent;
}

/* sidebar */
.side { background: var(--side); border-right: 1px solid var(--line); padding: 12px 10px 28px; }
.sec + .sec { margin-top: 18px; }
.sec-h {
  display: flex; align-items: center; gap: 6px; height: 24px; padding: 0 8px; margin-bottom: 2px;
  font-size: 12px; font-weight: 500; color: var(--muted);
}
.sec-h .n { margin-left: auto; font: 500 11px var(--f-mono); color: var(--faint); }
.nav-item {
  display: flex; align-items: center; gap: 8px; min-height: 30px; padding: 0 8px; border-radius: 7px;
  color: var(--ink-2); min-width: 0;
}
.nav-item:hover { background: var(--hover); color: var(--ink); }
.nav-item[aria-current="page"], .nav-item.on {
  background: var(--panel); color: var(--ink); font-weight: 500; box-shadow: var(--sh-1), inset 0 0 0 1px var(--line);
}
.nav-item .g { width: 14px; display: grid; place-items: center; color: var(--faint); flex: none; font-family: var(--f-mono); }
.nav-item .nm { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.count {
  margin-left: auto; min-width: 18px; height: 18px; display: grid; place-items: center; padding: 0 5px;
  border-radius: 9px; font: 600 10.5px var(--f-ui); background: var(--accent); color: #fff;
}
.needs-list { display: grid; gap: 6px; list-style: none; padding: 0; }
.needs {
  display: grid; grid-template-columns: 16px minmax(0, 1fr); gap: 1px 8px; padding: 9px 10px 9px 12px;
  border-radius: 9px; background: var(--panel); box-shadow: var(--sh-2); position: relative;
}
.needs::before {
  content: ""; position: absolute; left: 0; top: 10px; bottom: 10px; width: 2px; border-radius: 2px;
  background: var(--blocked);
}
.needs:hover { box-shadow: var(--sh-2), inset 0 0 0 1px var(--line-2); }
.needs .q { font-weight: 500; color: var(--ink); line-height: 1.35; }
.needs .how { grid-column: 2; font-size: 11.5px; color: var(--muted); }
.calm { display: flex; align-items: center; gap: 8px; padding: 6px 8px; color: var(--muted); font-size: 12px; }
details.pend { margin: 0 0 4px 30px; font-size: 11.5px; color: var(--muted); }
details.pend > summary { list-style: none; cursor: pointer; display: inline-flex; align-items: center; gap: 4px; height: 22px; padding: 0 6px 0 2px; border-radius: 6px; }
details.pend > summary::-webkit-details-marker { display: none; }
details.pend > summary:hover { color: var(--ink); background: var(--hover); }
details.pend ul { list-style: none; padding: 2px 0 4px; display: grid; gap: 2px; }
.pend-item { display: grid; grid-template-columns: auto auto minmax(0, 1fr); gap: 6px; align-items: baseline; padding: 3px 6px; border-radius: 6px; color: var(--ink-2); }
.pend-item:hover { background: var(--hover); color: var(--ink); }
.pend-item .k { font-size: 10px; font-weight: 600; text-transform: uppercase; letter-spacing: .05em; color: var(--muted); }
.pend-item .mono { font-size: 11px; color: var(--faint); }
.pend-item .pq { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.who {
  display: grid; grid-template-columns: 20px minmax(0, auto) auto minmax(0, 1fr) auto; align-items: center;
  gap: 7px; min-height: 28px; padding: 0 8px; border-radius: 7px;
}
.who .nm { color: var(--ink-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.who .nm.ac { color: var(--c); }
.who .role { color: var(--faint); display: grid; place-items: center; }
.who .t { grid-column: 5; font: 500 11px var(--f-mono); color: var(--muted); }
.who .t:hover { color: var(--accent-ink); }

/* centre: channel, tasks over activity */
.centre { display: flex; flex-direction: column; background: var(--panel); overflow: hidden; }
.ch-head {
  display: flex; align-items: center; gap: 12px; padding: 10px 16px 10px 20px; flex: none;
  border-bottom: 1px solid var(--line); flex-wrap: wrap; min-height: 49px;
}
.ch-head h2 { font-size: 15px; font-weight: 600; letter-spacing: -.01em; display: flex; align-items: center; gap: 6px; }
.ch-meta { color: var(--muted); font-size: 12px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.ch-meta .sep { color: var(--faint); }
.tasks { flex: 0 1 auto; max-height: 52%; overflow: auto; container-type: inline-size; padding-bottom: 6px; }
.grp > summary { list-style: none; }
.grp > summary::-webkit-details-marker { display: none; }
.grp-h {
  position: sticky; top: 0; z-index: 2; display: flex; align-items: center; gap: 8px; height: 32px;
  padding: 0 20px; background: var(--panel); cursor: pointer;
  font-size: 12px; font-weight: 500; color: var(--ink-2);
}
.grp-h:hover { color: var(--ink); }
.grp-h .n { font: 500 11px var(--f-mono); color: var(--faint); }
.chev { width: 12px; height: 12px; color: var(--faint); flex: none; transition: transform .15s var(--ease); transform: rotate(-90deg); }
details[open] > summary .chev { transform: none; }
.rows { list-style: none; padding: 0; }
.row {
  display: grid; grid-template-columns: 16px 34px minmax(0, 1fr) auto; align-items: center; gap: 10px;
  height: 38px; padding: 0 12px; margin: 0 8px; border-radius: 8px; position: relative;
}
.row:hover { background: var(--hover); }
.row[aria-current="page"] { background: var(--accent-soft); }
.row[aria-current="page"]::before {
  content: ""; position: absolute; left: -4px; top: 10px; bottom: 10px; width: 2px; border-radius: 2px;
  background: var(--accent);
}
.row .id { color: var(--faint); font-size: 11.5px; }
.row .ttl { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: var(--ink); }
.row .ttl code { background: none; box-shadow: none; padding: 0; color: inherit; }
.row .end { display: flex; align-items: center; gap: 12px; }
.row .sub2 { display: none; }
.mini { display: inline-flex; align-items: center; gap: 4px; font: 500 11.5px var(--f-ui); color: var(--muted); white-space: nowrap; }
.mini.owner { color: var(--blocked); }
.pair { display: inline-flex; align-items: center; }
.pair .to { width: 12px; height: 12px; color: var(--faint); margin: 0 1px; }
@container (max-width: 520px) {
  .row {
    height: auto; min-height: 54px; padding: 9px 10px; margin: 0 6px; grid-template-columns: 16px minmax(0, 1fr) auto;
    grid-template-areas: "ic ttl end" "ic meta end"; row-gap: 2px; align-items: start;
  }
  .row > .ic { grid-area: ic; margin-top: 2px; }
  .row .id { display: none; }
  .row .ttl { grid-area: ttl; white-space: normal; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
  .row .sub2 { grid-area: meta; display: flex; gap: 6px; align-items: center; color: var(--faint); font: 11px var(--f-mono); }
  .row .end { grid-area: end; }
  .row .end .mini { display: none; }
  .grp-h { padding: 0 16px; }
}
.empty { color: var(--muted); font-size: 12.5px; padding: 14px 20px; }

.feed { flex: 1 1 0; min-height: 160px; overflow: auto; border-top: 1px solid var(--line); background: var(--panel); }
.feed-h {
  position: sticky; top: 0; z-index: 2; display: flex; align-items: center; gap: 8px; height: 40px;
  padding: 0 12px 0 20px; background: var(--panel); font-size: 12px; font-weight: 500; color: var(--ink-2);
}
.feed-h .muted { font-weight: 400; }
.stream { padding: 0 0 16px; max-width: 820px; }
.msg { display: grid; grid-template-columns: 28px minmax(0, 1fr); gap: 12px; padding: 8px 20px; }
.mh { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.mh .nm { font-weight: 600; white-space: nowrap; }
.mh .lbl { color: var(--muted); font-size: 12px; }
.mh time { margin-left: auto; color: var(--faint); font-size: 11px; }
.tref {
  font: 500 11px/18px var(--f-mono); color: var(--ink-2); padding: 0 5px; border-radius: 5px;
  box-shadow: inset 0 0 0 1px var(--line-2); white-space: nowrap;
}
.tref:hover { color: var(--accent-ink); box-shadow: inset 0 0 0 1px var(--accent); }
.txt { margin-top: 2px; color: var(--ink-2); max-width: 70ch; }
.txt > :first-child { margin-top: 0; }
.txt p, .txt ul, .txt ol { margin: 6px 0 0; }
.txt ul, .txt ol { padding-left: 20px; }
.txt h1, .txt h2, .txt h3 { font-size: 13px; font-weight: 600; margin: 10px 0 2px; color: var(--ink); }
.clamp { display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.sys {
  display: grid; grid-template-columns: 28px minmax(0, 1fr) auto; gap: 12px; align-items: center;
  padding: 3px 20px; color: var(--muted); font-size: 12px;
}
.sys svg.ic { width: 14px; height: 14px; justify-self: center; }
.sys b { font-weight: 500; color: var(--ink-2); }
.sys b.ac { color: var(--c); }
.sys time { font-size: 11px; color: var(--faint); }

/* typed blocks */
.card {
  margin-top: 6px; border-radius: 10px; background: var(--raise); box-shadow: var(--sh-1), 0 0 0 1px var(--line);
  max-width: 70ch; overflow: hidden;
}
.card-h { display: flex; align-items: center; gap: 6px; padding: 8px 12px 0; font-size: 11.5px; color: var(--muted); flex-wrap: wrap; }
.card-h b { color: var(--ink); font-weight: 600; }
.card-h .to { width: 12px; height: 12px; color: var(--faint); }
.card-b { padding: 3px 12px 10px; color: var(--ink-2); }
.card-b > .txt { margin: 0; }
.reply {
  display: grid; grid-template-columns: 20px minmax(0, 1fr); gap: 8px; padding: 8px 12px 10px;
  border-top: 1px solid var(--line); background: color-mix(in srgb, var(--side) 70%, transparent); color: var(--ink-2);
}
.reply .rh { font-size: 11.5px; color: var(--muted); display: flex; gap: 6px; flex-wrap: wrap; }
.reply .rh b { color: var(--ink); font-weight: 600; }
.reply .rh b.ac { color: var(--c); }
.wait { display: flex; align-items: center; gap: 6px; font-size: 11.5px; color: var(--muted); padding: 0 12px 10px; }
.card.decision {
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--blocked) 35%, transparent);
  background: color-mix(in srgb, var(--blocked) 5%, var(--raise));
}
.card.decision .card-h b { color: var(--blocked); }
.card.decision.answered { box-shadow: var(--sh-1), 0 0 0 1px var(--line); background: var(--raise); }
.card.decision.answered .card-h b { color: var(--ink); }
.rec { margin-top: 6px; display: flex; gap: 8px; align-items: baseline; font-size: 12.5px; }
.lbl-u { font-size: 10px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: .06em; flex: none; }
.opts { margin-top: 6px; display: flex; flex-wrap: wrap; gap: 6px; align-items: baseline; font-size: 12px; }
.opt { padding: 1px 8px; border-radius: 6px; box-shadow: inset 0 0 0 1px var(--line-2); color: var(--ink-2); }
.where { display: flex; align-items: center; gap: 6px; font-size: 11.5px; color: var(--blocked); font-weight: 500; padding: 0 12px 10px; }
details.verdict, details.brief {
  margin-top: 6px; border-radius: 10px; background: var(--raise); box-shadow: var(--sh-1), 0 0 0 1px var(--line); max-width: 70ch;
}
details.verdict > summary, details.brief > summary {
  list-style: none; cursor: pointer; padding: 9px 12px; border-radius: 10px; display: flex; align-items: center; gap: 8px; min-width: 0;
}
details.verdict > summary::-webkit-details-marker, details.brief > summary::-webkit-details-marker { display: none; }
details.verdict > summary:hover, details.brief > summary:hover { background: var(--hover); }
.vsum { display: flex; align-items: center; gap: 8px; padding: 9px 12px; min-width: 0; }
.vsum:hover { background: var(--hover); }
.v-top { display: flex; align-items: center; gap: 8px; flex: none; }
.vsum .v-top, details.verdict .v-top { flex: 0 1 auto; min-width: 0; flex-wrap: wrap; }
.vsum .v-ex, details.verdict .v-ex { flex-basis: 0; }
.v-top .meta { font: 11px var(--f-mono); color: var(--muted); min-width: 0; max-width: 10ch; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
details.verdict[open] .meta { max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
.tog { margin-left: auto; flex: none; color: var(--faint); transition: transform .15s var(--ease); }
details[open] > summary .tog { transform: rotate(90deg); }
.sev { font: 600 10px/16px var(--f-mono); padding: 0 5px; border-radius: 4px; color: var(--fixing); background: color-mix(in srgb, var(--fixing) 10%, transparent); }
.v-ex { flex: 1 1 auto; min-width: 0; color: var(--ink-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
details[open] > summary .v-ex { display: none; }
.v-full { padding: 2px 12px 12px; }
.doc { font-size: 14px; line-height: 1.65; max-width: 66ch; color: var(--ink-2); }
.doc h1, .doc h2, .doc h3 { font-size: 14px; margin: 18px 0 4px; font-weight: 600; color: var(--ink); }
.doc p { margin: 8px 0; }
.doc ul, .doc ol { margin: 6px 0; padding-left: 20px; }
.doc > :first-child { margin-top: 0; }

/* task page */
.detail { background: var(--panel); border-left: 1px solid var(--line); }
.d-head { padding: 16px 24px 0; }
.d-crumb { display: flex; align-items: center; gap: 6px; color: var(--faint); font-size: 12px; flex-wrap: wrap; }
.d-crumb .mono { font-size: 11.5px; color: var(--muted); }
.d-crumb .sp { flex: 1; }
.d-title { margin: 12px 0 0; font-size: 20px; line-height: 1.3; font-weight: 600; letter-spacing: -.018em; text-wrap: balance; }
.d-title code { font-size: .85em; }
.now {
  margin: 16px 0 0; padding: 10px 12px; border-radius: 10px; background: var(--accent-soft);
  display: grid; grid-template-columns: 28px minmax(0, 1fr); gap: 0 10px; align-items: center;
}
.now .a1 { font-weight: 500; }
.now .a2 { font-size: 12px; color: var(--muted); }
.now .arrow { display: grid; place-items: center; color: var(--accent-ink); }
.handoff, .props { display: grid; grid-template-columns: 96px minmax(0, 1fr); gap: 0 12px; margin: 14px 0 0; font-size: 12.5px; }
.handoff dt, .props dt { color: var(--muted); min-height: 28px; display: flex; align-items: center; }
.handoff dd, .props dd { margin: 0; min-height: 28px; display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; padding: 4px 0; }
.handoff dd .mono, .props dd .mono { font-size: 11.5px; color: var(--ink-2); }
.props dd .ex { color: var(--ink-2); min-width: 0; }
.handoff ul, .props ul { list-style: none; padding: 0; display: grid; gap: 2px; min-width: 0; }
.files { overflow-x: auto; max-width: 100%; }
.files code { white-space: nowrap; overflow-wrap: normal; }
details.more-props > summary {
  list-style: none; cursor: pointer; display: inline-flex; align-items: center; gap: 4px; margin: 2px 0 0 -4px;
  font-size: 12px; color: var(--muted); height: 26px; padding: 0 8px 0 4px; border-radius: 6px;
}
details.more-props > summary::-webkit-details-marker { display: none; }
details.more-props > summary:hover { color: var(--ink); background: var(--hover); }
details.more-props .handoff { margin-top: 0; }
.sec-tabs { display: flex; gap: 4px; margin-top: 12px; padding: 0 18px; border-bottom: 1px solid var(--line); }
.sec-tabs span { position: relative; height: 40px; padding: 0 6px; font-size: 12.5px; font-weight: 500; color: var(--ink); display: inline-flex; align-items: center; gap: 6px; }
.sec-tabs span::after { content: ""; position: absolute; left: 4px; right: 4px; bottom: -1px; height: 2px; border-radius: 2px; background: var(--accent); }
.sec-tabs .n { font: 500 10.5px var(--f-mono); color: var(--faint); }
.thread { padding: 10px 24px 8px; }
.thread .msg, .thread .sys { padding-left: 0; padding-right: 0; }
.pager { display: flex; flex-wrap: wrap; gap: 8px; padding: 4px 24px 32px; }
.link-btn {
  display: inline-flex; align-items: center; height: 28px; padding: 0 10px; border-radius: 7px; font-size: 12px;
  color: var(--ink-2); box-shadow: inset 0 0 0 1px var(--line-2);
}
.link-btn:hover { color: var(--accent-ink); box-shadow: inset 0 0 0 1px var(--accent); }
.ov { padding: 16px 24px 32px; display: grid; gap: 10px; align-content: start; }
.ov h1 { font-size: 20px; font-weight: 600; letter-spacing: -.018em; }
.ov h2 { font-size: 12px; font-weight: 500; color: var(--muted); margin-top: 12px; }
.ov .card { margin-top: 0; }
.ov .card-b h3 { font-size: 13.5px; font-weight: 600; color: var(--ink); }
.ov .blocks { font-size: 12px; color: var(--muted); margin-top: 6px; }
.ov .blocks a, .ov .card-h a { color: var(--accent-ink); }
.ov .blocks a:hover { text-decoration: underline; text-underline-offset: 3px; }
.ov .hint { color: var(--faint); font-size: 12px; }

.tabbar { display: none; }

/* tablet: sidebar becomes an overlay */
@media (max-width: 1099px) {
  .app { grid-template-columns: minmax(0, 1fr) 380px; }
  #menu-btn { display: inline-flex; }
  .side {
    position: fixed; z-index: 30; top: var(--top); bottom: 0; left: 0; width: 284px;
    transform: translateX(-102%); transition: transform .2s var(--ease); visibility: hidden;
  }
  body.side-open .side { transform: none; box-shadow: var(--sh-pop); visibility: visible; }
}

/* phone: one pane at a time, bottom switcher */
@media (max-width: 759px) {
  body { font-size: 14px; }
  .top { padding: 0 8px 0 14px; gap: 6px; }
  .crumb, .ro .lt, #menu-btn { display: none; }
  .ro { padding: 0; width: 30px; justify-content: center; box-shadow: none; }
  .app { display: block; height: auto; padding-bottom: calc(var(--tab) + env(safe-area-inset-bottom, 0px)); }
  .pane { overflow: visible; }
  .side { position: static; transform: none; width: auto; border: 0; padding: 12px 10px 24px; transition: none; background: var(--bg); visibility: visible; }
  body.side-open .side { box-shadow: none; }
  .centre { overflow: visible; display: block; }
  .ch-head { padding: 12px 16px; }
  .tasks { max-height: none; overflow: visible; padding-bottom: 12px; }
  .feed { overflow: visible; min-height: 0; }
  .grp-h, .feed-h { top: var(--top); }
  .feed-h { padding: 0 8px 0 16px; }
  .msg, .sys { padding-left: 16px; padding-right: 16px; }
  .d-head { padding: 14px 16px 0; }
  .thread { padding: 10px 16px 8px; }
  .pager { padding: 4px 16px 28px; }
  .ov { padding: 14px 16px 28px; }
  .who, .nav-item { min-height: 38px; }
  body[data-tab] .side, body[data-tab] .centre, body[data-tab] .detail { display: none; }
  body[data-tab="board"] .side { display: block; }
  body[data-tab="tasks"] .centre, body[data-tab="feed"] .centre { display: block; }
  body[data-tab="tasks"] .feed, body[data-tab="feed"] .tasks, body[data-tab="feed"] .ch-head { display: none; }
  body[data-tab="task"] .detail { display: block; border: 0; }
  .tabbar {
    display: grid; grid-template-columns: repeat(4, 1fr); position: fixed; left: 0; right: 0; bottom: 0; z-index: 25;
    height: calc(var(--tab) + env(safe-area-inset-bottom, 0px)); padding-bottom: env(safe-area-inset-bottom, 0px);
    background: var(--panel); border-top: 1px solid var(--line);
  }
  .tabbar button {
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 3px;
    font-size: 10.5px; font-weight: 500; color: var(--muted); position: relative; min-width: 0;
  }
  .tabbar button[aria-current="page"] { color: var(--accent-ink); }
  .tabbar svg { width: 22px; height: 22px; }
  .tabbar .tl { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .tabbar .badge {
    position: absolute; top: 7px; left: calc(50% + 7px); min-width: 16px; height: 16px; display: grid; place-items: center;
    font: 600 10px var(--f-ui); padding: 0 4px; border-radius: 8px; background: var(--blocked); color: var(--panel);
    box-shadow: 0 0 0 2px var(--panel);
  }
}
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }

/* login and error pages */
.solo { max-width: 420px; margin: 18vh auto 0; padding: 28px; border-radius: 14px; background: var(--panel); box-shadow: var(--sh-2); display: grid; gap: 10px; }
.solo h1 { font-size: 18px; font-weight: 600; letter-spacing: -.01em; }
.solo a { color: var(--accent-ink); }
"""

STYLE = (
    f":root {{{_LIGHT}}}\n"
    f'@media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) {{{_DARK}}} }}\n'
    f':root[data-theme="dark"] {{{_DARK}}}\n'
    f"{_BASE}"
)
"""The page stylesheet: light tokens, dark tokens for the system and the manual toggle, then rules."""

PRESENCE_STYLE = """
.board-presence {
  color: var(--ink);
  font: 13px/1.45 var(--f-ui);
  overflow-wrap: anywhere;
}
.board-presence .bp-header { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 8px; }
.board-presence h2 { font-size: 14px; font-weight: 650; }
.board-presence .bp-header span { margin-inline-start: auto; color: var(--muted); font-size: 11px; }
.board-presence .bp-channel { color: var(--muted); font-size: 12px; margin-top: 2px; }
.board-presence .bp-list { list-style: none; margin: 6px 0 0; padding: 0; }
.board-presence .bp-row {
  display: grid;
  position: relative;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: start;
  gap: 4px;
  border-radius: 6px;
}
.board-presence .bp-row:hover, .board-presence .bp-row:focus-within { background: var(--hover); }
.board-presence .bp-details summary, .board-presence .bp-inactive summary {
  cursor: pointer;
  min-height: 28px;
}
.board-presence .bp-details summary {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 4px 5px;
  list-style: none;
}
.board-presence .bp-details summary::-webkit-details-marker { display: none; }
.board-presence .bp-name {
  color: var(--c, var(--ink));
  font-weight: 650;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.board-presence .bp-dot { width: 7px; height: 7px; border-radius: 50%; flex: none; background: var(--muted); }
.board-presence .bp-active { background: var(--passed); }
.board-presence .bp-waiting { background: var(--accent-ink); }
.board-presence .bp-quiet { background: var(--blocked); }
.board-presence .bp-dim .bp-name { color: color-mix(in srgb, var(--c, var(--ink)) 48%, var(--muted)); }
.board-presence .bp-dim .bp-dot { opacity: .65; }
.board-presence .bp-crown { color: var(--blocked); }
.board-presence .bp-task {
  margin: 3px 3px 0 0;
  padding: 2px 6px;
  color: var(--ink-2);
  background: var(--hover);
  box-shadow: inset 0 0 0 1px var(--line-2);
  border-radius: 5px;
  white-space: nowrap;
  font-size: 11px;
}
.board-presence .bp-task:hover { color: var(--accent-ink); }
.board-presence .bp-card {
  margin: 0 0 5px;
  padding: 8px 10px;
  border: 1px solid var(--line-2);
  border-radius: 8px;
  background: var(--raise);
  color: var(--ink-2);
  font-size: 11px;
}
.board-presence .bp-card p + p, .board-presence .bp-work { margin-top: 4px; }
.board-presence .bp-work { list-style: none; padding: 0 0 4px; }
.board-presence .bp-work a { color: var(--accent-ink); text-decoration: underline; text-underline-offset: 2px; }
.board-presence .bp-inactive {
  margin-top: 6px;
  border-top: 1px solid var(--line);
  color: var(--muted);
  font-size: 12px;
}
.board-presence .bp-inactive summary { padding: 5px; }
.board-presence .bp-inactive .bp-list { margin-top: 0; }
.board-presence .bp-note, .board-presence .bp-lead, .board-presence .bp-empty {
  color: var(--muted);
  font-size: 12px;
  margin-top: 8px;
}
.board-presence .bp-lead {
  background: color-mix(in srgb, var(--blocked) 10%, transparent);
  border-inline-start: 2px solid var(--blocked);
  padding: 6px 8px;
  color: var(--ink-2);
}
.board-presence .bp-sr {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
@media (hover: hover) and (pointer: fine) {
  .board-presence .bp-details:not([open]):is(:hover, :focus-within)::details-content {
    content-visibility: visible;
  }
  .board-presence .bp-details:not([open]) .bp-card {
    position: absolute;
    inset: 100% 0 auto;
    z-index: 3;
    box-shadow: var(--sh-2);
  }
}
"""
"""The scoped stylesheet for the optional owner-page presence projection."""
