import React, { useEffect, useMemo, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  CalendarDays,
  ChartNoAxesColumn,
  ChevronLeft,
  ChevronRight,
  Database,
  FlaskConical,
  Info,
  Scale,
  Search,
  Sparkles,
  Trophy,
  Wallet,
} from "lucide-react";
import ContextInspector from "./ContextInspector";
import {
  BudgetControl,
  Legend,
  Meter,
  Segments,
  Stack,
  about,
  budgetName,
  count,
  duration,
  heat,
  interval,
  money,
  percent,
  score,
  scopes,
  shortId,
  views,
} from "./contextUi";
import "./context.css";

const BASE = "/context-retrieval";
const PAGE = 20;
const PHASES = [
  ["discovery", "Discovery"],
  ["graph_build", "Graph build"],
  ["rank", "Scoring"],
  ["fusion", "Fusion"],
  ["jev_api", "Jev API"],
  ["selection", "diffctx packing"],
  ["packing", "Packing"],
];
const PAPER = [
  ["file_precision", "File precision"],
  ["nontrivial_file_recall", "Non-trivial file recall"],
  ["fragment_recall", "Fragment recall"],
  ["line_f1", "Line F1"],
];

async function get(url, signal) {
  const response = await fetch(url, { signal });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Error(data.error || "The benchmark results could not be loaded.");
  return data;
}

function readUrl() {
  const q = new URLSearchParams(location.search);
  return {
    id: decodeURIComponent(location.pathname.slice(BASE.length + 1)) || null,
    budget: q.get("budget"),
    files: q.get("files"),
    view: q.get("view"),
    strategy: q.get("strategy"),
  };
}

function href(id, state) {
  const q = new URLSearchParams();
  if (state.budget) q.set("budget", state.budget);
  if (state.files && state.files !== "all") q.set("files", state.files);
  if (state.view && state.view !== "context") q.set("view", state.view);
  if (id && state.strategy) q.set("strategy", state.strategy);
  const s = q.toString();
  return (id ? `${BASE}/${encodeURIComponent(id)}` : BASE) + (s ? "?" + s : "");
}

function Section({ title, help, action, children }) {
  return (
    <section className="cx-section">
      <div className="cx-section-head">
        <div>
          <h2>{title}</h2>
          {help && <p>{help}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

function Card({ children, foot }) {
  return (
    <div className="cx-card">
      <div className="cx-table">{children}</div>
      {foot && <div className="cx-card-foot">{foot}</div>}
    </div>
  );
}

function Name({ report, s, plain }) {
  return (
    <span className="cx-strategy">
      {report.labels[s]}
      {!plain && <small>{about(s)}</small>}
    </span>
  );
}

function SortHead({ columns, sort, setSort }) {
  return (
    <thead>
      <tr>
        {columns.map((c) => (
          <th
            key={c.key}
            className={c.left ? "cx-left" : undefined}
            aria-sort={sort.key === c.key ? (sort.desc ? "descending" : "ascending") : undefined}
          >
            {c.value ? (
              <button type="button" onClick={() => setSort({ key: c.key, desc: sort.key === c.key ? !sort.desc : !c.ascending })}>
                {c.label}
                {sort.key === c.key && (sort.desc ? <ArrowDown /> : <ArrowUp />)}
              </button>
            ) : (
              c.label
            )}
          </th>
        ))}
      </tr>
    </thead>
  );
}

function sorted(rows, columns, sort) {
  const c = columns.find((x) => x.key === sort.key);
  if (!c?.value) return rows;
  return [...rows].sort((a, b) => {
    const x = c.value(a),
      y = c.value(b);
    if (x == null && y == null) return 0;
    if (x == null) return 1;
    if (y == null) return -1;
    return (x < y ? -1 : x > y ? 1 : 0) * (sort.desc ? -1 : 1);
  });
}

function Verdict({ report }) {
  const v = report.verdict,
    h = report.hybrid,
    L = report.labels;
  if (!v)
    return (
      <div className="cx-verdict">
        <span className="cx-verdict-icon">
          <FlaskConical />
        </span>
        <div>
          <strong>Nothing to compare yet</strong>
          <p>No completed change needs context beyond the changed code.</p>
        </div>
      </div>
    );
  const early = v.instances < v.minimum_instances;
  const pick = h && h.options.find((o) => o.strategy === h.choice);
  return (
    <div className="cx-verdicts">
      <div className="cx-verdict" role="status">
        <span className="cx-verdict-icon">{v.decisive ? <Trophy /> : <Scale />}</span>
        <div>
          <strong>
            {v.decisive ? `${L[v.leader]} finds the most relevant code` : early ? "Early results: no winner yet" : "No single winner"}
          </strong>
          <p>
            {v.decisive
              ? `Ahead of every other strategy on ${v.instances} changes, ${v.metric}.`
              : early
                ? `${L[v.leader]} leads on ${v.instances} changes, but at least ${v.minimum_instances} are needed before a difference counts.`
                : `${v.indistinguishable.map((s) => L[s]).join(", ")} are statistically tied on ${v.metric} (${v.instances} changes).`}
          </p>
        </div>
      </div>
      {pick && (
        <div className="cx-verdict cx-verdict-accent">
          <span className="cx-verdict-icon">
            <Sparkles />
          </span>
          <div>
            <strong>
              {h.decisive ? "Recommended" : "Provisional"} hybrid: top {pick.shortlist}
            </strong>
            <p>
              The cheapest shortlist whose recall is not credibly below the best (top {h.best.split("@")[1]}). Recall{" "}
              {score(pick.recall)}, {money(pick.cost_usd)} and {duration(pick.latency_p50_ms)} median per change
              {h.vs_rrf ? `; against RRF alone ${h.vs_rrf.delta >= 0 ? "+" : ""}${score(h.vs_rrf.delta)} recall, ${h.vs_rrf.wins} wins, ${h.vs_rrf.losses} losses, ${h.vs_rrf.ties} ties` : ""}
              .
            </p>
          </div>
        </div>
      )}
    </div>
  );
}

function Leaderboard({ report, core, view, scope, budget }) {
  const prefix = scopes[scope][1],
    st = report.strategies,
    b = (s) => st[s].views[view]?.budget[budget],
    nd = (s) => st[s].views[view]?.ranking?.[`${prefix}ndcg@10`],
    set = report.candidate_set[view],
    oracle = set.oracle[budget]?.[prefix + "recall"],
    ceiling = set.discovery[prefix + "recall"];
  const columns = [
    { key: "name", label: "Strategy", left: true },
    { key: "recall", label: "Recall", value: (s) => b(s)?.[prefix + "recall"] },
    { key: "precision", label: "Precision", value: (s) => b(s)?.[prefix + "token_precision"] },
    { key: "ndcg", label: "nDCG@10", value: nd },
    { key: "per1k", label: "Recall per 1K", value: (s) => b(s)?.recall_per_1k },
    { key: "used", label: "Budget used", value: (s) => b(s)?.utilization },
    { key: "p50", label: "P50", value: (s) => st[s].latency_ms.p50, ascending: true },
    { key: "p95", label: "P95", value: (s) => st[s].latency_ms.p95, ascending: true },
    { key: "cost", label: "Cost", value: (s) => st[s].cost_usd, ascending: true },
  ];
  const [sort, setSort] = useState({ key: "recall", desc: true });
  const rows = core.filter((s) => st[s].views[view]);
  const top = (f) => Math.max(...rows.map((s) => f(s) ?? -1));
  const best = { recall: top(columns[1].value), precision: top(columns[2].value), ndcg: top(nd) };
  const mark = (k, v) => (v != null && v > 0 && v === best[k] ? "cx-best" : undefined);
  return (
    <Card
      foot={
        <>
          <Info size={13} style={{ verticalAlign: "-2px" }} /> Candidate discovery reached <b>{percent(ceiling)}</b> of the relevant
          code, about {count(report.candidate_set.mean_candidates)} candidates per change; no strategy can recall more. Bands on the
          bars are 95% intervals. Latency excludes shared discovery ({duration(report.candidate_set.mean_discovery_ms)} mean).
          {view === "diff" && " diffctx has no rule for this view."}
        </>
      }
    >
      <table>
        <SortHead columns={columns} sort={sort} setSort={setSort} />
        <tbody>
          {sorted(rows, columns, sort).map((s) => {
            const x = b(s);
            return (
              <tr key={s}>
                <th className="cx-left">
                  <Name report={report} s={s} />
                </th>
                <td className={mark("recall", x?.[prefix + "recall"])}>
                  <Meter value={x?.[prefix + "recall"]} ci={x?.ci?.[prefix + "recall"]} />
                </td>
                <td className={mark("precision", x?.[prefix + "token_precision"])}>{score(x?.[prefix + "token_precision"])}</td>
                <td className={mark("ndcg", nd(s))}>{st[s].kind === "selection" ? "n/a" : score(nd(s))}</td>
                <td>{score(x?.recall_per_1k)}</td>
                <td>{percent(x?.utilization)}</td>
                <td>{duration(st[s].latency_ms.p50)}</td>
                <td>{duration(st[s].latency_ms.p95)}</td>
                <td>{money(st[s].cost_usd)}</td>
              </tr>
            );
          })}
          <tr className="cx-ref">
            <th className="cx-left">Best possible selection</th>
            <td>
              <Meter value={oracle} />
            </td>
            <td colSpan={7} className="cx-left">
              Picks only relevant code, knowing the answers, within the same budget.
            </td>
          </tr>
        </tbody>
      </table>
    </Card>
  );
}

function Hybrids({ report, view, scope, budget }) {
  const st = report.strategies,
    prefix = scopes[scope][1],
    h = report.hybrid,
    lists = report.shortlist[view] || {},
    hybrids = report.order.filter((s) => s.startsWith("hybrid@"));
  if (!hybrids.length) return null;
  const rrf = st.rrf?.views[view]?.budget[budget]?.[prefix + "recall"];
  return (
    <Section
      title="Hybrid shortlist size"
      help={`Jev reranks the top N RRF candidates. Shortlist recall is how much relevant code the top N holds before any budget: the most a reranker of it can recover. "Against best" compares recall within ${budgetName(report.main_budget, true)} per change.`}
    >
      <Card
        foot={
          <>
            RRF alone recalls {score(rrf)} here. The recommendation is made on unchanged code within{" "}
            {budgetName(report.main_budget, true)}: the cheapest shortlist whose interval against the best includes zero.
          </>
        }
      >
        <table>
          <thead>
            <tr>
              <th>Shortlist</th>
              <th className="cx-left">Shortlist recall</th>
              <th className="cx-left">Recall within budget</th>
              <th>File recall</th>
              <th>Cost per change</th>
              <th>P50</th>
              <th>P95</th>
              <th>Against best</th>
            </tr>
          </thead>
          <tbody>
            {hybrids.map((s) => {
              const n = s.split("@")[1],
                x = st[s].views[view]?.budget[budget],
                o = h?.options.find((y) => y.strategy === s),
                sl = lists[n]?.[prefix + "recall"];
              return (
                <tr key={s}>
                  <th>
                    Top {n} {h?.choice === s && <span className="cx-tag">{h.decisive ? "Recommended" : "Provisional pick"}</span>}
                  </th>
                  <td className="cx-left">
                    <Meter value={sl?.mean} ci={sl?.ci} />
                  </td>
                  <td className="cx-left">
                    <Meter value={x?.[prefix + "recall"]} ci={x?.ci?.[prefix + "recall"]} />
                  </td>
                  <td>{score(st[s].paper[budget]?.file_recall?.mean)}</td>
                  <td>{money(st[s].cost_usd)}</td>
                  <td>{duration(st[s].latency_ms.p50)}</td>
                  <td>{duration(st[s].latency_ms.p95)}</td>
                  <td>
                    {!o ? "—" : !o.vs_best ? "Best" : `${o.vs_best.delta >= 0 ? "+" : ""}${score(o.vs_best.delta)} ${interval(o.vs_best.ci)}`}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </Card>
    </Section>
  );
}

function Paper({ report, core, budget }) {
  const st = report.strategies,
    keys = [...report.budgets, "auto"],
    ceiling = report.candidate_set.paper_ceiling;
  return (
    <Section
      title="diffctx paper metrics"
      help="File-level recall as the diffctx paper measures it: changed code is charged, the gold files are the patch files plus every annotated file, and a fragment counts on any line overlap."
    >
      <Card
        foot={`Every candidate together reaches file recall ${score(ceiling.file_recall)}. The paper reports 0.739 for diffctx on all 500 ContextBench Verified changes at 8K. Columns on the right are for ${budgetName(budget, true)}.`}
      >
        <table>
          <thead>
            <tr>
              <th rowSpan={2}>Strategy</th>
              <th colSpan={keys.length}>File recall</th>
              {PAPER.map(([, t]) => (
                <th key={t} rowSpan={2}>
                  {t}
                </th>
              ))}
            </tr>
            <tr>
              {keys.map((b) => (
                <th key={b}>{budgetName(b)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {core.map((s) => (
              <tr key={s}>
                <th>{report.labels[s]}</th>
                {keys.map((b) => {
                  const x = st[s].paper[b]?.file_recall;
                  return (
                    <td key={b} className="cx-heat" style={heat(x?.mean)} title={x?.ci ? `95% interval ${interval(x.ci)}` : undefined}>
                      {x ? score(x.mean) : "—"}
                    </td>
                  );
                })}
                {PAPER.map(([k]) => (
                  <td key={k}>{score(st[s].paper[budget]?.[k]?.mean)}</td>
                ))}
              </tr>
            ))}
            <tr className="cx-ref">
              <th>Every candidate</th>
              <td colSpan={keys.length}>{score(ceiling.file_recall)}</td>
              {PAPER.map(([k]) => (
                <td key={k}>{score(ceiling[k])}</td>
              ))}
            </tr>
          </tbody>
        </table>
      </Card>
    </Section>
  );
}

function Losses({ report, core, view, scope, budget }) {
  const key = scope === "all" ? "all" : scope,
    st = report.strategies,
    rows = core.map((s) => [s, st[s].views[view]?.losses[budget]?.[key]]).filter(([, v]) => v);
  return (
    <Section title="Why relevant code is missed" help="Separates failures of candidate discovery from failures of ranking." action={<Legend />}>
      {!rows.length ? (
        <div className="cx-card cx-empty-list">No completed change has relevant code here.</div>
      ) : (
        <Card
          foot={
            <>
              <b>Missed by ranking</b>: a candidate, but ranked too low or too large to fit; a better scorer could fix it.{" "}
              <b>Missed by discovery</b>: less than half of it was ever a candidate, so no strategy could find it.
            </>
          }
        >
          <table>
            <thead>
              <tr>
                <th>Strategy</th>
                <th className="cx-left" style={{ width: "40%" }}>
                  Share of relevant code
                </th>
                <th>Found</th>
                <th>Missed by ranking</th>
                <th>Missed by discovery</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(([s, v]) => (
                <tr key={s}>
                  <th>{report.labels[s]}</th>
                  <td className="cx-left">
                    <Stack value={v} label={report.labels[s]} />
                  </td>
                  <td>{percent(v.found)}</td>
                  <td>{percent(v.missed_ranking)}</td>
                  <td>{percent(v.missed_discovery)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </Section>
  );
}

function Matrix({ report, core, budget }) {
  const [metric, setMetric] = useState("recall");
  const pw = report.pairwise[metric][budget] || {};
  return (
    <Section
      title="Wins, losses and ties"
      help="Each cell compares the row strategy with the column strategy on every change: wins–losses–ties. Green-tinted cells are rows that win more than they lose."
      action={
        <Segments
          label="Measured by"
          value={metric}
          onChange={setMetric}
          options={[
            ["recall", "Unchanged code recall"],
            ["file_recall", "Paper file recall"],
          ]}
        />
      }
    >
      <Card foot={`Within ${budgetName(budget, true)}. Hover a cell for the mean difference and its 95% interval.`}>
        <table className="cx-matrix">
          <thead>
            <tr>
              <th>Row against column</th>
              {core.map((s) => (
                <th key={s}>{report.labels[s]}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {core.map((a) => (
              <tr key={a}>
                <th>{report.labels[a]}</th>
                {core.map((b) => {
                  const x = pw[`${a}|${b}`];
                  if (a === b) return <td key={b} className="cx-muted">·</td>;
                  if (!x) return <td key={b}>—</td>;
                  const tone = x.wins > x.losses ? "cx-win" : x.wins < x.losses ? "cx-loss" : undefined;
                  return (
                    <td
                      key={b}
                      className={tone}
                      title={`${report.labels[a]} minus ${report.labels[b]}: ${x.delta >= 0 ? "+" : ""}${score(x.delta)} (${interval(x.ci)}), ${x.n} changes`}
                    >
                      {x.wins}–{x.losses}–{x.ties}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </Section>
  );
}

function Phases({ report, names }) {
  const st = report.strategies,
    used = PHASES.filter(([p]) => names.some((s) => st[s].phases[p]));
  return (
    <Section
      title="Latency by phase"
      help="Mean per change. Discovery and parsing are shared by every strategy. Jev time is estimated at the configured concurrency from each answer's own request, so cached and live runs agree."
    >
      <Card>
        <table>
          <thead>
            <tr>
              <th>Strategy</th>
              {used.map(([p, t]) => (
                <th key={p}>{t}</th>
              ))}
              <th>Total P50</th>
              <th>Total P95</th>
              <th>With discovery P50</th>
            </tr>
          </thead>
          <tbody>
            {names.map((s) => (
              <tr key={s}>
                <th>{report.labels[s]}</th>
                {used.map(([p]) => (
                  <td key={p}>{st[s].phases[p] ? duration(st[s].phases[p].mean) : "—"}</td>
                ))}
                <td>{duration(st[s].latency_ms.p50)}</td>
                <td>{duration(st[s].latency_ms.p95)}</td>
                <td>{duration(st[s].end_to_end_ms.p50)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </Section>
  );
}

function Usage({ report, names }) {
  const st = report.strategies,
    rows = names.filter((s) => st[s].api),
    u = report.jev_usage_all_runs;
  if (!rows.length) return null;
  return (
    <Section title="API usage" help="Per change. Each strategy's cost is what it would pay on its own; answers it shares with another strategy are bought once.">
      <Card
        foot={`Ledger for this workdir: ${count(u.requests)} requests, ${count(u.input_tokens)} input tokens, ${money(u.cost_usd)} of the ${money(report.cost_cap_usd)} cap, ${u.unsuccessful} unsuccessful.`}
      >
        <table>
          <thead>
            <tr>
              <th>Strategy</th>
              <th>Changes</th>
              <th>Questions</th>
              <th>Requests</th>
              <th>Input tokens</th>
              <th>Cost per change</th>
              <th>Cost, all changes</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((s) => (
              <tr key={s}>
                <th>{report.labels[s]}</th>
                <td>{st[s].instances}</td>
                <td>{count(st[s].api.questions)}</td>
                <td>{score(st[s].api.requests)}</td>
                <td>{count(st[s].api.input_tokens)}</td>
                <td>{money(st[s].api.cost_usd)}</td>
                <td>{money(st[s].api.cost_total_usd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </Section>
  );
}

function Subset({ report, budget }) {
  return Object.entries(report.subset).map(([s, x]) => {
    const names = report.order.filter((c) => c in x.recall);
    return (
      <Section
        key={s}
        title={`${report.labels[s]} on its ${x.instances} predetermined changes`}
        help={`Scoring every candidate is expensive, so full Jev ran only on ${x.instances} changes fixed before the run: every language, spread across change sizes. Every strategy is compared on the same changes. ${x.with_context} of them need unchanged code.`}
      >
        <Card foot="Ten changes give wide intervals: read this as direction, not proof.">
          <table>
            <thead>
              <tr>
                <th>Strategy</th>
                <th className="cx-left">Recall within budget</th>
                <th>File recall</th>
                <th>Cost per change</th>
                <th>Full Jev against it</th>
              </tr>
            </thead>
            <tbody>
              {names.map((c) => {
                const r = x.recall[c][budget],
                  p = x.versus[c];
                return (
                  <tr key={c} className={c === s ? "cx-highlight" : undefined}>
                    <th>{report.labels[c]}</th>
                    <td className="cx-left">
                      <Meter value={r?.mean} ci={r?.ci} />
                    </td>
                    <td>{score(x.file_recall[c][budget]?.mean)}</td>
                    <td>{money(x.cost_usd[c])}</td>
                    <td>
                      {c === s || !p
                        ? "—"
                        : `${p.delta >= 0 ? "+" : ""}${score(p.delta)} · ${p.wins}–${p.losses}–${p.ties}`}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </Card>
      </Section>
    );
  });
}

function Strata({ report, names, budget }) {
  const [by, setBy] = useState("by_language"),
    [metric, setMetric] = useState("recall");
  const groups = report[by];
  return (
    <Section
      title="By language and change size"
      help="The same strategies within each group. Small groups move a lot with one change, so read their numbers with the counts."
      action={
        <div style={{ display: "flex", gap: 14, flexWrap: "wrap" }}>
          <Segments
            label="Group by"
            value={by}
            onChange={setBy}
            options={[
              ["by_language", "Language"],
              ["by_size", "Change size"],
            ]}
          />
          <Segments
            label="Measured by"
            value={metric}
            onChange={setMetric}
            options={[
              ["recall", "Unchanged code recall"],
              ["file_recall", "Paper file recall"],
            ]}
          />
        </div>
      }
    >
      <Card foot={`Within ${budgetName(budget, true)}. Change size is changed-code tokens. Darker cells mean higher recall.`}>
        <table>
          <thead>
            <tr>
              <th>Strategy</th>
              {groups.map((g) => (
                <th key={g.label}>
                  {g.label}
                  <br />
                  <span className="cx-muted" style={{ fontWeight: 400 }}>
                    {g.instances} {g.instances === 1 ? "change" : "changes"}
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {names.map((s) => (
              <tr key={s}>
                <th>{report.labels[s]}</th>
                {groups.map((g) => {
                  const v = g[metric][s]?.[budget];
                  return (
                    <td key={g.label} className="cx-heat" style={heat(v)}>
                      {score(v)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </Section>
  );
}

function Scopes({ report, core, view, budget }) {
  const st = report.strategies,
    set = report.candidate_set[view],
    at = (s, p) => st[s].views[view]?.budget[budget],
    has = (x) => set.scope_instances[x] > 0;
  return (
    <Section title="Changed files and other files" help="The same selections, judged separately in each place.">
      <Card foot={`${set.scope_instances.outside} of ${set.scope_instances.all} changes need code from other files, where strategies differ most.`}>
        <table>
          <thead>
            <tr>
              <th>Strategy</th>
              <th className="cx-left">In changed files</th>
              <th className="cx-left">In other files</th>
            </tr>
          </thead>
          <tbody>
            {core
              .filter((s) => st[s].views[view])
              .map((s) => (
                <tr key={s}>
                  <th>{report.labels[s]}</th>
                  <td className="cx-left">{has("inside") ? <Meter value={at(s)?.inside_recall} ci={at(s)?.ci?.inside_recall} /> : "—"}</td>
                  <td className="cx-left">{has("outside") ? <Meter value={at(s)?.outside_recall} ci={at(s)?.ci?.outside_recall} /> : "—"}</td>
                </tr>
              ))}
            <tr className="cx-ref">
              <th>Discovery ceiling</th>
              <td className="cx-left">
                <Meter value={set.discovery.inside_recall} />
              </td>
              <td className="cx-left">
                <Meter value={set.discovery.outside_recall} />
              </td>
            </tr>
          </tbody>
        </table>
      </Card>
    </Section>
  );
}

function Changes({ report, names, budget, open }) {
  const [q, setQ] = useState(""),
    [page, setPage] = useState(0),
    [sort, setSort] = useState({ key: "change", desc: false });
  const columns = [
    { key: "change", label: "Change", left: true, value: (i) => i.repo + i.id, ascending: true },
    { key: "changed", label: "Changed tokens", value: (i) => i.changed_tokens },
    { key: "discovery", label: "Discovery", value: (i) => i.discovery_recall },
    ...names.map((s) => ({ key: s, label: report.labels[s].replace("RRF + Jev, top ", "Top "), value: (i) => i.recall[s]?.[budget] })),
  ];
  const term = q.trim().toLowerCase();
  const rows = sorted(
    report.instances.filter((i) => !term || `${i.repo} ${i.id} ${i.language}`.toLowerCase().includes(term)),
    columns,
    sort,
  );
  const pages = Math.max(1, Math.ceil(rows.length / PAGE)),
    current = Math.min(page, pages - 1),
    shown = rows.slice(current * PAGE, current * PAGE + PAGE);
  return (
    <Section
      title="Changes"
      help={`Recall of unchanged code within ${budgetName(budget, true)}. "Top N" columns are the hybrids. Open a change to see what each strategy retrieved and missed.`}
      action={
        <label className="cx-search">
          <Search />
          <input
            type="search"
            placeholder="Filter by repository or language"
            value={q}
            onChange={(e) => {
              setQ(e.target.value);
              setPage(0);
            }}
            aria-label="Filter changes"
          />
        </label>
      }
    >
      <div className="cx-card">
        <div className="cx-table">
          <table>
            <SortHead columns={columns} sort={sort} setSort={setSort} />
            <tbody>
              {shown.map((i) => (
                <tr key={i.id} className="cx-row" onClick={() => open(i.id)}>
                  <td className="cx-left">
                    <span className="cx-change">
                      <a
                        href={href(i.id, { budget })}
                        onClick={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          open(i.id);
                        }}
                      >
                        {i.repo}
                      </a>
                      <small>
                        <span className="cx-lang">{i.language}</span> {shortId(i.id)}
                        {i.jev_subset && <span className="cx-lang cx-lang-jev">full Jev</span>}
                      </small>
                    </span>
                  </td>
                  <td>{count(i.changed_tokens)}</td>
                  <td>{percent(i.discovery_recall)}</td>
                  {names.map((s) => {
                    const v = i.recall[s]?.[budget];
                    return (
                      <td key={s} className="cx-heat" style={heat(v)}>
                        {s in i.recall ? score(v) : ""}
                      </td>
                    );
                  })}
                </tr>
              ))}
              {!shown.length && (
                <tr>
                  <td colSpan={columns.length} className="cx-left cx-muted">
                    No change matches “{q}”.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <div className="cx-pager">
          <span>
            {rows.length ? `${current * PAGE + 1}–${current * PAGE + shown.length} of ${rows.length}` : "0 changes"}. A dash means
            the change needs no unchanged code; a blank means the strategy did not run on it.
          </span>
          {pages > 1 && (
            <div>
              <button type="button" className="cx-btn" disabled={current === 0} onClick={() => setPage(current - 1)}>
                <ChevronLeft /> Previous
              </button>
              <button type="button" className="cx-btn" disabled={current >= pages - 1} onClick={() => setPage(current + 1)}>
                Next <ChevronRight />
              </button>
            </div>
          )}
        </div>
      </div>
    </Section>
  );
}

function Glossary() {
  const terms = [
    ["Recall", "Share of the relevant code that the selection covers within the budget. The main measure."],
    ["Precision", "Share of the retrieved tokens that are relevant. Low precision wastes the reviewer's context."],
    ["Recall per 1K", "Recall divided by thousands of tokens used: how efficiently a strategy spends its budget."],
    ["Budget used", "Tokens selected as a share of the budget. Strategies that stop early leave room unused."],
    ["Shortlist recall", "Relevant code inside the top N of RRF, before any budget: the ceiling for reranking that shortlist."],
    ["nDCG@10", "How high the relevant code sits in the ranking, before any budget is applied."],
    ["File recall", "diffctx's paper metric: share of gold files (patch files plus annotated files) that the selection touches."],
    ["Intervals", "95% bootstrap intervals over changes. Overlapping intervals mean the difference may be chance."],
  ];
  return (
    <Section title="How to read this">
      <div className="cx-card">
        <dl className="cx-glossary" style={{ margin: 0 }}>
          {terms.map(([t, d]) => (
            <div key={t}>
              <dt>{t}</dt>
              <dd>{d}</dd>
            </div>
          ))}
        </dl>
      </div>
    </Section>
  );
}

function Dashboard({ report, state, set, open }) {
  const { view, files: scope, budget } = state;
  const st = report.strategies;
  const names = report.order.filter((s) => st[s]);
  const core = names.filter((s) => !st[s].subset);
  const has = report.candidate_set[view].scope_instances[scope] > 0;
  return (
    <>
      <Verdict report={report} />
      <div className="cx-controls">
        <BudgetControl report={report} value={budget} onChange={(b) => set({ budget: b })} />
        <Segments
          label="Files"
          value={scope}
          onChange={(f) => set({ files: f })}
          options={Object.entries(scopes).map(([key, [label]]) => [key, label])}
        />
        <Segments
          label="What counts"
          value={view}
          onChange={(v) => set({ view: v })}
          options={Object.entries(views).map(([key, v]) => [key, v.label, false, v.help])}
        />
      </div>
      <p className="cx-hint">
        {views[view].help} {report.compared} of {report.requested} changes compared; every strategy ranked the same candidates under the
        same budget rule.
      </p>

      <Section
        title="Leaderboard"
        help={`Within ${budgetName(budget, true)}${scope === "all" ? "" : `, ${scopes[scope][0].toLowerCase()} only`}. Click a column to sort; the best value in each quality column is highlighted.`}
      >
        {has ? (
          <Leaderboard report={report} core={core} view={view} scope={scope} budget={budget} />
        ) : (
          <div className="cx-card cx-empty-list">No completed change has relevant code in {scopes[scope][0].toLowerCase()}.</div>
        )}
      </Section>
      <Hybrids report={report} view={view} scope={scope} budget={budget} />
      <Paper report={report} core={core} budget={budget} />
      <Losses report={report} core={core} view={view} scope={scope} budget={budget} />
      <Matrix report={report} core={core} budget={budget} />
      <Subset report={report} budget={budget} />
      <Phases report={report} names={names} />
      <Usage report={report} names={names} />
      <Strata report={report} names={core} budget={budget} />
      <Scopes report={report} core={core} view={view} budget={budget} />
      <Changes report={report} names={names} budget={budget} open={open} />
      <Glossary />
    </>
  );
}

export default function ContextRetrieval() {
  const [report, setReport] = useState(undefined),
    [error, setError] = useState(""),
    [url, setUrl] = useState(readUrl);

  useEffect(() => {
    document.title = "Tortoise · Context retrieval";
    const ctl = new AbortController();
    get("/api/benchmarks/context-retrieval", ctl.signal)
      .then((d) => setReport(d.report))
      .catch((e) => !ctl.signal.aborted && setError(e.message));
    const back = () => setUrl(readUrl());
    addEventListener("popstate", back);
    return () => {
      ctl.abort();
      removeEventListener("popstate", back);
    };
  }, []);

  const ready = report && report.schema === 3;
  const state = useMemo(() => {
    if (!ready) return null;
    return {
      id: url.id,
      view: views[url.view] ? url.view : "context",
      budget: report.budgets.includes(url.budget) ? url.budget : report.main_budget,
      files: scopes[url.files] ? url.files : "all",
      strategy: report.strategies[url.strategy] ? url.strategy : null,
    };
  }, [ready, report, url]);

  function navigate(next, push) {
    const target = href(next.id === undefined ? state.id : next.id, { ...state, ...next });
    if (push) {
      history.pushState(null, "", target);
      scrollTo(0, 0);
    } else history.replaceState(null, "", target);
    setUrl(readUrl());
  }

  const head = (
    <div className="cx-head">
      <div>
        <h1>Context retrieval</h1>
        <p>
          Which strategy finds the code a reviewer needs to understand a pull request, and at what cost? Each strategy ranks the same
          candidates for real changes from public repositories, and is scored against code that annotators marked as needed.
        </p>
      </div>
      {ready && (
        <div className="cx-meta">
          <span className="cx-chip">
            <Database /> ContextBench Verified
          </span>
          <span className="cx-chip">
            <ChartNoAxesColumn /> <b>{report.compared}</b> changes
          </span>
          <span className="cx-chip">
            <CalendarDays /> {new Date(report.created_at).toLocaleDateString(undefined, { dateStyle: "medium" })}
          </span>
          <span className="cx-chip" title="Jev API spend in this workdir, against the configured cap">
            <Wallet /> Jev <b>{money(report.jev_usage_all_runs.cost_usd)}</b> of {money(report.cost_cap_usd)}
          </span>
        </div>
      )}
    </div>
  );

  const wrap = (body) => (
    <div className="cx">
      {head}
      {body}
    </div>
  );
  if (error)
    return wrap(
      <p className="cx-error" role="alert">
        {error}
      </p>,
    );
  if (report === undefined)
    return wrap(
      <p className="cx-muted" role="status">
        Loading results…
      </p>,
    );
  if (!ready)
    return wrap(
      <div className="cx-card cx-state">
        <FlaskConical />
        <h2>{report ? "These results are from an older version" : "No benchmark results yet"}</h2>
        <p>
          Run <code>python -m context_retrieval report --config configs/pilot50.toml</code> in <code>benchmarks/context-retrieval</code>,
          then reload this page.
        </p>
      </div>,
    );
  if (state.id)
    return (
      <div className="cx">
        <ContextInspector
          key={state.id}
          report={report}
          id={state.id}
          budget={state.budget}
          strategy={state.strategy}
          set={(next) => navigate(next)}
          home={href(null, { ...state, strategy: null })}
          back={() => navigate({ id: null, strategy: null }, true)}
        />
      </div>
    );
  return wrap(<Dashboard report={report} state={state} set={(next) => navigate(next)} open={(id) => navigate({ id }, true)} />);
}
