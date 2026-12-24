/* The landing view of the results, laid out like a benchmark leaderboard: the claim and its key
   numbers, a ranked table, a found-vs-time trade-off with its frontier, and two charts on the
   held-out run. Every figure comes from the report; differences are differences of means only.
   The Jev-only rankings (RRF + Jev, top 100/200) are left to the full evidence page. */
import React, { useMemo, useState } from "react";
import { ArrowRight, Check, Monitor, Moon, Sun, X } from "lucide-react";
import { Key, Panel, Seg, SortTable, TipProvider, logScale, linear, useTipProps, useWidth } from "./resultsCharts";
import { ciPct, ciPts, exploratory, findings, int, kTokens, leaderboard, ms, pct, pts, pval, tone, usd } from "./resultsModel";
import "./summary.css";

const HIDE = ["hybrid@100", "hybrid@200"];
const short = (l) => l.replace("BM25 + semantic (RRF)", "BM25 + semantic").replace(" (native)", "");
const fill = (s) => `cr-fill-${tone(s)}`;
const stroke = (s) => (tone(s) === "other" ? "var(--cr-other)" : `var(--cr-${tone(s)})`);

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

/* -- Leaderboard: a real table with the bar and its 95% CI inside the row ---------------------- */
function Board({ round }) {
  const tip = useTipProps();
  return (
    <Panel id="cs-board" question="Leaderboard" title={`${round.rows.length} strategies · ${round.what}`} tight>
      <table className="cs-board">
        <colgroup>
          <col className="cs-c-rank" />
          <col className="cs-c-name" />
          <col />
          <col className="cs-c-time" />
          <col className="cs-c-cost" />
        </colgroup>
        <thead>
          <tr>
            <th className="cs-rank">#</th>
            <th className="cs-left">Strategy</th>
            <th className="cs-left">
              <span className="cs-long">Needed code found</span>
              <span className="cs-short">Found</span> ↑
            </th>
            <th className="cs-hide-s">Median time</th>
            <th>
              <span className="cs-long">Cost / change</span>
              <span className="cs-short">Cost</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {round.rows.map((r, i) => (
            <tr key={r.s} className={r.s === "ppr_jev" ? "cs-top" : ""}>
              <td className="cs-rank">{i + 1}</td>
              <td className="cs-left cs-name">
                {short(r.label)}
                {round.added.includes(r.s) && (
                  <span className="cr-tag cr-tag-explore" title="Designed after these results were seen; tested for real on the held-out round">
                    added later
                  </span>
                )}
              </td>
              <td className="cs-left">
                <span className="cs-cell">
                  <span className="cs-track" {...tip({ title: r.label, rows: [{ value: pct(r.recall), label: `95% CI ${ciPct(r.ci)}` }] }, `${r.label}: ${pct(r.recall)}, 95% CI ${ciPct(r.ci)}`)}>
                    <i className={fill(r.s)} style={{ width: r.recall * 100 + "%" }} />
                    <u className="cs-whisker" style={{ left: r.ci[0] * 100 + "%", width: (r.ci[1] - r.ci[0]) * 100 + "%" }} />
                  </span>
                  <b>{pct(r.recall)}</b>
                </span>
              </td>
              <td className="cs-hide-s">{ms(r.p50)}</td>
              <td>{usd(r.cost)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}

/* -- Trade-off: found against median time per change (log), with the frontier ----------------- */
function Tradeoff({ round }) {
  const tip = useTipProps();
  const [ref, w] = useWidth(520);
  const H = 350,
    m = { l: 40, r: 18, t: 16, b: 34 };
  const front = frontier(round.rows);
  const onFront = new Set(front.map((r) => r.s));
  const x = logScale(100, 20000, m.l, w - m.r);
  const y = linear(0, 0.7, H - m.b, m.t);
  const nudge = { semantic: 13, bm25_semantic: -9 };
  const table = (
    <SortTable
      caption="Needed code found against median time per change"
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
      question="Trade-off"
      title="Found vs time per change"
      table={table}
      foot={
        <span className="cs-legend">
          <Key tone="s3" shape="dot">PPR + Jev</Key>
          <Key tone="s1" shape="dot">PPR</Key>
          <Key tone="other" shape="dot">Others</Key>
          <span className="cs-legend-line">Best trade-off</span>
        </span>
      }
    >
      <div ref={ref} className="cs-svgwrap">
        <svg width={w} height={H} role="img" aria-label="Scatter of needed code found against median time per change">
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
                <g key={r.s} {...tip({ title: r.label, rows: [{ value: pct(r.recall), label: "found" }, { value: ms(r.p50), label: "median time" }] }, `${r.label}: ${pct(r.recall)} found, ${ms(r.p50)}`)} className="cs-pt">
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

/* -- Budget: found at 4K / 8K / 16K on the held-out run, one line per strategy ----------------- */
function Budgets({ report, C }) {
  const tip = useTipProps();
  const [ref, w] = useWidth(420);
  const H = 230,
    m = { l: 40, r: 104, t: 14, b: 30 };
  const S = C.C.strategies.filter((s) => !HIDE.includes(s));
  const B = report.budgets;
  const val = (s, b) => C.C.leaderboard[s].budgets[b].recall.mean;
  const x = (i) => m.l + (i / (B.length - 1)) * (w - m.l - m.r);
  const y = linear(0, 0.8, H - m.b, m.t);
  // End labels, pushed apart so they never overlap.
  const ends = S.map((s) => ({ s, y: y(val(s, B.at(-1))) })).sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + 14);
  const order = [...S].sort((a, b) => (tone(a) !== "other") - (tone(b) !== "other"));
  const table = (
    <SortTable
      caption="Needed code found by context budget, held-out"
      rowKey={(r) => r.s}
      initial={{ key: String(B.at(-1)), desc: true }}
      columns={[{ key: "name", label: "Strategy", left: true, render: (r) => short(report.labels[r.s]) }, ...B.map((b) => ({ key: String(b), label: kTokens(b), value: (r) => r[b], render: (r) => pct(r[b]) }))]}
      rows={S.map((s) => ({ s, ...Object.fromEntries(B.map((b) => [b, val(s, b)])) }))}
    />
  );
  return (
    <Panel id="cs-budget" question="Held-out" title="By context budget" table={table}>
      <div ref={ref} className="cs-svgwrap">
        <svg width={w} height={H} role="img" aria-label="Needed code found at each context budget, held-out run">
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
          {order.map((s) => (
            <g key={s}>
              <polyline className={"cs-line" + (tone(s) === "other" ? " cs-line-dim" : "")} style={{ stroke: stroke(s) }} points={B.map((b, i) => `${x(i)},${y(val(s, b))}`).join(" ")} />
              {B.map((b, i) => (
                <g key={b} {...tip({ title: `${report.labels[s]} · ${kTokens(b)}`, rows: [{ value: pct(val(s, b)), label: "found" }] }, `${report.labels[s]} at ${kTokens(b)}: ${pct(val(s, b))}`)} className="cs-pt">
                  <circle cx={x(i)} cy={y(val(s, b))} r="11" fill="transparent" />
                  <circle cx={x(i)} cy={y(val(s, b))} r={tone(s) === "other" ? 3 : 4.5} style={{ fill: stroke(s) }} className="cs-dot" />
                </g>
              ))}
            </g>
          ))}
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
    { key: "inside", label: "In edited files", from: a.inside, to: b.inside },
    { key: "outside", label: "In other files", from: a.outside, to: b.outside },
  ];
  const table = (
    <SortTable
      caption={`Where the gain comes from, held-out, ${kTokens(C.C.budget)}`}
      rowKey={(r) => r.key}
      columns={[
        { key: "label", label: "Needed code", left: true, render: (r) => r.label },
        { key: "from", label: "PPR", value: (r) => r.from, render: (r) => pct(r.from) },
        { key: "to", label: "PPR + Jev", value: (r) => r.to, render: (r) => pct(r.to) },
        { key: "d", label: "Gain", value: (r) => r.to - r.from, render: (r) => pts(r.to - r.from) },
      ]}
      rows={rows}
    />
  );
  return (
    <Panel
      id="cs-why"
      question="Why it wins"
      title="Same edited files, more of the rest"
      table={table}
      foot={
        <span className="cs-legend">
          <Key tone="s1" shape="dot">PPR</Key>
          <Key tone="s3" shape="dot">PPR + Jev</Key>
        </span>
      }
    >
      <div className="cs-dumbbells">
        {rows.map((r) => (
          <div key={r.key} className="cs-db">
            <span className="cs-db-label">{r.label}</span>
            <span className="cs-db-track" {...tip({ title: r.label, rows: [{ value: pct(r.from), label: "PPR" }, { value: pct(r.to), label: "PPR + Jev" }] }, `${r.label}: PPR ${pct(r.from)}, PPR + Jev ${pct(r.to)}`)}>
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

export default function ResultsSummary({ report, theme, setTheme, details }) {
  const f = useMemo(() => findings(report), [report]);
  const C = f.conf;
  const rounds = useMemo(() => {
    const one = leaderboard(report, "validation", HIDE);
    const r = { one: { rows: one.rows, added: exploratory(report, "validation"), what: `${int(one.cohort.with_context)} unseen changes` } };
    if (C) r.two = { rows: leaderboard(report, "confirmation", HIDE).rows, added: [], what: `${int(C.C.instances)} held-out changes` };
    return r;
  }, [report, C]);
  const [pick, setPick] = useState("one");
  const round = rounds[pick] || rounds.one;
  const repos = new Set(report.instances.map((i) => i.repo)).size;
  const spend = report.cost.ledger.cost_usd + (report.confirmation?.cost.ledger.cost_usd || 0);
  const updated = (report.confirmation?.created_at || report.created_at || "").slice(0, 10);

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
                <b>{rounds.one.rows.length}</b> strategies
              </li>
              <li>
                <b>{kTokens(report.cohorts.validation.budget)}</b> token budget
              </li>
              {updated && <li>Updated {updated}</li>}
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
              <Tile hero value={pct(C.combo.recall)} label="of needed code found" sub={`held-out · 95% CI ${ciPct(C.combo.ci)}`} />
              <Tile value={pts(C.vsPpr.delta)} label="vs PPR, the next best" sub={`95% CI ${ciPts(C.vsPpr.cluster_ci)}`} />
              <Tile value={`${C.vsPpr.wins} – ${C.vsPpr.losses}`} label="changes won – lost vs PPR" sub={`p ${pval(C.vsPpr.p).startsWith("<") ? "" : "= "}${pval(C.vsPpr.p)}`} />
              <Tile value={usd(C.combo.cost)} label="per change" sub={`${ms(C.combo.p50)} median`} />
            </div>
            <p className={"cs-verdict " + (C.passed ? "cs-pass" : "cs-fail")}>
              {C.passed ? <Check aria-hidden="true" /> : <X aria-hidden="true" />}
              <b>{C.passed ? "Passed" : "Did not pass"} the pre-registered test</b>
              <span>on {int(C.C.instances)} changes it had never seen · settings frozen first</span>
            </p>
          </>
        )}

        {rounds.two && (
          <div className="cs-filter">
            <Seg
              label="Changes"
              value={pick}
              onChange={setPick}
              options={[
                ["one", `Round 1 · ${rounds.one.what}`, "Round 1"],
                ["two", `Round 2 · ${rounds.two.what}`, "Round 2"],
              ]}
            />
          </div>
        )}

        <div className="cs-grid">
          <Board round={round} />
          <Tradeoff round={round} />
          {C && <Budgets report={report} C={C} />}
          {C && <Why C={C} />}
        </div>

        <footer className="cs-foot">
          <span>95% CIs clustered by repository</span>
          <span>Total API spend {usd(spend)}</span>
          <a href={details.href} onClick={details.onClick}>
            Full evidence <ArrowRight aria-hidden="true" />
          </a>
        </footer>
      </TipProvider>
    </div>
  );
}
