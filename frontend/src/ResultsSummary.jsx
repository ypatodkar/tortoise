/* The landing view of the results: what we set out to show, in numbers, on one screen.
   Every figure comes from the report (findings() and leaderboard()); the full evidence page
   holds the method, every cohort and the per-change detail. */
import React, { useMemo } from "react";
import { ArrowRight, Check, Monitor, Moon, Sun, X } from "lucide-react";
import { Key, Panel, Seg, SortTable, TipProvider, useTipProps } from "./resultsCharts";
import { ciPct, ciPts, exploratory, findings, int, kTokens, leaderboard, ms, pct, pts, pval, tone, usd } from "./resultsModel";
import "./summary.css";

const short = (l) => l.replace("RRF + Jev, top ", "Jev top ").replace("BM25 + semantic (RRF)", "BM25 + semantic").replace(" (native)", "");
const TRIO = ["ppr_jev", "ppr", "hybrid@200"];

function Tile({ value, label, sub, hero }) {
  return (
    <div className={"cs-tile" + (hero ? " cs-hero" : "")}>
      <b>{value}</b>
      <span>{label}</span>
      {sub && <small>{sub}</small>}
    </div>
  );
}

/* Step 1: every strategy on the unseen validation changes. Bars from zero, whisker = 95% CI.
   The combination (built after this step, so exploratory here) is drawn in place, set apart. */
function Ranking({ rows, added, n }) {
  const isNew = (s) => added.includes(s);
  const base = rows.filter((r) => !isNew(r.s)).length;
  const tip = useTipProps();
  const table = (
    <SortTable
      caption="Needed code found, validation, 8K tokens"
      rowKey={(r) => r.s}
      initial={{ key: "recall", desc: true }}
      columns={[
        { key: "name", label: "Strategy", left: true, render: (r) => short(r.label) + (isNew(r.s) ? " (built after step 1)" : "") },
        { key: "recall", label: "Found", value: (r) => r.recall, render: (r) => pct(r.recall) },
        { key: "ci", label: "95% CI", render: (r) => ciPct(r.ci) },
        { key: "cost", label: "Cost / change", value: (r) => r.cost, ascending: true, render: (r) => usd(r.cost) },
      ]}
      rows={rows}
    />
  );
  return (
    <Panel
      id="cs-step1"
      question="Step 1"
      title={`${base} strategies${base < rows.length ? " + PPR + Jev" : ""}, ${int(n)} unseen changes`}
      table={table}
      foot={
        <span className="cs-legend">
          <Key tone="s1">PPR</Key>
          <Key tone="s2">Jev top 200</Key>
          {base < rows.length && <Key tone="s3">PPR + Jev, built after step 1</Key>}
        </span>
      }
    >
      <div className="cs-bars" role="list">
        {rows.map((r) => (
          <div key={r.s} className={"cs-bar-row" + (isNew(r.s) ? " cs-bar-added" : "")} role="listitem">
            <span className="cs-bar-name">{short(r.label)}</span>
            <span className="cs-bar-track" {...tip({ title: r.label + (isNew(r.s) ? " · built after step 1" : ""), rows: [{ value: pct(r.recall), label: `95% CI ${ciPct(r.ci)}` }, { value: usd(r.cost), label: "per change" }] }, `${r.label}: ${pct(r.recall)}`)}>
              <i className={`cs-bar cr-fill-${tone(r.s)}`} style={{ width: r.recall * 100 + "%" }} />
              <u className="cs-whisker" style={{ left: r.ci[0] * 100 + "%", width: (r.ci[1] - r.ci[0]) * 100 + "%" }} />
            </span>
            <span className="cs-bar-v">{pct(r.recall, 0)}</span>
          </div>
        ))}
      </div>
    </Panel>
  );
}

/* Grouped vertical bars: one group per category, one bar per strategy in TRIO order. */
function Groups({ id, step, title, groups, labels, note }) {
  const tip = useTipProps();
  const table = (
    <SortTable
      caption={title}
      rowKey={(r) => r.s}
      columns={[
        { key: "name", label: "Strategy", left: true, render: (r) => labels[r.s] },
        ...groups.map((g) => ({ key: g.key, label: g.label, value: (r) => r[g.key], render: (r) => pct(r[g.key]) })),
      ]}
      rows={TRIO.map((s) => ({ s, ...Object.fromEntries(groups.map((g) => [g.key, g.values[s]])) }))}
    />
  );
  return (
    <Panel
      id={id}
      question={step}
      title={title}
      table={table}
      foot={
        <span className="cs-legend">
          {TRIO.map((s) => (
            <Key key={s} tone={tone(s)}>
              {labels[s]}
            </Key>
          ))}
          {note && <span>{note}</span>}
        </span>
      }
    >
      <div className="cs-groups">
        {groups.map((g) => (
          <div key={g.key} className="cs-group">
            <div className="cs-cols">
              {TRIO.map((s) => (
                <span key={s} className="cs-col" {...tip({ title: `${labels[s]} · ${g.label}`, rows: [{ value: pct(g.values[s]), label: "needed code found" }] }, `${labels[s]}, ${g.label}: ${pct(g.values[s])}`)}>
                  <small>{pct(g.values[s], 0)}</small>
                  <i className={`cr-fill-${tone(s)}`} style={{ height: g.values[s] * 100 + "%" }} />
                </span>
              ))}
            </div>
            <span className="cs-group-label">{g.label}</span>
          </div>
        ))}
      </div>
    </Panel>
  );
}

export default function ResultsSummary({ report, theme, setTheme, details }) {
  const f = useMemo(() => findings(report), [report]);
  const added = useMemo(() => exploratory(report, "validation"), [report]);
  const val = useMemo(() => leaderboard(report, "validation", added), [report, added]);
  const all = useMemo(() => leaderboard(report, "validation"), [report]);
  const C = f.conf;
  const repos = new Set(report.instances.map((i) => i.repo)).size;
  const labels = Object.fromEntries(TRIO.map((s) => [s, short(report.labels[s])]));
  const spend = report.cost.ledger.cost_usd + (report.confirmation?.cost.ledger.cost_usd || 0);
  const row = (s) => C.lb.rows.find((r) => r.s === s);

  return (
    <div className="cr cs">
      <TipProvider>
        <header className="cs-head">
          <div>
            <p className="cr-eyebrow">Context-retrieval benchmark</p>
            <h1>{C?.passed ? "PPR + Jev finds the most code a reviewer needs" : "Which code should a reviewer see?"}</h1>
            <p className="cs-sub">
              {int(report.evaluated)} real changes · {repos} repositories · {val.rows.length} strategies · {kTokens(val.budget)} tokens of context
            </p>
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
              <Tile hero value={pct(C.combo.recall)} label="of needed code found" sub={ciPct(C.combo.ci)} />
              <Tile value={pts(C.vsPpr.delta)} label="vs PPR alone" sub={`95% CI ${ciPts(C.vsPpr.cluster_ci)}`} />
              <Tile value={pts(C.vsH200.delta)} label="vs Jev top 200" sub={`95% CI ${ciPts(C.vsH200.cluster_ci)}`} />
              <Tile value={usd(C.combo.cost)} label="per change" sub={`${ms(C.combo.p50)} median`} />
            </div>
            <p className={"cs-verdict " + (C.passed ? "cs-pass" : "cs-fail")}>
              {C.passed ? <Check aria-hidden="true" /> : <X aria-hidden="true" />}
              <b>{C.passed ? "Passed" : "Did not pass"} the pre-registered test</b>
              <span>
                {int(C.C.instances)} held-out changes · p {C.vsPpr.p < 0.001 ? "<" : "="} {pval(C.vsPpr.p).replace("< ", "")} · wins {C.vsPpr.wins}, losses{" "}
                {C.vsPpr.losses}
              </span>
            </p>
          </>
        )}

        <div className="cs-grid">
          <Ranking rows={all.rows} added={added} n={all.cohort.with_context} />
          {C && (
            <div className="cs-stack">
              <Groups
                id="cs-step2"
                step="Step 2"
                title={`Combined, on ${int(C.C.instances)} held-out changes`}
                labels={labels}
                groups={report.budgets.map((b) => ({ key: b, label: kTokens(b), values: C.at[b] }))}
              />
              <Groups
                id="cs-why"
                step="Why"
                title={`Where the gain comes from, ${kTokens(C.C.budget)}`}
                labels={labels}
                groups={[
                  { key: "inside", label: "In edited files", values: Object.fromEntries(TRIO.map((s) => [s, row(s).inside])) },
                  { key: "outside", label: "In other files", values: Object.fromEntries(TRIO.map((s) => [s, row(s).outside])) },
                ]}
              />
            </div>
          )}
        </div>

        <footer className="cs-foot">
          <span>Settings frozen before results</span>
          <span>95% CIs clustered by repository</span>
          <span>Total Jev spend {usd(spend)}</span>
          <a href={details.href} onClick={details.onClick}>
            Full evidence <ArrowRight aria-hidden="true" />
          </a>
        </footer>
      </TipProvider>
    </div>
  );
}
