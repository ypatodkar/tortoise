/* The landing view of the results, laid out like a benchmark leaderboard and written for someone
   who will check it: every number carries its sample, every interval says what it resamples, the
   pre-registered test is shown whole, and the held-out test set is the default view.
   Every figure comes from the report. The only arithmetic here is differences of means; intervals
   and p-values are the report's. The Jev-only rankings (RRF + Jev, top 100/200) are left to the
   full evidence page, except where the pre-registered test names one. */
import React, { useMemo, useState } from "react";
import { ArrowRight, Check, Download, Monitor, Moon, Sun, X } from "lucide-react";
import { Key, Panel, Seg, SortTable, TipProvider, logScale, linear, useTipProps, useWidth } from "./resultsCharts";
import { ciPct, ciPts, exploratory, findings, includesZero, int, kTokens, leaderboard, ms, pct, pts, pval, tone } from "./resultsModel";
import { resultsUrl } from "./resultsSource";
import "./summary.css";

const HIDE = ["hybrid@100", "hybrid@200"];
const SMALL = 30; // the report's own rule: under 30 changes is exploratory
const short = (l) => l.replace("BM25 + semantic (RRF)", "BM25 + semantic").replace(" (native)", "");
const fill = (s) => `cr-fill-${tone(s)}`;
const stroke = (s) => (tone(s) === "other" ? "var(--cr-other)" : `var(--cr-${tone(s)})`);
const money = (v) => (v == null ? "—" : v === 0 ? "$0" : "$" + v.toFixed(4));
const signed = (v, d = 1) => (v >= 0 ? "+" : "−") + Math.abs(v * 100).toFixed(d);
const sec = (v) => (v == null ? "—" : v >= 10000 ? Math.round(v / 1000) + "\u00a0s" : ms(v));

/* The strategies no other strategy beats on both found and time: sorted by time, keep each that finds more. */
function frontier(rows) {
  const out = [];
  let best = -1;
  for (const r of [...rows].sort((a, b) => a.p50 - b.p50))
    if (r.recall > best) {
      out.push(r);
      best = r.recall;
    }
  return out;
}

function Tile({ value, label, sub, hero }) {
  return (
    <div className={"cs-tile" + (hero ? " cs-hero" : "")}>
      <b>{value}</b>
      <span>{label}</span>
      {sub && <small>{sub}</small>}
    </div>
  );
}

function Axis({ x, y, children, anchor = "middle", rotate }) {
  return (
    <text x={x} y={y} textAnchor={anchor} className="cs-axis" transform={rotate ? `rotate(-90 ${x} ${y})` : undefined}>
      {children}
    </text>
  );
}

/* -- Leaderboard ------------------------------------------------------------------------------ */
function Board({ round }) {
  const tip = useTipProps();
  let rank = 0;
  return (
    <Panel
      id="cs-board"
      question={`Leaderboard · ${round.name}`}
      title={`${round.rows.length} strategies · ${int(round.n)} changes`}
      tight
      foot={
        <span className="cs-notes">
          <span>
            <b>Found</b> share of needed code (gold spans outside the diff) at least half inside the {kTokens(round.budget)}-token context
          </span>
          <span>
            <b>vs PPR</b> paired difference, pts; grey when its 95% CI includes 0
          </span>
          <span>
            <b>Precision</b> share of context tokens that are needed code
          </span>
          <span>
            <b>Time</b> retrieval per change, median · 95th percentile; the tail is building the code graph
          </span>
        </span>
      }
    >
      <div className="cs-scroll">
        <table className="cs-board">
          <colgroup>
            <col className="cs-c-rank" />
            <col className="cs-c-name" />
            <col />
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
              <th>vs PPR</th>
              <th>Precision</th>
              <th>Time p50 · p95</th>
              <th>API $ / change</th>
            </tr>
          </thead>
          <tbody>
            {round.rows.map((r) => {
              const late = round.added.includes(r.s);
              const p = r.s === "ppr" ? null : round.pairwise[`${r.s}|ppr`];
              const sig = p && !includesZero(p.cluster_ci);
              return (
                <tr key={r.s} className={(r.s === "ppr_jev" ? "cs-top" : "") + (late ? " cs-late" : "")}>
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
                        <i className={fill(r.s)} style={{ width: r.recall * 100 + "%" }} />
                        <u className="cs-whisker" style={{ left: r.ci[0] * 100 + "%", width: (r.ci[1] - r.ci[0]) * 100 + "%" }} />
                      </span>
                      <b>{pct(r.recall)}</b>
                    </span>
                  </td>
                  <td
                    className={p ? (sig ? "" : "cs-ns") : "cs-ref"}
                    {...(p
                      ? tip(
                          {
                            title: `${short(r.label)} − PPR`,
                            rows: [
                              { value: pts(p.delta), label: `95% CI ${ciPts(p.cluster_ci)}` },
                              { value: `${p.wins} / ${p.losses} / ${p.ties}`, label: "won / lost / tied" },
                              { value: int(p.n), label: `changes · ${p.repositories} repos` },
                            ],
                          },
                          `${r.label} minus PPR: ${pts(p.delta)}, 95% CI ${ciPts(p.cluster_ci)}`,
                        )
                      : {})}
                  >
                    {p ? signed(p.delta) : "ref"}
                  </td>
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
    </Panel>
  );
}

/* -- Trade-off: found against median retrieval time (log), with the frontier ------------------ */
function Tradeoff({ round }) {
  const tip = useTipProps();
  const [ref, w] = useWidth(520);
  const H = 300,
    m = { l: 54, r: 16, t: 16, b: 46 };
  const front = frontier(round.rows);
  const onFront = new Set(front.map((r) => r.s));
  const x = logScale(100, 20000, m.l, w - m.r);
  const y = linear(0, 0.7, H - m.b, m.t);
  const nudge = { semantic: 13, bm25_semantic: -9 };
  const table = (
    <SortTable
      caption="Needed code found against median retrieval time per change"
      rowKey={(r) => r.s}
      initial={{ key: "recall", desc: true }}
      columns={[
        { key: "name", label: "Strategy", left: true, render: (r) => short(r.label) },
        { key: "recall", label: "Found", value: (r) => r.recall, render: (r) => pct(r.recall) },
        { key: "p50", label: "Median time", value: (r) => r.p50, ascending: true, render: (r) => ms(r.p50) },
        { key: "front", label: "On frontier", render: (r) => (onFront.has(r.s) ? "Yes" : "") },
      ]}
      rows={round.rows}
    />
  );
  return (
    <Panel
      id="cs-trade"
      question={`Trade-off · ${round.name}`}
      title="Found vs time per change"
      table={table}
      foot={
        <span className="cs-legend">
          <Key tone="s3" shape="dot">PPR + Jev</Key>
          <Key tone="s1" shape="dot">PPR</Key>
          <Key tone="other" shape="dot">Others</Key>
          <span className="cs-legend-line">Frontier: nothing is both faster and better</span>
        </span>
      }
    >
      <div ref={ref} className="cs-svgwrap">
        <svg width={w} height={H} role="img" aria-label="Scatter of needed code found against median retrieval time per change">
          {[0, 0.2, 0.4, 0.6].map((v) => (
            <g key={v}>
              <line x1={m.l} x2={w - m.r} y1={y(v)} y2={y(v)} className="cs-gridline" />
              <text x={m.l - 8} y={y(v) + 4} textAnchor="end" className="cs-tick">
                {v * 100}%
              </text>
            </g>
          ))}
          {[100, 300, 1000, 3000, 10000].map((v) => (
            <text key={v} x={x(v)} y={H - m.b + 18} textAnchor="middle" className="cs-tick">
              {ms(v).replace(".0", "")}
            </text>
          ))}
          <Axis x={(m.l + w - m.r) / 2} y={H - 6}>
            Median retrieval time per change (log scale)
          </Axis>
          <Axis x={14} y={(m.t + H - m.b) / 2} rotate>
            Needed code found
          </Axis>
          <text x={m.l + 6} y={m.t + 4} className="cs-better">
            ↖ better
          </text>
          <polyline className="cs-front" points={front.map((r) => `${x(r.p50)},${y(r.recall)}`).join(" ")} />
          {[...round.rows]
            .sort((a, b) => (tone(b.s) === "other") - (tone(a.s) === "other"))
            .map((r) => {
              const cx = x(r.p50),
                cy = y(r.recall),
                named = onFront.has(r.s) || tone(r.s) !== "other";
              const left = cx > w - 120;
              return (
                <g key={r.s} {...tip({ title: r.label, rows: [{ value: pct(r.recall), label: "found" }, { value: ms(r.p50), label: "median time" }, { value: sec(r.p95), label: "95th percentile" }] }, `${r.label}: ${pct(r.recall)} found, ${ms(r.p50)}`)} className="cs-pt">
                  <circle cx={cx} cy={cy} r="12" fill="transparent" />
                  <circle cx={cx} cy={cy} r="6" style={{ fill: stroke(r.s) }} className="cs-dot" />
                  {named && (
                    <text x={left ? cx - 11 : cx + 11} y={cy + 4 + (nudge[r.s] || 0)} textAnchor={left ? "end" : "start"} className={"cs-plabel" + (r.s === "ppr_jev" ? " cs-strong" : "")}>
                      {short(r.label)}
                    </text>
                  )}
                </g>
              );
            })}
        </svg>
      </div>
    </Panel>
  );
}

/* -- Budget: found at 4K / 8K / 16K on the held-out set; 95% CIs on the two contenders ---------- */
function Budgets({ report, C }) {
  const tip = useTipProps();
  const [ref, w] = useWidth(420);
  const H = 300,
    m = { l: 54, r: 104, t: 14, b: 46 };
  const S = C.C.strategies.filter((s) => !HIDE.includes(s));
  const B = report.budgets;
  const at = (s, b) => C.C.leaderboard[s].budgets[b].recall;
  const val = (s, b) => at(s, b).mean;
  const x = (i) => m.l + (i / (B.length - 1)) * (w - m.l - m.r);
  const y = linear(0, 0.8, H - m.b, m.t);
  const ends = S.map((s) => ({ s, y: y(val(s, B.at(-1))) })).sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + 14);
  const order = [...S].sort((a, b) => (tone(a) !== "other") - (tone(b) !== "other"));
  const table = (
    <SortTable
      caption="Needed code found by context budget, held-out test set"
      rowKey={(r) => r.s}
      initial={{ key: String(B.at(-1)), desc: true }}
      columns={[
        { key: "name", label: "Strategy", left: true, render: (r) => short(report.labels[r.s]) },
        ...B.map((b) => ({ key: String(b), label: kTokens(b), value: (r) => r[b], render: (r) => `${pct(r[b])} (${ciPct(at(r.s, b).cluster_ci, 0)})` })),
      ]}
      rows={S.map((s) => ({ s, ...Object.fromEntries(B.map((b) => [b, val(s, b)])) }))}
    />
  );
  return (
    <Panel id="cs-budget" question="Held-out test set" title={`By context budget · ${int(C.C.with_context)} changes`} table={table}>
      <div ref={ref} className="cs-svgwrap">
        <svg width={w} height={H} role="img" aria-label="Needed code found at each context budget, held-out test set">
          {[0, 0.2, 0.4, 0.6, 0.8].map((v) => (
            <g key={v}>
              <line x1={m.l} x2={w - m.r} y1={y(v)} y2={y(v)} className="cs-gridline" />
              <text x={m.l - 8} y={y(v) + 4} textAnchor="end" className="cs-tick">
                {Math.round(v * 100)}%
              </text>
            </g>
          ))}
          {B.map((b, i) => (
            <text key={b} x={x(i)} y={H - m.b + 18} textAnchor="middle" className="cs-tick">
              {kTokens(b)}
            </text>
          ))}
          <Axis x={(m.l + w - m.r) / 2} y={H - 6}>
            Context budget (tokens)
          </Axis>
          <Axis x={14} y={(m.t + H - m.b) / 2} rotate>
            Needed code found
          </Axis>
          {order.map((s) => {
            const main = tone(s) !== "other";
            return (
              <g key={s}>
                <polyline className={"cs-line" + (main ? "" : " cs-line-dim")} style={{ stroke: stroke(s) }} points={B.map((b, i) => `${x(i)},${y(val(s, b))}`).join(" ")} />
                {B.map((b, i) => {
                  const ci = at(s, b).cluster_ci;
                  return (
                    <g key={b} {...tip({ title: `${report.labels[s]} · ${kTokens(b)}`, rows: [{ value: pct(val(s, b)), label: ci ? `95% CI ${ciPct(ci)}` : "found" }] }, `${report.labels[s]} at ${kTokens(b)}: ${pct(val(s, b))}`)} className="cs-pt">
                      {main && ci && <line x1={x(i)} x2={x(i)} y1={y(ci[0])} y2={y(ci[1])} className="cs-ci" style={{ stroke: stroke(s) }} />}
                      <circle cx={x(i)} cy={y(val(s, b))} r="11" fill="transparent" />
                      <circle cx={x(i)} cy={y(val(s, b))} r={main ? 4.5 : 3} style={{ fill: stroke(s) }} className="cs-dot" />
                    </g>
                  );
                })}
              </g>
            );
          })}
          {ends.map((e) => (
            <text key={e.s} x={w - m.r + 10} y={e.y + 4} className={"cs-plabel" + (e.s === "ppr_jev" ? " cs-strong" : "") + (tone(e.s) === "other" ? " cs-muted" : "")}>
              {short(report.labels[e.s])} {pct(val(e.s, B.at(-1)), 0)}
            </text>
          ))}
        </svg>
      </div>
    </Panel>
  );
}

/* -- Why: PPR to PPR + Jev, in edited files and in other files (dumbbell) ---------------------- */
function Why({ C }) {
  const tip = useTipProps();
  const a = C.lb.rows.find((r) => r.s === "ppr"),
    b = C.lb.rows.find((r) => r.s === "ppr_jev");
  const rows = [
    { key: "inside", label: "In edited files", n: b.inside_n, from: a.inside, to: b.inside },
    { key: "outside", label: "In other files", n: b.outside_n, from: a.outside, to: b.outside },
  ];
  const table = (
    <SortTable
      caption={`Where the gain comes from, held-out test set, ${kTokens(C.C.budget)}`}
      rowKey={(r) => r.key}
      columns={[
        { key: "label", label: "Needed code", left: true, render: (r) => r.label },
        { key: "n", label: "Changes", value: (r) => r.n, render: (r) => int(r.n) },
        { key: "from", label: "PPR", value: (r) => r.from, render: (r) => pct(r.from) },
        { key: "to", label: "PPR + Jev", value: (r) => r.to, render: (r) => pct(r.to) },
        { key: "d", label: "Difference", value: (r) => r.to - r.from, render: (r) => pts(r.to - r.from) },
      ]}
      rows={rows}
    />
  );
  return (
    <Panel
      id="cs-why"
      question={`Held-out test set · ${kTokens(C.C.budget)}`}
      title="Where the gain comes from"
      table={table}
      foot={
        <span className="cs-legend">
          <Key tone="s1" shape="dot">PPR</Key>
          <Key tone="s3" shape="dot">PPR + Jev</Key>
          <span>n = changes with needed code in that group</span>
        </span>
      }
    >
      <div className="cs-dumbbells">
        {rows.map((r) => (
          <div key={r.key} className="cs-db">
            <span className="cs-db-label">
              {r.label}
              <small>n = {int(r.n)}</small>
            </span>
            <span className="cs-db-track" {...tip({ title: `${r.label} · ${int(r.n)} changes`, rows: [{ value: pct(r.from), label: "PPR" }, { value: pct(r.to), label: "PPR + Jev" }] }, `${r.label}: PPR ${pct(r.from)}, PPR + Jev ${pct(r.to)}`)}>
              <u style={{ left: r.from * 100 + "%", width: (r.to - r.from) * 100 + "%" }} />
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
        <div className="cs-db-axis" aria-hidden="true">
          <span />
          <span>
            <em>0%</em>
            <em>50%</em>
            <em>100%</em>
          </span>
          <span />
        </div>
      </div>
    </Panel>
  );
}

/* -- Consistency: PPR + Jev − PPR in each language and change size (point estimates) ---------- */
function Consistency({ C }) {
  const tip = useTipProps();
  const groups = [
    ["Language", C.C.by_language],
    ["Change size (tokens)", C.C.by_size],
  ].map(([name, list]) => [name, list.filter((g) => g.recall?.ppr_jev != null && g.recall?.ppr != null).map((g) => ({ ...g, d: g.recall.ppr_jev - g.recall.ppr }))]);
  const all = groups.flatMap(([, l]) => l);
  const lo = Math.min(-0.1, ...all.map((g) => g.d)),
    hi = Math.max(0.2, ...all.map((g) => g.d));
  const pos = (v) => ((v - lo) / (hi - lo)) * 100 + "%";
  const overall = C.vsPpr.delta;
  const table = (
    <SortTable
      caption="PPR + Jev minus PPR by group, held-out test set"
      rowKey={(r) => r.kind + r.label}
      columns={[
        { key: "kind", label: "Group", left: true, render: (r) => r.kind },
        { key: "label", label: "", left: true, render: (r) => r.label },
        { key: "n", label: "Changes", value: (r) => r.with_context, render: (r) => int(r.with_context) },
        { key: "repos", label: "Repos", value: (r) => r.repositories, render: (r) => int(r.repositories) },
        { key: "d", label: "Difference", value: (r) => r.d, render: (r) => pts(r.d) },
      ]}
      rows={groups.flatMap(([kind, l]) => l.map((g) => ({ ...g, kind })))}
    />
  );
  return (
    <Panel
      id="cs-cons"
      question="Held-out test set"
      title="Gain vs PPR, by group"
      table={table}
      foot={
        <span className="cs-legend">
          <span className="cs-legend-line">Overall {pts(overall)}</span>
          <span>Point estimates, no CI · faded: under {SMALL} changes</span>
        </span>
      }
    >
      <div className="cs-forest">
        {groups.map(([name, list]) => (
          <div key={name} className="cs-fg">
            <p className="cs-fg-h">{name}</p>
            {list.map((g) => (
              <div key={g.label} className={"cs-fr" + (g.with_context < SMALL ? " cs-small" : "")}>
                <span className="cs-fr-label">{g.label}</span>
                <span className="cs-fr-n">{int(g.with_context)}</span>
                <span className="cs-fr-track" {...tip({ title: `${g.label} · ${int(g.with_context)} changes, ${g.repositories} repos`, rows: [{ value: pct(g.recall.ppr_jev), label: "PPR + Jev" }, { value: pct(g.recall.ppr), label: "PPR" }, { value: pts(g.d), label: "difference" }] }, `${g.label}: ${pts(g.d)}, ${g.with_context} changes`)}>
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
    </Panel>
  );
}

export default function ResultsSummary({ report, theme, setTheme, details }) {
  const f = useMemo(() => findings(report), [report]);
  const C = f.conf;
  const rounds = useMemo(() => {
    const V = report.cohorts.validation;
    const r = {
      dev: { name: "Development set", rows: leaderboard(report, "validation", HIDE).rows, added: exploratory(report, "validation"), n: V.with_context, budget: V.budget, pairwise: V.pairwise },
    };
    if (C) r.test = { name: "Held-out test set", rows: leaderboard(report, "confirmation", HIDE).rows, added: [], n: C.C.with_context, budget: C.C.budget, pairwise: C.C.pairwise };
    return r;
  }, [report, C]);
  const [pick, setPick] = useState("test");
  const round = rounds[pick] || rounds.dev;
  const repos = new Set(report.instances.map((i) => i.repo)).size;
  const frozen = (report.confirmation?.frozen?.frozen_at || "").slice(0, 10);
  const run = report.confirmation?.fingerprint;
  const tests = C ? [["PPR", C.vsPpr], ["Jev top 200", C.vsH200]] : [];

  return (
    <div className="cr cs">
      <TipProvider>
        <header className="cs-head">
          <div>
            <p className="cr-eyebrow">Context-retrieval benchmark</p>
            <h1>{C?.passed ? "PPR + Jev finds the most code a reviewer needs" : "Which code should a reviewer see?"}</h1>
            <ul className="cs-meta">
              <li>
                <b>{int(report.evaluated)}</b> real changes
              </li>
              <li>
                <b>{repos}</b> repositories
              </li>
              <li>
                <b>{rounds.dev.rows.length}</b> strategies
              </li>
              <li>
                <b>{kTokens(rounds.dev.budget)}</b> token budget
              </li>
              {frozen && <li>Frozen {frozen}</li>}
            </ul>
          </div>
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
        </header>

        {C && (
          <>
            <div className="cs-tiles">
              <Tile hero value={pct(C.combo.recall)} label="of needed code found" sub={`95% CI ${ciPct(C.combo.ci)} · ${int(C.vsPpr.n)} held-out changes, ${C.vsPpr.repositories} repos`} />
              <Tile value={pts(C.vsPpr.delta)} label="vs PPR, the next best" sub={`95% CI ${ciPts(C.vsPpr.cluster_ci)} · p ${pval(C.vsPpr.p).startsWith("<") ? "" : "= "}${pval(C.vsPpr.p)}`} />
              <Tile value={`${C.vsPpr.wins} / ${C.vsPpr.losses} / ${C.vsPpr.ties}`} label="changes won / lost / tied" sub="vs PPR, same changes" />
              <Tile value={money(C.combo.cost)} label="API cost per change" sub={`${ms(C.combo.p50)} median · ${sec(C.combo.p95)} p95`} />
            </div>
            <div className={"cs-verdict " + (C.passed ? "cs-pass" : "cs-fail")}>
              {C.passed ? <Check aria-hidden="true" /> : <X aria-hidden="true" />}
              <b>{C.passed ? "Passed" : "Did not pass"} the pre-registered test</b>
              {tests.map(([name, t]) => (
                <span key={name} className="cs-test">
                  vs {name} <b>{pts(t.delta)}</b> [{ciPts(t.cluster_ci)}] p {pval(t.p).startsWith("<") ? "" : "= "}
                  {pval(t.p)}
                </span>
              ))}
              <span className="cs-rule">each needed CI &gt; 0 and p &lt; 0.025 · settings frozen before the run</span>
            </div>
          </>
        )}

        {rounds.test && (
          <div className="cs-filter">
            <Seg
              label="Set"
              value={pick}
              onChange={setPick}
              options={[
                ["test", `Held-out test · ${int(rounds.test.n)} changes`, "Held-out test set: PPR + Jev was fixed before these changes were scored"],
                ["dev", `Development · ${int(rounds.dev.n)} changes`, "Development set: every strategy; PPR + Jev was designed after seeing it"],
              ]}
            />
          </div>
        )}

        <Board round={round} />
        <div className="cs-grid">
          <Tradeoff round={round} />
          {C && <Budgets report={report} C={C} />}
          {C && <Why C={C} />}
          {C && <Consistency C={C} />}
        </div>

        <footer className="cs-foot">
          <span>95% CIs resample whole repositories</span>
          <span>Gold: ContextBench, annotated for fixing issues, not reviewing</span>
          {run && <span>Run {run}</span>}
          <a className="cs-quiet" href={resultsUrl} download="context-retrieval-results.json">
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
