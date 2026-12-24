/* The landing view of the results. One sticky scope bar (dataset, budget, baseline) states the
   scope once; four headline numbers keep their detail in popovers; a leaderboard; then three tabs
   for the deeper views: trade-offs, subgroups, and the changes themselves.

   Numbers come from the report. Means, differences, won / lost / tied counts and group means at
   any budget are simple views of the per-change scores (tests check them against the report's
   own figures). Intervals and p-values exist only where the report computed them, at each
   cohort's own budget; elsewhere they read "—". The Jev-only rankings (RRF + Jev, top 100/200)
   stay on the full evidence page, except where the pre-registered test names one. */
import React, { useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, Check, ChevronDown, Download, HelpCircle, Monitor, Moon, Sun, X } from "lucide-react";
import { Key, Seg, SortTable, TipProvider, linear, logScale, useTip, useTipProps, useWidth } from "./resultsCharts";
import { ciPct, ciPts, exploratory, findings, gainByGroup, halfBudget, includesZero, int, kTokens, leaderboardAt, ms, paired, pct, pts, pval } from "./resultsModel";
import { loadChange } from "./resultsSource";
import "./summary.css";

const HIDE = ["hybrid@100", "hybrid@200"];
const TOP = 5;
const SMALL = 15;
const COMBO = "ppr_jev";
const short = (l) => (l || "").replace("BM25 + semantic (RRF)", "BM25 + semantic").replace(" (native)", "");
const money = (v) => (v == null ? "—" : v === 0 ? "$0" : "$" + v.toFixed(4));
const signed = (v, d = 1) => (v == null ? "—" : (v >= 0 ? "+" : "−") + Math.abs(v * 100).toFixed(d));
const sec = (v) => (v == null ? "—" : v >= 10000 ? Math.round(v / 1000) + "\u00a0s" : ms(v));
const pv = (p) => (p == null ? "—" : pval(p).startsWith("<") ? `p ${pval(p)}` : `p = ${pval(p)}`);
const shortId = (id) => id.split("__").pop();

/* The combination is aqua, the chosen baseline blue, everything else grey, on every chart. */
const useColors = (base) => useMemo(() => {
  const tone = (s) => (s === COMBO ? "s3" : s === base ? "s1" : "other");
  return { tone, fill: (s) => `cr-fill-${tone(s)}`, stroke: (s) => `var(--cr-${tone(s)})` };
}, [base]);

/* The strategies no other strategy beats on both found and time. */
function frontier(rows, t) {
  const out = [];
  let best = -1;
  for (const r of [...rows].filter((r) => r[t] != null).sort((a, b) => a[t] - b[t]))
    if (r.recall > best) {
      out.push(r);
      best = r.recall;
    }
  return out;
}

function Card({ id, title, side, children, foot }) {
  return (
    <section className="cr-panel cs-card" id={id} aria-labelledby={id + "-h"}>
      <header className="cs-card-head">
        <h3 id={id + "-h"}>{title}</h3>
        {side}
      </header>
      {children}
      {foot && <footer className="cr-panel-foot">{foot}</footer>}
    </section>
  );
}

function Axis({ x, y, children, rotate }) {
  return (
    <text x={x} y={y} textAnchor="middle" className="cs-axis" transform={rotate ? `rotate(-90 ${x} ${y})` : undefined}>
      {children}
    </text>
  );
}

/* -- Headline numbers: one figure and one line each; the rest in a popover ---------------------- */
function Tile({ hero, value, label, info, children }) {
  const tip = useTip();
  const props = useTipProps();
  return (
    <div className={"cs-tile" + (hero ? " cs-hero" : "")} onPointerMove={(e) => tip.at(e.clientX, e.clientY, info)} onPointerLeave={tip.hide}>
      <b>{value}</b>
      <span>{label}</span>
      {children}
      <span className="cs-q" {...props(info, `Details: ${label}`)}>
        <HelpCircle aria-hidden="true" />
      </span>
    </div>
  );
}

/* -- Leaderboard ------------------------------------------------------------------------------ */
function Board({ scope, rows, added, vs, colors, baseLabel }) {
  const tip = useTipProps();
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, TOP);
  let rank = 0;
  return (
    <section className="cr-panel cs-card" id="cs-board" aria-labelledby="cs-board-h">
      <header className="cs-card-head">
        <h3 id="cs-board-h">Leaderboard</h3>
      </header>
      <div className="cs-scroll">
        <table className="cs-board">
          <colgroup>
            <col className="cs-c-rank" />
            <col className="cs-c-name" />
            <col />
            <col className="cs-c-num" />
            <col className="cs-c-num" />
            <col className="cs-c-num" />
            <col className="cs-c-time" />
            <col className="cs-c-num" />
          </colgroup>
          <thead>
            <tr>
              <th className="cs-rank">#</th>
              <th className="cs-left">Strategy</th>
              <th className="cs-left">Found ↑ · 95% CI</th>
              <th>vs {baseLabel}</th>
              <th>Cross-file</th>
              <th>Precision</th>
              <th>Time p50 · p95</th>
              <th>API $ / change</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => {
              const late = added.includes(r.s);
              const v = vs(r.s);
              return (
                <tr key={r.s} className={(r.s === COMBO ? "cs-top" : "") + (late ? " cs-late" : "")}>
                  <td className="cs-rank">{late ? "–" : ++rank}</td>
                  <td className="cs-left cs-name">
                    {short(r.label)}
                    {late && (
                      <span className="cr-tag cr-tag-explore" title="Designed after this set's results were seen, so unranked here; its real test is the held-out set">
                        post hoc
                      </span>
                    )}
                  </td>
                  <td className="cs-left">
                    <span className="cs-cell">
                      <span className="cs-track" {...tip({ title: r.label, rows: [{ value: pct(r.recall), label: `95% CI ${ciPct(r.ci)}` }, { value: int(r.n), label: "changes" }] }, `${r.label}: ${pct(r.recall)}, 95% CI ${ciPct(r.ci)}`)}>
                        <i className={colors.fill(r.s)} style={{ width: r.recall * 100 + "%" }} />
                        {r.ci && <u className="cs-whisker" style={{ left: r.ci[0] * 100 + "%", width: (r.ci[1] - r.ci[0]) * 100 + "%" }} />}
                      </span>
                      <b>{pct(r.recall)}</b>
                    </span>
                  </td>
                  <td
                    className={!v ? "cs-ref" : v.ci && includesZero(v.ci) ? "cs-ns" : ""}
                    {...(v
                      ? tip(
                          {
                            title: `${short(r.label)} − ${baseLabel}`,
                            rows: [
                              { value: pts(v.delta), label: v.ci ? `95% CI ${ciPts(v.ci)}` : `95% CI — (computed at ${kTokens(scope.home)} only)` },
                              { value: `${v.wins} / ${v.losses} / ${v.ties}`, label: "won / lost / tied" },
                              { value: int(v.n), label: "changes" },
                            ],
                          },
                          `${r.label} minus ${baseLabel}: ${pts(v.delta)}`,
                        )
                      : {})}
                  >
                    {v ? signed(v.delta) : "base"}
                  </td>
                  <td>{pct(r.outside)}</td>
                  <td>{pct(r.token_precision)}</td>
                  <td className="cs-time">
                    {sec(r.p50)} <span>· {sec(r.p95)}</span>
                  </td>
                  <td>{money(r.cost)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <footer className="cs-board-foot">
        {rows.length > TOP && (
          <button type="button" className="cs-more" aria-expanded={all} onClick={() => setAll(!all)}>
            <ChevronDown aria-hidden="true" className={all ? "cs-flip" : ""} />
            {all ? `Show top ${TOP}` : `Show all ${rows.length} strategies`}
          </button>
        )}
        <details className="cs-defs">
          <summary>Metric definitions</summary>
          <dl>
            <dt>Found</dt>
            <dd>Share of needed code (ContextBench gold spans outside the diff) at least half inside the {kTokens(scope.budget)}-token context. Whisker: 95% CI, resampling whole repositories.</dd>
            <dt>vs {baseLabel}</dt>
            <dd>Mean per-change difference in points, on the changes both were scored on. Grey when its 95% CI includes 0; the report computes that interval at {kTokens(scope.home)} only.</dd>
            <dt>Cross-file</dt>
            <dd>Found, counting only needed code in files the change does not touch.</dd>
            <dt>Precision</dt>
            <dd>Share of context tokens that are needed code.</dd>
            <dt>Time</dt>
            <dd>Retrieval per change, median and 95th percentile. The tail is building the code graph for large repositories.</dd>
            <dt>API $</dt>
            <dd>Jev API spend per change. Compute is not priced.</dd>
          </dl>
        </details>
      </footer>
    </section>
  );
}

/* -- Tab 1: trade-off and budgets --------------------------------------------------------------- */
function Tradeoff({ rows, colors }) {
  const tip = useTipProps();
  const [t, setT] = useState("p50");
  const [ref, w] = useWidth(520);
  const H = 300,
    m = { l: 54, r: 16, t: 16, b: 46 };
  const front = frontier(rows, t);
  const onFront = new Set(front.map((r) => r.s));
  const x = logScale(100, t === "p50" ? 20000 : 300000, m.l, w - m.r);
  const y = linear(0, 0.75, H - m.b, m.t);
  const ticks = t === "p50" ? [100, 300, 1000, 3000, 10000] : [100, 1000, 10000, 100000];
  return (
    <Card
      id="cs-trade"
      title="Found vs time per change"
      side={
        <Seg
          label="Time"
          hideLabel
          value={t}
          onChange={setT}
          options={[
            ["p50", "Typical", "Median retrieval time"],
            ["p95", "Slowest 5%", "95th percentile: mostly building the code graph on large repositories"],
          ]}
        />
      }
      foot={
        <span className="cs-legend">
          <Key tone="s3" shape="dot">PPR + Jev</Key>
          <Key tone="s1" shape="dot">Baseline</Key>
          <Key tone="other" shape="dot">Others</Key>
          <span className="cs-legend-line">Frontier</span>
        </span>
      }
    >
      <div ref={ref} className="cs-svgwrap">
        <svg width={w} height={H} role="img" aria-label="Scatter of needed code found against retrieval time per change">
          {[0, 0.2, 0.4, 0.6].map((v) => (
            <g key={v}>
              <line x1={m.l} x2={w - m.r} y1={y(v)} y2={y(v)} className="cs-gridline" />
              <text x={m.l - 8} y={y(v) + 4} textAnchor="end" className="cs-tick">
                {v * 100}%
              </text>
            </g>
          ))}
          {ticks.map((v) => (
            <text key={v} x={x(v)} y={H - m.b + 18} textAnchor="middle" className="cs-tick">
              {sec(v).replace(".0", "")}
            </text>
          ))}
          <Axis x={(m.l + w - m.r) / 2} y={H - 6}>
            {t === "p50" ? "Median" : "95th-percentile"} retrieval time per change (log scale)
          </Axis>
          <Axis x={14} y={(m.t + H - m.b) / 2} rotate>
            Needed code found
          </Axis>
          <text x={m.l + 6} y={m.t + 4} className="cs-better">
            ↖ better
          </text>
          <polyline className="cs-front" points={front.map((r) => `${x(r[t])},${y(r.recall)}`).join(" ")} />
          {[...rows]
            .filter((r) => r[t] != null)
            .sort((a, b) => (colors.tone(b.s) === "other") - (colors.tone(a.s) === "other"))
            .map((r) => {
              const cx = x(r[t]),
                cy = y(r.recall),
                named = onFront.has(r.s) || colors.tone(r.s) !== "other";
              const left = cx > w - 130;
              return (
                <g key={r.s} {...tip({ title: r.label, rows: [{ value: pct(r.recall), label: "found" }, { value: ms(r.p50), label: "median" }, { value: sec(r.p95), label: "95th percentile" }] }, `${r.label}: ${pct(r.recall)}, ${sec(r[t])}`)} className="cs-pt">
                  <circle cx={cx} cy={cy} r="12" fill="transparent" />
                  <circle cx={cx} cy={cy} r="6" style={{ fill: colors.stroke(r.s) }} className="cs-dot" />
                  {named && (
                    <text x={left ? cx - 11 : cx + 11} y={cy + 4} textAnchor={left ? "end" : "start"} className={"cs-plabel" + (r.s === COMBO ? " cs-strong" : "")}>
                      {short(r.label)}
                    </text>
                  )}
                </g>
              );
            })}
        </svg>
      </div>
    </Card>
  );
}

function Budgets({ report, cohort, budget, base, baseLabel, colors }) {
  const tip = useTipProps();
  const [ref, w] = useWidth(420);
  const H = 300,
    m = { l: 54, r: 112, t: 14, b: 46 };
  const L = cohort.leaderboard;
  const S = cohort.strategies.filter((s) => !HIDE.includes(s));
  const B = report.budgets;
  const at = (s, b) => L[s].budgets[b].recall;
  const x = (i) => m.l + (i / (B.length - 1)) * (w - m.l - m.r);
  const y = linear(0, 0.8, H - m.b, m.t);
  const main = (s) => colors.tone(s) !== "other";
  const ends = S.filter(main)
    .map((s) => ({ s, y: y(at(s, B.at(-1)).mean) }))
    .sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + 15);
  const half = halfBudget(report, cohort.key, COMBO, base);
  const sel = B.indexOf(String(budget));
  return (
    <Card
      id="cs-budget"
      title="By context budget"
      side={
        half.length > 0 && (
          <span className="cs-badge" title="Means, rounded to 0.1 pt">
            {half.map((h) => (
              <span key={h.small}>
                Half the tokens: {kTokens(h.small)} {Math.round(h.a * 1000) > Math.round(h.b * 1000) ? "beats" : "matches"} {baseLabel} at {kTokens(h.big)} · {pct(h.a)} vs {pct(h.b)}
              </span>
            ))}
          </span>
        )
      }
      foot={
        <span className="cs-legend">
          <Key tone="s3" shape="line">PPR + Jev</Key>
          <Key tone="s1" shape="line">{baseLabel}</Key>
          <Key tone="other" shape="line">Others</Key>
          <span>Bars: 95% CI</span>
        </span>
      }
    >
      <div ref={ref} className="cs-svgwrap">
        <svg width={w} height={H} role="img" aria-label="Needed code found at each context budget">
          {sel >= 0 && <rect x={Math.max(m.l, x(sel) - 22)} y={m.t} width={Math.min(x(sel) + 22, w - m.r) - Math.max(m.l, x(sel) - 22)} height={H - m.b - m.t} className="cs-sel" />}
          {[0, 0.2, 0.4, 0.6, 0.8].map((v) => (
            <g key={v}>
              <line x1={m.l} x2={w - m.r} y1={y(v)} y2={y(v)} className="cs-gridline" />
              <text x={m.l - 8} y={y(v) + 4} textAnchor="end" className="cs-tick">
                {Math.round(v * 100)}%
              </text>
            </g>
          ))}
          {B.map((b, i) => (
            <text key={b} x={x(i)} y={H - m.b + 18} textAnchor="middle" className={"cs-tick" + (i === sel ? " cs-tick-on" : "")}>
              {kTokens(b)}
            </text>
          ))}
          <Axis x={(m.l + w - m.r) / 2} y={H - 6}>
            Context budget (tokens)
          </Axis>
          <Axis x={14} y={(m.t + H - m.b) / 2} rotate>
            Needed code found
          </Axis>
          {[...S]
            .sort((a, b) => main(a) - main(b))
            .map((s) => (
              <g key={s}>
                <polyline className={"cs-line" + (main(s) ? "" : " cs-line-dim")} style={{ stroke: colors.stroke(s) }} points={B.map((b, i) => `${x(i)},${y(at(s, b).mean)}`).join(" ")} />
                {B.map((b, i) => {
                  const r = at(s, b);
                  return (
                    <g key={b} {...tip({ title: `${report.labels[s]} · ${kTokens(b)}`, rows: [{ value: pct(r.mean), label: r.cluster_ci ? `95% CI ${ciPct(r.cluster_ci)}` : "found" }] }, `${report.labels[s]} at ${kTokens(b)}: ${pct(r.mean)}`)} className="cs-pt">
                      {main(s) && r.cluster_ci && <line x1={x(i)} x2={x(i)} y1={y(r.cluster_ci[0])} y2={y(r.cluster_ci[1])} className="cs-ci" style={{ stroke: colors.stroke(s) }} />}
                      <circle cx={x(i)} cy={y(r.mean)} r="11" fill="transparent" />
                      <circle cx={x(i)} cy={y(r.mean)} r={main(s) ? 4.5 : 3} style={{ fill: colors.stroke(s) }} className="cs-dot" />
                    </g>
                  );
                })}
              </g>
            ))}
          {ends.map((e) => (
            <text key={e.s} x={w - m.r + 10} y={e.y + 4} className={"cs-plabel" + (e.s === COMBO ? " cs-strong" : "")}>
              {short(report.labels[e.s])} {pct(at(e.s, B.at(-1)).mean, 0)}
            </text>
          ))}
        </svg>
      </div>
    </Card>
  );
}

/* -- Tab 2: where the gain comes from, failure modes, subgroups --------------------------------- */
function Why({ a, b, baseLabel }) {
  const tip = useTipProps();
  const rows = [
    { key: "inside", label: "In edited files", n: a.inside_n, from: b.inside, to: a.inside },
    { key: "outside", label: "In other files", n: a.outside_n, from: b.outside, to: a.outside },
  ];
  return (
    <div className="cs-dumbbells">
      {rows.map((r) => (
        <div key={r.key} className="cs-db">
          <span className="cs-db-label">
            {r.label}
            <small>n = {int(r.n)}</small>
          </span>
          <span className="cs-db-track" {...tip({ title: `${r.label} · ${int(r.n)} changes`, rows: [{ value: pct(r.from), label: baseLabel }, { value: pct(r.to), label: "PPR + Jev" }] }, `${r.label}: ${baseLabel} ${pct(r.from)}, PPR + Jev ${pct(r.to)}`)}>
            <u style={{ left: Math.min(r.from, r.to) * 100 + "%", width: Math.abs(r.to - r.from) * 100 + "%" }} />
            <i className="cr-fill-s1" style={{ left: r.from * 100 + "%" }} />
            <i className="cr-fill-s3" style={{ left: r.to * 100 + "%" }} />
            <small style={{ left: r.from * 100 + "%" }} className="cs-db-from">
              {pct(r.from, 0)}
            </small>
            <small style={{ left: r.to * 100 + "%" }} className="cs-db-to">
              {pct(r.to, 0)}
            </small>
          </span>
          <b className="cs-db-gain">{pts(r.to - r.from, 0)}</b>
        </div>
      ))}
    </div>
  );
}

const MODES = [
  ["found", "Found", "found"],
  ["missed_ranking", "Ranked too low", "ranking"],
  ["missed_budget", "Did not fit the budget", "budget"],
  ["missed_discovery", "Not in the candidate set", "discovery"],
];

function Failures({ cohort, base, baseLabel }) {
  const tip = useTipProps();
  const [part, setPart] = useState("all");
  const list = [
    [COMBO, "PPR + Jev"],
    [base, baseLabel],
  ].filter(([s]) => cohort.losses?.[s]?.[part]);
  if (!list.length) return <p className="cs-empty">—</p>;
  return (
    <div className="cs-fail">
      <div className="cs-fail-head">
        <span className="cs-sub">Where needed code ends up · {kTokens(cohort.budget)}</span>
        <Seg
          label="Needed code"
          hideLabel
          value={part}
          onChange={setPart}
          options={[
            ["all", "All", "All needed code"],
            ["outside", "Other files", "Needed code in files the change does not touch"],
          ]}
        />
      </div>
      {list.map(([s, label]) => {
        const l = cohort.losses[s][part];
        return (
          <div key={s} className="cs-stack-row">
            <span className="cs-stack-name">{label}</span>
            <span className="cs-stack">
              {MODES.map(([k, name, tone]) =>
                l[k] > 0 ? (
                  <i key={k} className={`cr-fill-${tone}`} style={{ width: l[k] * 100 + "%" }} {...tip({ title: `${label} · ${name}`, rows: [{ value: pct(l[k]), label: `of needed code, ${int(l.instances)} changes` }] }, `${label}, ${name}: ${pct(l[k])}`)}>
                    {l[k] >= 0.08 && <em>{pct(l[k], 0)}</em>}
                  </i>
                ) : null,
              )}
            </span>
          </div>
        );
      })}
      <span className="cs-legend">
        {MODES.map(([k, name, tone]) => (
          <Key key={k} tone={tone}>
            {name}
          </Key>
        ))}
      </span>
    </div>
  );
}

function Forest({ groups, overall, baseLabel }) {
  const tip = useTipProps();
  const all = [...groups.language, ...groups.size];
  const lo = Math.min(-0.1, ...all.map((g) => g.d)),
    hi = Math.max(0.2, ...all.map((g) => g.d));
  const pos = (v) => ((v - lo) / (hi - lo)) * 100 + "%";
  return (
    <div className="cs-forest">
      {[
        ["Language", groups.language],
        ["Change size (tokens)", groups.size],
      ].map(([name, list]) => (
        <div key={name} className="cs-fg">
          <p className="cs-fg-h">{name}</p>
          {list.map((g) => (
            <div key={g.label} className={"cs-fr" + (g.n < SMALL ? " cs-small" : "")}>
              <span className="cs-fr-label">{g.label}</span>
              <span className="cs-fr-n">{int(g.n)}</span>
              <span className="cs-fr-track" {...tip({ title: `${g.label} · ${int(g.n)} changes, ${g.repos} repos`, rows: [{ value: pct(g.a), label: "PPR + Jev" }, { value: pct(g.b), label: baseLabel }, { value: pts(g.d), label: "difference · 95% CI —" }] }, `${g.label}: ${pts(g.d)}, ${g.n} changes`)}>
                <u className="cs-zero" style={{ left: pos(0) }} />
                <u className="cs-overall" style={{ left: pos(overall) }} />
                <i className={g.d >= 0 ? "cr-fill-s3" : "cr-fill-other"} style={{ left: pos(g.d) }} />
              </span>
              <span className="cs-fr-v">{signed(g.d)}</span>
            </div>
          ))}
        </div>
      ))}
      <div className="cs-fr cs-fr-axis" aria-hidden="true">
        <span />
        <span className="cs-fr-n">n</span>
        <span className="cs-fr-track">
          <em style={{ left: pos(0) }}>0</em>
          <em style={{ left: pos(0.1) }}>+10</em>
          <em style={{ left: pos(0.2) }}>+20 pts</em>
        </span>
        <span />
      </div>
    </div>
  );
}

/* -- Tab 3: the changes themselves ----------------------------------------------------------- */
function Cases({ pair, baseLabel, filter, setFilter, open }) {
  const sets = {
    losses: { label: "Losses", rows: pair.rows.filter((r) => r.d < 0).sort((x, y) => x.d - y.d) },
    wins: { label: "Wins", rows: pair.rows.filter((r) => r.d > 0).sort((x, y) => y.d - x.d) },
    zero: { label: "Zero-hit", rows: pair.rows.filter((r) => r.a === 0).sort((x, y) => y.b - x.b) },
    all: { label: "All", rows: [...pair.rows].sort((x, y) => x.d - y.d) },
  };
  const cur = sets[filter] || sets.losses;
  return (
    <div className="cs-cases">
      <div className="cs-pills" role="group" aria-label="Show changes">
        {Object.entries(sets).map(([k, v]) => (
          <button key={k} type="button" aria-pressed={k === filter} onClick={() => setFilter(k)}>
            <b>{int(v.rows.length)}</b> {v.label}
          </button>
        ))}
      </div>
      <div className="cs-case-list">
        <table className="cs-board cs-case-table">
          <colgroup>
            <col />
            <col className="cs-c-num" />
            <col className="cs-c-num" />
            <col className="cs-c-num" />
            <col className="cs-c-num" />
            <col className="cs-c-num" />
          </colgroup>
          <thead>
            <tr>
              <th className="cs-left">Change</th>
              <th className="cs-left">Language</th>
              <th>Size</th>
              <th>PPR + Jev</th>
              <th>{baseLabel}</th>
              <th>Difference</th>
            </tr>
          </thead>
          <tbody>
            {cur.rows.map((r) => (
              <tr key={r.id} className="cs-case" tabIndex={0} onClick={() => open(r)} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), open(r))}>
                <td className="cs-left cs-name">
                  {r.repo} <span className="cs-id">{shortId(r.id)}</span>
                </td>
                <td className="cs-left">{r.language}</td>
                <td>{int(r.changed_tokens)}</td>
                <td>{pct(r.a, 0)}</td>
                <td>{pct(r.b, 0)}</td>
                <td className={r.d < 0 ? "cs-neg" : r.d > 0 ? "cs-posv" : "cs-ns"}>{signed(r.d, 0)}</td>
              </tr>
            ))}
            {!cur.rows.length && (
              <tr>
                <td colSpan={6} className="cs-left cs-ns">
                  No changes
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Drawer({ row, run, budget, base, baseLabel, link, close }) {
  const [data, setData] = useState(null),
    [error, setError] = useState("");
  const shut = useRef(null);
  useEffect(() => {
    setData(null);
    setError("");
    const ctl = new AbortController();
    loadChange(run, row.id, ctl.signal)
      .then(setData)
      .catch((e) => !ctl.signal.aborted && setError(e.message));
    return () => ctl.abort();
  }, [run, row.id]);
  useEffect(() => {
    shut.current?.focus();
    const key = (e) => e.key === "Escape" && close();
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, [close]);

  let body = error ? <p className="cs-ns">{error}</p> : <p className="cs-ns">Loading…</p>;
  if (data) {
    const A = data.strategies[COMBO],
      Bs = data.strategies[base];
    const sa = A?.selected[budget] || { ids: [], found: [] },
      sb = Bs?.selected[budget] || { ids: [], found: [] };
    const needed = data.gold.map((g, i) => ({ ...g, i })).filter((g) => !g.given);
    const place = (g) => `${g.path}:${g.start}–${g.end}`;
    const why = (s, g) => (s?.selected[budget]?.found[g.i] ? "found" : !g.discovered ? "not in candidates" : s?.ranks[g.i] ? `ranked ${int(s.ranks[g.i])}` : "not ranked");
    const ia = new Set(sa.ids),
      ib = new Set(sb.ids);
    const groups = [
      ["Only PPR + Jev", sa.ids.filter((i) => !ib.has(i))],
      [`Only ${baseLabel}`, sb.ids.filter((i) => !ia.has(i))],
      ["Both", sa.ids.filter((i) => ib.has(i))],
    ];
    const frag = (i) => data.fragments[i] || {};
    body = (
      <>
        <section>
          <h4>Edited files</h4>
          <ul className="cs-files">
            {data.modified.map((f) => (
              <li key={f}>{f}</li>
            ))}
          </ul>
        </section>
        <section>
          <h4>
            Needed code · {needed.length} span{needed.length === 1 ? "" : "s"}
          </h4>
          <table className="cs-gold">
            <thead>
              <tr>
                <th className="cs-left">Span</th>
                <th>PPR + Jev</th>
                <th>{baseLabel}</th>
              </tr>
            </thead>
            <tbody>
              {needed.map((g) => (
                <tr key={g.i}>
                  <td className="cs-left" title={place(g)}>
                    {place(g)}
                    {!g.changed_file && <span className="cs-xfile">other file</span>}
                  </td>
                  {[A, Bs].map((s, k) => {
                    const w = why(s, g);
                    return (
                      <td key={k} className={w === "found" ? "cs-hit" : "cs-miss"}>
                        {w === "found" ? <Check aria-label="found" /> : w}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </section>
        <section>
          <h4>Retrieved context · {kTokens(budget)}</h4>
          {groups.map(([name, ids]) => (
            <details key={name} open={name !== "Both"} className="cs-ctx">
              <summary>
                {name} <span>{ids.length} fragments · {int(ids.reduce((n, i) => n + (frag(i).tokens || 0), 0))} tokens · {ids.filter((i) => frag(i).relevant).length} needed</span>
              </summary>
              <ul>
                {ids.map((i) => (
                  <li key={i} className={frag(i).relevant ? "cs-rel" : ""}>
                    <span>{frag(i).symbol || i}</span>
                    <small>
                      {frag(i).path}:{frag(i).start}–{frag(i).end} · {int(frag(i).tokens)} tok{frag(i).relevant ? " · needed" : ""}
                    </small>
                  </li>
                ))}
              </ul>
            </details>
          ))}
        </section>
      </>
    );
  }
  return (
    <div className="cs-drawer-wrap" onClick={(e) => e.target === e.currentTarget && close()}>
      <aside className="cs-drawer" role="dialog" aria-modal="true" aria-labelledby="cs-drawer-h">
        <header>
          <div>
            <p className="cs-sub">
              {row.language} · {int(row.changed_tokens)} changed tokens
            </p>
            <h3 id="cs-drawer-h">
              {row.repo} <span className="cs-id">{shortId(row.id)}</span>
            </h3>
            <p className="cs-drawer-score">
              PPR + Jev <b>{pct(row.a, 0)}</b> · {baseLabel} <b>{pct(row.b, 0)}</b> · <b className={row.d < 0 ? "cs-neg" : row.d > 0 ? "cs-posv" : ""}>{signed(row.d, 0)} pts</b>
            </p>
          </div>
          <button ref={shut} type="button" className="cs-close" aria-label="Close" onClick={close}>
            <X aria-hidden="true" />
          </button>
        </header>
        <div className="cs-drawer-body">{body}</div>
        <footer>
          <a {...link}>
            Open the full inspector <ArrowRight aria-hidden="true" />
          </a>
        </footer>
      </aside>
    </div>
  );
}

/* -- Page ------------------------------------------------------------------------------------ */
export default function ResultsSummary({ report, theme, setTheme, details, changeLink }) {
  const f = useMemo(() => findings(report), [report]);
  const C = f.conf;
  const sets = useMemo(() => {
    const out = [];
    if (C) out.push({ key: "confirmation", name: "Held-out test", run: report.confirmation?.fingerprint, added: [] });
    out.push({ key: "validation", name: "Development", run: report.rescore?.fingerprint || report.fingerprint, added: exploratory(report, "validation") });
    return out.map((s) => ({ ...s, n: report.cohorts[s.key].with_context }));
  }, [report, C]);
  const [dataset, setDataset] = useState(sets[0].key);
  const set = sets.find((s) => s.key === dataset) || sets[0];
  const cohort = report.cohorts[set.key];
  const [budget, setBudget] = useState(String(cohort.budget));
  const [base, setBase] = useState("ppr");
  const [tab, setTab] = useState("trade");
  const [filter, setFilter] = useState("losses");
  const [open, setOpen] = useState(null);
  const tabsRef = useRef(null);

  const lb = useMemo(() => leaderboardAt(report, set.key, budget, HIDE), [report, set.key, budget]);
  const rows = lb.rows;
  const bases = rows.filter((r) => r.s !== COMBO).map((r) => r.s);
  const baseKey = bases.includes(base) ? base : bases.includes("ppr") ? "ppr" : bases[0];
  const baseLabel = short(report.labels[baseKey]);
  const colors = useColors(baseKey);
  const atHome = String(budget) === String(cohort.budget);
  const pair = useMemo(() => paired(report, set.key, COMBO, baseKey, budget), [report, set.key, baseKey, budget]);
  const vs = (s) => {
    if (s === baseKey) return null;
    const p = paired(report, set.key, s, baseKey, budget);
    const r = atHome ? cohort.pairwise[`${s}|${baseKey}`] : null;
    return { ...p, ci: r?.cluster_ci || null, p: r?.p ?? null, repos: r?.repositories };
  };
  const combo = rows.find((r) => r.s === COMBO);
  const baseRow = rows.find((r) => r.s === baseKey);
  const report8 = atHome ? cohort.pairwise[`${COMBO}|${baseKey}`] : null;
  const graph = cohort.leaderboard[COMBO]?.phases?.graph_build;
  const groups = useMemo(() => gainByGroup(pair), [pair]);
  const repos = new Set(report.instances.map((i) => i.repo)).size;
  const frozen = (report.confirmation?.frozen?.frozen_at || "").slice(0, 10);
  const tests = C ? [["PPR", C.vsPpr], ["Jev top 200", C.vsH200]] : [];
  const lift = C && C.ppr.outside > 0 ? C.combo.outside / C.ppr.outside : null;

  const showLosses = () => {
    setTab("cases");
    setFilter("losses");
    requestAnimationFrame(() => tabsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }));
  };
  const TABS = [
    ["trade", "Trade-offs & budgets"],
    ["groups", "Subgroups & failure modes"],
    ["cases", "Case explorer"],
  ];

  return (
    <div className="cr cs">
      <TipProvider>
        <header className="cs-head">
          <div>
            <p className="cr-eyebrow">Context-retrieval benchmark</p>
            <h1>{lift >= 2 ? "PPR + Jev more than doubles the cross-file code a reviewer gets" : "PPR + Jev finds the most code a reviewer needs"}</h1>
            {C && (
              <p className="cs-lede">
                Needed code in other files: <b>{pct(C.ppr.outside, 0)}</b> with PPR → <b>{pct(C.combo.outside, 0)}</b> with PPR + Jev, on {int(C.C.with_context)} held-out changes
              </p>
            )}
          </div>
          <div className="cs-head-side">
            {C && <Status C={C} tests={tests} frozen={frozen} />}
            <Seg
              label="Theme"
              hideLabel
              value={theme}
              onChange={setTheme}
              options={[
                ["auto", <Monitor key="a" aria-label="Match system" />, "Match system"],
                ["light", <Sun key="l" aria-label="Light" />, "Light"],
                ["dark", <Moon key="d" aria-label="Dark" />, "Dark"],
              ]}
            />
          </div>
        </header>

        <div className="cs-scope" role="region" aria-label="Scope">
          <label>
            <span>Dataset</span>
            <select
              value={set.key}
              onChange={(e) => {
                setDataset(e.target.value);
                setBudget(String(report.cohorts[e.target.value].budget));
                setOpen(null);
              }}
            >
              {sets.map((s) => (
                <option key={s.key} value={s.key}>
                  {s.name} · {int(s.n)} changes
                </option>
              ))}
            </select>
          </label>
          <div className="cs-scope-seg">
            <span>Budget</span>
            <Seg label="Budget" hideLabel value={String(budget)} onChange={setBudget} options={report.budgets.map((b) => [String(b), kTokens(b), `${kTokens(b)} tokens of context`])} />
          </div>
          <label>
            <span>Baseline</span>
            <select value={baseKey} onChange={(e) => setBase(e.target.value)}>
              {bases.map((s) => (
                <option key={s} value={s}>
                  {short(report.labels[s])}
                </option>
              ))}
            </select>
          </label>
          <span className="cs-scope-meta">
            {repos} repositories · {int(report.evaluated)} changes in all{set.added.includes(COMBO) ? " · PPR + Jev is post hoc on this set" : ""}
          </span>
        </div>

        {combo && (
          <div className="cs-tiles">
            <Tile
              hero
              value={pct(combo.recall)}
              label="of needed code found"
              info={{
                title: "PPR + Jev · needed code found",
                rows: [
                  { value: ciPct(combo.ci) || "—", label: "95% CI, resampling repositories" },
                  { value: int(combo.n), label: "changes" },
                ],
                note: set.added.includes(COMBO) ? "Post hoc on this set: designed after seeing it." : undefined,
              }}
            />
            <Tile
              value={pts(pair.delta)}
              label={`vs ${baseLabel}`}
              info={{
                title: `PPR + Jev − ${baseLabel}, per change`,
                rows: [
                  { value: report8 ? ciPts(report8.cluster_ci) : "—", label: "95% CI" },
                  { value: report8 ? pv(report8.p).replace("p ", "") : "—", label: "p-value" },
                  { value: int(pair.n), label: `changes${report8 ? ` · ${report8.repositories} repos` : ""}` },
                ],
                note: atHome ? undefined : `Interval and p-value are computed at ${kTokens(cohort.budget)} only.`,
              }}
            />
            <Tile
              value={
                <>
                  {pair.wins} /{" "}
                  <button type="button" className="cs-loss" onClick={showLosses} title="Show these changes">
                    {pair.losses}
                  </button>{" "}
                  / {pair.ties}
                </>
              }
              label={`changes won / lost / tied vs ${baseLabel}`}
              info={{ title: "Per change, exact comparison", rows: [{ value: int(pair.n), label: "changes" }], note: "Select the losses to open them in the case explorer." }}
            />
            <Tile
              value={money(combo.cost)}
              label="API cost per change"
              info={{
                title: "PPR + Jev · cost and time",
                rows: [
                  { value: ms(combo.p50), label: "typical retrieval (median)" },
                  { value: sec(combo.p95), label: "slowest 5% (p95)" },
                  { value: graph ? sec(graph.p95) : "—", label: "of which code-graph build, p95" },
                ],
                note: "The tail is building the code graph for large repositories. Compute is not priced.",
              }}
            >
              <span className="cs-split">
                <span>
                  <b>{ms(combo.p50)}</b> typical
                </span>
                <span>
                  <b>{sec(combo.p95)}</b> slowest 5% · graph build
                </span>
              </span>
            </Tile>
          </div>
        )}

        <Board scope={{ budget, home: cohort.budget }} rows={rows} added={set.added} vs={vs} colors={colors} baseLabel={baseLabel} />

        <div className="cs-tabs" ref={tabsRef}>
          <div className="cs-tablist" role="tablist" aria-label="Deeper views">
            {TABS.map(([k, name]) => (
              <button key={k} type="button" role="tab" id={`cs-tab-${k}`} aria-selected={tab === k} aria-controls={`cs-pane-${k}`} onClick={() => setTab(k)}>
                {name}
              </button>
            ))}
          </div>
          <div role="tabpanel" id={`cs-pane-${tab}`} aria-labelledby={`cs-tab-${tab}`} className="cs-pane">
            {tab === "trade" && (
              <div className="cs-grid">
                <Tradeoff rows={rows} colors={colors} />
                <Budgets report={report} cohort={cohort} budget={budget} base={baseKey} baseLabel={baseLabel} colors={colors} />
              </div>
            )}
            {tab === "groups" && combo && baseRow && (
              <div className="cs-grid">
                <Card
                  id="cs-why"
                  title="Where the gain comes from"
                  foot={
                    <span className="cs-legend">
                      <Key tone="s1" shape="dot">{baseLabel}</Key>
                      <Key tone="s3" shape="dot">PPR + Jev</Key>
                    </span>
                  }
                >
                  <Why a={combo} b={baseRow} baseLabel={baseLabel} />
                  <Failures cohort={cohort} base={baseKey} baseLabel={baseLabel} />
                </Card>
                <Card
                  id="cs-forest"
                  title={`Gain vs ${baseLabel}, by group`}
                  foot={
                    <span className="cs-legend">
                      <span className="cs-legend-line">Overall {pts(pair.delta)}</span>
                      <span>Faded: n &lt; {SMALL}</span>
                      <span>95% CI per group: — (not in the report)</span>
                    </span>
                  }
                >
                  <Forest groups={groups} overall={pair.delta} baseLabel={baseLabel} />
                </Card>
              </div>
            )}
            {tab === "cases" && (
              <Card id="cs-cases" title="Changes">
                <Cases pair={pair} baseLabel={baseLabel} filter={filter} setFilter={setFilter} open={setOpen} />
              </Card>
            )}
          </div>
        </div>

        {open && (
          <Drawer
            row={open}
            run={set.run}
            budget={String(budget)}
            base={baseKey}
            baseLabel={baseLabel}
            link={changeLink(open.id, set.key, String(budget), COMBO)}
            close={() => setOpen(null)}
          />
        )}

        <footer className="cs-foot">
          <span>Gold: ContextBench, annotated for fixing issues, not reviewing</span>
          {set.run && <span>Run {set.run}</span>}
          <a className="cs-quiet" href={details.data} download="context-retrieval-results.json">
            <Download aria-hidden="true" /> Data
          </a>
          <a href={details.href} onClick={details.onClick}>
            Full evidence <ArrowRight aria-hidden="true" />
          </a>
        </footer>
      </TipProvider>
    </div>
  );
}

/* The pre-registered test, as one pill; both comparisons and the rule in its popover. */
function Status({ C, tests, frozen }) {
  const tip = useTipProps();
  const worst = Math.max(...tests.map(([, t]) => t.p ?? 1));
  return (
    <span
      className={"cs-status " + (C.passed ? "cs-pass" : "cs-fail")}
      {...tip(
        {
          title: `Pre-registered test ${C.passed ? "passed" : "not passed"}`,
          rows: tests.map(([name, t]) => ({ value: `${pts(t.delta)} [${ciPts(t.cluster_ci)}] ${pv(t.p)}`, label: `vs ${name}` })),
          note: `${int(C.C.with_context)} held-out changes at ${kTokens(C.C.budget)}. Each comparison needed its 95% CI above 0 and p < 0.025. Settings frozen before the run.`,
        },
        "Pre-registered test details",
      )}
    >
      {C.passed ? <Check aria-hidden="true" /> : <X aria-hidden="true" />}
      Pre-registered · {pv(worst)}
      {frozen && <small>Frozen {frozen}</small>}
    </span>
  );
}
