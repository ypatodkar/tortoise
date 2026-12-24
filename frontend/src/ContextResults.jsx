import React, { useMemo, useState } from "react";
import {
  ArrowLeft,
  ArrowLeftRight,
  ArrowRight,
  BookOpen,
  CalendarDays,
  Database,
  FlaskConical,
  Lightbulb,
  Lock,
  Monitor,
  Moon,
  Sun,
  TriangleAlert,
  Wallet,
} from "lucide-react";
import {
  CONTENDERS,
  ROLE,
  EVIDENCE,
  byRepository,
  changePairs,
  exploratory,
  ciPct,
  ciPts,
  failureGroups,
  family,
  paid,
  scoreboard,
  findings,
  frontier,
  includesZero,
  int,
  kTokens,
  leaderboard,
  ms,
  pct,
  preregistered,
  pts,
  pval,
  share,
  tone,
  usd,
} from "./resultsModel";
import { STRATEGY, TERMS } from "./resultsGlossary";
import { Evidence, Key, Panel, Seg, SortTable, Term, TipProvider, linear, logScale, useTip, useTipProps, useWidth } from "./resultsCharts";

const TICKS = [0, 0.25, 0.5, 0.75, 1];
const SECTIONS = [
  ["scoreboard", "Scoreboard"],
  ["verdict", "What we learned"],
  ["leaderboard", "Leaderboard"],
  ["complement", "Inside vs other files"],
  ["budget", "Budget"],
  ["cost", "Cost and speed"],
  ["losses", "Where code is lost"],
  ["h2h", "Head-to-head"],
  ["breakdowns", "Breakdowns"],
  ["method", "Method and limits"],
  ["glossary", "Glossary"],
];
const LOSS = [
  ["found", "Found", "found", null],
  ["missed_ranking", "Ranked too low", "ranking", "ranking_loss"],
  ["missed_budget", "Didn't fit", "budget", "budget_loss"],
  ["missed_discovery", "Never discovered", "discovery", "discovery"],
];

/* A strategy's name, with its definition on hover or focus. */
function StrategyName({ report, s, short }) {
  const def = { term: report.labels[s], text: `${STRATEGY[s] || ""} Technical: ${report.about[s]}.` };
  return (
    <span className="cr-name">
      <i className={`cr-key cr-key-dot cr-fill-${tone(s)}`} aria-hidden="true" />
      <Term def={def}>{short ? short(report.labels[s]) : report.labels[s]}</Term>
      {paid(s) && <span className="cr-tag">Paid</span>}
    </span>
  );
}

const shortLabel = (l) => l.replace("RRF + Jev, top ", "Jev top ").replace("BM25 + semantic (RRF)", "BM25 + semantic").replace(" (native)", "");

/* ============================================================================================
   Header
   ========================================================================================= */

function Header({ report, theme, setTheme, summary }) {
  const cost = report.cost;
  const repos = new Set(report.instances.map((i) => i.repo)).size;
  return (
    <header className="cr-head">
      <div>
        <p className="cr-eyebrow">
          {summary ? (
            <a className="cr-back" href={summary.href} onClick={summary.onClick}>
              <ArrowLeft aria-hidden="true" /> Summary
            </a>
          ) : null}
          Context-retrieval benchmark · full evidence
        </p>
        <h1>Which code should Tortoise show a reviewer next to a pull request?</h1>
        <p className="cr-sub">
          A reviewer, or an LLM, needs more than the diff to judge a change. We tested {report.order.filter((s) => s !== "ppr_jev").length}{" "}
          <Term k="strategy">strategies</Term> for choosing that extra code on {int(report.evaluated)} real{" "}
          <Term k="change">changes</Term> from {repos} open-source repositories, and scored each against code people marked as{" "}
          <Term k="needed">needed</Term>.
          {report.confirmation && (
            <>
              {" "}Then we combined the two best and tested the combination on the {int(report.confirmation.instances)} changes held out for it.
            </>
          )}
        </p>
      </div>
      <div className="cr-head-side">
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
        <div className="cr-chips">
          <span className="cr-chip">
            <Database aria-hidden="true" /> <b>{int(report.evaluated)}</b> of {int(report.requested)} changes scored
          </span>
          {report.frozen && (
            <span className="cr-chip" title={`Code ${report.frozen.code_sha256.slice(0, 12)}, run ${report.frozen.fingerprint}`}>
              <Lock aria-hidden="true" /> Settings frozen {fmtDate(report.frozen.frozen_at)}
            </span>
          )}
          <span className="cr-chip">
            <CalendarDays aria-hidden="true" /> Report {fmtDate(report.created_at)}
          </span>
          <span className="cr-chip" title="Jev API spend on this run's ledger, against the configured cap">
            <Wallet aria-hidden="true" /> Jev spend <b>${cost.ledger.cost_usd.toFixed(2)}</b> of ${cost.cap_usd.toFixed(2)}
          </span>
          {report.confirmation && (
            <span className="cr-chip" title={`Confirmation run ${report.confirmation.fingerprint}, its own Jev ledger and cap`}>
              <FlaskConical aria-hidden="true" /> Confirmation {fmtDate(report.confirmation.created_at)} · Jev <b>${report.confirmation.cost.ledger.cost_usd.toFixed(2)}</b>
            </span>
          )}
        </div>
      </div>
    </header>
  );
}

function fmtDate(s) {
  const d = new Date(String(s).replace(/\+0000$/, "Z"));
  return isNaN(d) ? s : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
}

/* ============================================================================================
   Verdict
   ========================================================================================= */

/* Small horizontal bars with optional whiskers, 0–100%, for the verdict cards. */
function MiniBars({ rows, label }) {
  const tip = useTipProps();
  return (
    <div className="cr-mini" role="img" aria-label={label}>
      {rows.map((r) =>
        r.head ? (
          <div key={r.key} className="cr-mini-group">
            {r.head}
          </div>
        ) : (
        <div key={r.key} className="cr-mini-row" {...tip({ title: r.name, rows: [{ value: pct(r.v), label: r.ci ? `95% CI ${ciPct(r.ci)}` : r.note || "" }] }, `${r.name}: ${pct(r.v)}`)} tabIndex={-1}>
          <span className="cr-mini-name">{r.name}</span>
          <span className="cr-mini-track">
            <i className={`cr-bar cr-fill-${r.tone}`} style={{ width: r.v * 100 + "%" }} />
            {r.ci && <u className="cr-whisker" style={{ left: r.ci[0] * 100 + "%", width: (r.ci[1] - r.ci[0]) * 100 + "%" }} />}
          </span>
          <b className="cr-mini-val">{pct(r.v, 0)}</b>
        </div>
        ),
      )}
    </div>
  );
}

/* Differences with their intervals around a zero line, for the verdict cards. */
function MiniDiff({ rows, label }) {
  const reach = Math.max(...rows.flatMap((r) => [Math.abs(r.ci[0]), Math.abs(r.ci[1])])) * 1.1;
  const at = (v) => 50 + (v / reach) * 50;
  return (
    <div className="cr-mini cr-mini-diffwrap" role="img" aria-label={label}>
      {rows.map((r) => (
        <div key={r.key} className="cr-mini-row">
          <span className="cr-mini-name">{r.name}</span>
          <span className="cr-mini-track cr-mini-diff">
            <s className="cr-zero" style={{ left: "50%" }} />
            <u className="cr-whisker cr-whisker-strong" style={{ left: at(r.ci[0]) + "%", width: at(r.ci[1]) - at(r.ci[0]) + "%" }} />
            <i className="cr-dot cr-fill-ink" style={{ left: at(r.v) + "%" }} />
          </span>
          <b className="cr-mini-val">{pts(r.v)}</b>
        </div>
      ))}
      <div className="cr-mini-axis">
        <span>worse</span>
        <span>0</span>
        <span>better</span>
      </div>
    </div>
  );
}

function Verdict({ report, f, setCohort }) {
  const L = report.labels;
  const V = report.cohorts.validation;
  const tieTop = ["ppr", "hybrid@100", "hybrid@200"].every((s) => f.tiedTop.includes(s));
  const outsideNoOverlap = f.ppr.outside_ci && f.h200.outside_ci && f.ppr.outside_ci[1] < f.h200.outside_ci[0];
  const ratio = f.h200.outside / f.ppr.outside;
  const cards = [
    f.conf && {
      key: "combo",
      title: <>Combining them wins: PPR for the edited files plus Jev for the rest beats both, on changes held out for the test.</>,
      body: (
        <>
          On {f.conf.C.instances} changes where Jev had never run, PPR + Jev found {pct(f.conf.combo.recall)} of the needed code, against{" "}
          {pct(f.conf.ppr.recall)} for PPR and {pct(f.conf.h200.recall)} for the top-200 hybrid: {pts(f.conf.vsPpr.delta)} (95% interval{" "}
          {ciPts(f.conf.vsPpr.cluster_ci)}) and {pts(f.conf.vsH200.delta)} ({ciPts(f.conf.vsH200.cluster_ci)}). It costs the same as the top-200 hybrid.
        </>
      ),
      figure: (
        <MiniBars
          label="Recall on the held-out changes"
          rows={[f.conf.combo, f.conf.ppr, f.conf.h200].map((r) => ({ key: r.s, name: shortLabel(r.label), v: r.recall, ci: r.ci, tone: tone(r.s) }))}
        />
      ),
      badge: <Evidence kind={f.conf.passed ? "confirmed" : f.conf.vsPpr && includesZero(f.conf.vsPpr.cluster_ci) ? "tie" : "mixed"} n={f.conf.vsPpr.n} />,
      why: `Both comparisons and the pass rule were written into configs/confirm249.toml and the run was frozen before any result existed. Each p < 0.001; both pass after Holm correction for two tests. ${f.conf.vsPpr.n} changes with needed code from ${f.conf.vsPpr.repositories} repositories, 8K tokens.`,
      action: () => {
        setCohort("confirmation");
        requestAnimationFrame(() => document.getElementById("leaderboard")?.scrollIntoView());
      },
      link: "leaderboard",
    },
    {
      key: "tie",
      title: tieTop ? (
        <>On their own, the free method PPR and our paid LLM hybrid tie.</>
      ) : (
        <>{L[f.leaderVal]} leads on unseen changes.</>
      ),
      body: (
        <>
          On {V.instances} validation changes PPR found {pct(f.ppr.recall)} of the needed code and RRF + Jev {pct(f.h200.recall)} (top 200); the gap
          could be anywhere from {ciPts(f.pprVsH200.cluster_ci)} points. Jev adds {pts(f.jevVsRrf100.delta)} to RRF, but RRF starts{" "}
          {pts(f.rrfVsPpr.delta).replace("−", "")} behind PPR.
          {f.conf && <> The held-out changes repeat the tie ({pts(f.conf.pprVsH200.delta)}, {ciPts(f.conf.pprVsH200.cluster_ci)}).</>}
        </>
      ),
      figure: (
        <MiniBars
          label="Recall on unseen changes"
          rows={[f.ppr, f.h100, f.h200].map((r) => ({ key: r.s, name: shortLabel(r.label), v: r.recall, ci: r.ci, tone: tone(r.s) }))}
        />
      ),
      badge: <Evidence kind="tie" n={f.pprVsH200.n} />,
      why: `Validation cohort, 8K tokens, repository-clustered 95% intervals. Jev against RRF and RRF against PPR are pre-registered questions 3 and 2, both confirmed.`,
      link: "h2h",
    },
    {
      key: "complement",
      title: <>Why combining works: PPR wins inside the edited files, the hybrid wins in other files.</>,
      body: (
        <>
          <Term k="inside">Inside the changed files</Term> PPR finds {pct(f.ppr.inside, 0)} of needed code against {pct(f.h200.inside, 0)} for
          the top-200 hybrid. <Term k="outside">In other files</Term> the hybrid finds {pct(f.h200.outside, 0)} against PPR's{" "}
          {pct(f.ppr.outside, 0)}, about {Math.round(ratio)}× as much.
          {f.conf && (
            <>
              {" "}On the held-out changes PPR + Jev keeps PPR's {pct(f.conf.combo.inside, 0)} inside and lifts other files from {pct(f.conf.ppr.outside, 0)} to{" "}
              {pct(f.conf.combo.outside, 0)}.
            </>
          )}
        </>
      ),
      figure: (
        <MiniBars
          label="Inside and outside recall, PPR and top-200 hybrid"
          rows={[
            { key: "gi", head: `Inside the changed files (n = ${f.ppr.inside_n})` },
            { key: "pi", name: "PPR", v: f.ppr.inside, tone: tone("ppr"), note: `${f.ppr.inside_n} changes; no interval in the report` },
            { key: "hi", name: "Jev top 200", v: f.h200.inside, tone: tone("hybrid@200"), note: `${f.h200.inside_n} changes; no interval in the report` },
            { key: "go", head: `In other files (n = ${f.ppr.outside_n})` },
            { key: "po", name: "PPR", v: f.ppr.outside, ci: f.ppr.outside_ci, tone: tone("ppr") },
            { key: "ho", name: "Jev top 200", v: f.h200.outside, ci: f.h200.outside_ci, tone: tone("hybrid@200") },
          ]}
        />
      ),
      badge: <Evidence kind="exploratory" n={f.ppr.outside_n} />,
      why: `Validation cohort. PPR against the hybrid by location was not a pre-registered comparison. ${
        outsideNoOverlap ? `Their intervals in other files do not overlap (${ciPct(f.ppr.outside_ci, 0)} vs ${ciPct(f.h200.outside_ci, 0)}). ` : ""
      }This pattern is what PPR + Jev was designed from, and the held-out test of that design is card 1.`,
      link: "complement",
    },
    {
      key: "diffctx",
      title: <>The leaders find about twice as much needed code as diffctx, the tool we started from.</>,
      body: (
        <>
          Across all {int(report.evaluated)} changes PPR finds {pct(f.fppr.recall)} against {pct(f.fdiff.recall)} for diffctx as shipped, and
          the hybrid beats it by {pts(f.jevVsDiffctx.delta)}. diffctx does slightly better at naming the right files, though: RRF's{" "}
          <Term k="file_recall">file recall</Term> is {pts(f.rrfVsDiffctxFile.delta).replace("−", "")} lower.
        </>
      ),
      figure: (
        <MiniDiff
          label="Against diffctx: needed code found and files named"
          rows={[
            { key: "a", name: "Code found", v: f.jevVsDiffctx.delta, ci: f.jevVsDiffctx.cluster_ci },
            { key: "b", name: "Files named", v: f.rrfVsDiffctxFile.delta, ci: f.rrfVsDiffctxFile.cluster_ci },
          ]}
        />
      ),
      badge: <Evidence kind={f.status[1] === "supported" ? "confirmed" : "mixed"} n={f.jevVsDiffctx.n} />,
      why: `Pre-registered question 1, Holm-corrected; each comparison is significant but they point different ways, hence mixed. Needed code: validation, n = ${f.jevVsDiffctx.n}. Files: all changes, n = ${f.rrfVsDiffctxFile.n}.`,
      link: "method",
    },
  ];
  return (
    <section className="cr-verdict" id="verdict" aria-labelledby="verdict-h">
      <div className="cr-verdict-head">
        <h2 id="verdict-h">What we learned</h2>
        <p>
          All figures are the share of needed code found within an 8K-token <Term k="budget">budget</Term> (
          <Term k="recall">recall</Term>). {f.significant} of {f.tested} <Term k="preregistered">pre-registered</Term> comparisons are significant
          after <Term k="holm">Holm correction</Term>. Each card names the changes it uses; these findings don't follow the cohort switch above.
        </p>
      </div>
      <div className="cr-cards">
        {cards.filter(Boolean).map((c, i) => (
          <article key={c.key} className="cr-card">
            <div className="cr-card-top">
              <span className="cr-num">{i + 1}</span>
              {c.badge}
            </div>
            <h3>{c.title}</h3>
            <p className="cr-card-body">{c.body}</p>
            {c.figure}
            <p className="cr-card-why">{c.why}</p>
            <a
              className="cr-more"
              href={"#" + c.link}
              onClick={
                c.action
                  ? (e) => {
                      e.preventDefault();
                      c.action();
                    }
                  : undefined
              }
            >
              {c.action ? "See it on the held-out changes" : "See the evidence"} <ArrowRight aria-hidden="true" />
            </a>
          </article>
        ))}
      </div>
      <EvidenceKey />
      <NextSteps report={report} f={f} />
    </section>
  );
}

function EvidenceKey() {
  return (
    <dl className="cr-evkey" aria-label="What the evidence labels mean">
      {Object.keys(EVIDENCE).map((k) => (
        <div key={k}>
          <dt>
            <Evidence kind={k} />
          </dt>
          <dd>{EVIDENCE[k].text}</dd>
        </div>
      ))}
    </dl>
  );
}

function NextSteps({ report, f }) {
  const lf = f.lossesFull;
  const h200 = report.cohorts.validation.leaderboard["hybrid@200"];
  const h100 = report.cohorts.validation.leaderboard["hybrid@100"];
  const tie200 = includesZero(f.h200VsH100.cluster_ci);
  const c = f.conf;
  return (
    <div className="cr-next">
      <h3>
        <Lightbulb aria-hidden="true" /> What we should do next
      </h3>
      <ol>
        {c && c.passed ? (
          <li>
            <b>Use PPR + Jev for reviews.</b> Fill the edited files from PPR and give PPR's slots in other files to the top-200 hybrid. On held-out
            changes it beat PPR by {pts(c.vsPpr.delta)} for {usd(c.combo.cost)} per change and {ms(c.combo.p50)} at the median.
          </li>
        ) : (
          <li>
            <b>Test a combination next.</b> Let PPR cover the edited files and Jev cover the rest of the repository. Write the test down before
            running it, on fresh changes.
          </li>
        )}
        <li>
          <b>Keep PPR as the free fallback.</b> When Jev is unavailable, PPR alone ties the hybrid at no cost ({ms(f.ppr.p50)} per change at the
          median). Watch the slow tail: 1 change in 20 takes over {ms(f.ppr.p95)}, mostly building the code graph for large repositories.
        </li>
        <li>
          <b>Work on ranking code in other files next.</b>{" "}
          {c ? (
            <>
              Even with PPR + Jev, {share(c.losses.outside.missed_ranking)} of the needed code in other files was a candidate but{" "}
              <Term k="ranking_loss">ranked too low</Term>, and {share(c.losses.outside.missed_discovery)} was never discovered; inside the edited files
              it finds {share(c.losses.inside.found)}.
            </>
          ) : (
            <>
              Across all changes, {share(lf.all.missed_ranking)} of the needed code was a candidate but PPR <Term k="ranking_loss">ranked it too low</Term>;{" "}
              {share(lf.all.missed_discovery)} was never discovered and {share(lf.all.missed_budget)} didn't fit.
            </>
          )}
        </li>
        <li>
          <b>Try a 100-candidate shortlist to halve Jev's cost.</b> On its own, top 100 costs {usd(h100.cost_usd)} per change against{" "}
          {usd(h200.cost_usd)} for top 200
          {tie200 ? `, with no credible difference between them (${pts(f.h200VsH100.delta)}, interval ${ciPts(f.h200VsH100.cluster_ci)})` : ""}. PPR + Jev
          was tested only with top 200, so this needs its own test.
        </li>
      </ol>
    </div>
  );
}

/* ============================================================================================
   Cohort bar
   ========================================================================================= */

function CohortBar({ report, cohort, setCohort }) {
  const c = report.cohorts[cohort];
  const [role, roleLabel] = ROLE[cohort] || ["descriptive", "Descriptive"];
  return (
    <div className="cr-bar-sticky">
      <div className="cr-cohorts" role="group" aria-label="Which changes the evidence below uses">
        <span className="cr-seg-label">Evidence from</span>
        {report.cohort_order.map((k) => {
          const x = report.cohorts[k];
          const [r, rl] = ROLE[k] || ["descriptive", "Descriptive"];
          return (
            <button
              key={k}
              type="button"
              aria-pressed={k === cohort}
              className={`cr-cohort cr-role-${r}`}
              onClick={() => setCohort(k)}
              title={x.description}
            >
              <b>{x.label}</b>
              <small>
                {int(x.instances)} changes · {rl.toLowerCase()}
              </small>
            </button>
          );
        })}
      </div>
      <nav className="cr-toc" aria-label="Sections">
        {SECTIONS.map(([id, name]) => (
          <a key={id} href={"#" + id}>
            {name}
          </a>
        ))}
      </nav>
      <p className={`cr-cohort-note cr-role-${role}`}>
        {role === "exploratory" && <TriangleAlert aria-hidden="true" />}
        <span>
          <b>
            {c.label}: {roleLabel.toLowerCase()}.
          </b>{" "}
          {c.description} {int(c.compared)} changes compared ({int(c.with_context)} need unchanged code) from {c.repositories} repositories,
          at {kTokens(c.budget)} tokens.
          {role === "exploratory" && " These changes were examined while choosing settings, so treat every result here as a hint."}
          {role === "descriptive" && " It mixes the exploratory pilot with unseen changes, so it describes rather than confirms."}
          {cohort === "full" && " The paid LLM hybrid did not run on all of these changes, so it is absent here."}
          {cohort === "confirmation" &&
            " PPR + Jev was designed on the validation changes, so it is tested here; diffctx, semantic and Aider did not run in this test."}
          {exploratory(report, cohort).length > 0 &&
            ` ${exploratory(report, cohort).map((s) => report.labels[s]).join(" and ")} was scored here afterwards from saved Jev answers; it was designed on the validation changes, so its results here are exploratory.`}
        </span>
      </p>
    </div>
  );
}

/* A strategy added to the main run's cohorts after its design had looked at those changes. */
function ExploreTag() {
  return (
    <span className="cr-tag cr-tag-explore" title="Designed after looking at the validation changes: exploratory here. Tested on the held-out confirmation changes.">
      Exploratory
    </span>
  );
}

function ExploreNote({ report, strategies, setCohort }) {
  const names = strategies.map((s) => report.labels[s]).join(" and ");
  const held = report.cohorts.confirmation;
  return (
    <p className="cr-sb-explore">
      <FlaskConical aria-hidden="true" />
      <span>
        <b>{names} is marked exploratory here.</b> It was scored on these changes afterwards from saved Jev answers (no new Jev spend), but it was
        designed by looking at the validation changes, so a lead here is expected and proves little.
        {held && setCohort && (
          <>
            {" "}
            Its fair test is the{" "}
            <button type="button" className="cr-linkbtn" onClick={() => setCohort("confirmation")}>
              held-out confirmation cohort
            </button>
            .
          </>
        )}
      </span>
    </p>
  );
}

/* ============================================================================================
   Scoreboard: what each strategy was supposed to find versus what it sent
   ========================================================================================= */

const SB_COLS = [
  { key: "recall", group: "code", label: "Recall", term: "recall", hint: "needed pieces found" },
  { key: "precision", group: "code", label: "Precision", term: "precision", hint: "of tokens it sent" },
  { key: "f1", group: "code", label: "F1", term: "f1", hint: "balance of both" },
  { key: "fileRecall", group: "files", label: "Recall", term: "file_recall", hint: "needed files touched" },
  { key: "filePrecision", group: "files", label: "Precision", term: "file_precision", hint: "of files it sent" },
  { key: "fileF1", group: "files", label: "F1", term: "f1", hint: "balance of both" },
];

function ScoreCell({ v, max, best, children }) {
  return (
    <td className={"cr-sb-cell" + (best ? " cr-sb-best" : "")}>
      <span className="cr-sb-v">{pct(v)}</span>
      {children}
      <span className="cr-sb-bar" aria-hidden="true">
        <i style={{ width: max ? (v / max) * 100 + "%" : 0 }} />
      </span>
    </td>
  );
}

function Scoreboard({ report, cohort, setCohort }) {
  const c0 = report.cohorts[cohort];
  const [pick, setPick] = useState(null);
  const budget = pick && c0.leaderboard[c0.strategies[0]].budgets[pick] ? pick : String(c0.budget);
  const { rows, headline, cohort: c } = useMemo(() => scoreboard(report, cohort, budget), [report, cohort, budget]);
  const [sort, setSort] = useState({ key: "recall", desc: true });
  const shown = [...rows].sort((a, b) => ((a[sort.key] ?? -1) - (b[sort.key] ?? -1)) * (sort.desc ? -1 : 1));
  const max = Object.fromEntries(SB_COLS.map((col) => [col.key, Math.max(...rows.map((r) => r[col.key] ?? 0))]));
  const bestOf = (k) => rows.reduce((a, r) => ((r[k] ?? -1) > (a[k] ?? -1) ? r : a), rows[0]);
  const top = rows[0];
  const bestP = bestOf("precision");
  const bestF = bestOf("f1");
  const bestFile = bestOf("fileRecall");
  const tiedTop = headline ? rows.filter((r) => r.tied && r.s !== top.s) : [];
  const L = (s) => shortLabel(report.labels[s]);
  const explore = exploratory(report, cohort);
  const list = (xs) => (xs.length < 2 ? xs.join("") : xs.slice(0, -1).join(", ") + " and " + xs[xs.length - 1]);
  const head = (col) => (
    <th key={col.key} scope="col" aria-sort={sort.key === col.key ? (sort.desc ? "descending" : "ascending") : undefined}>
      <button type="button" onClick={() => setSort({ key: col.key, desc: sort.key === col.key ? !sort.desc : true })}>
        {col.label}
        <span aria-hidden="true" className="cr-sortmark">
          {sort.key === col.key ? (sort.desc ? "↓" : "↑") : ""}
        </span>
      </button>
      <small>{col.hint}</small>
    </th>
  );
  return (
    <div className={`cr-evidence cr-role-${(ROLE[cohort] || ["descriptive"])[0]}`}>
      <section className="cr-panel cr-sb" id="scoreboard" aria-labelledby="scoreboard-h">
        <header className="cr-panel-head">
          <div className="cr-panel-titles">
            <p className="cr-q">What was each strategy supposed to find, and what did it send?</p>
            <h2 id="scoreboard-h">Scoreboard: every strategy against the answer key</h2>
            <div className="cr-lede">
              For each change, the benchmark knows which existing code a developer needed to understand it: the{" "}
              <Term k="needed">answer key</Term>. Each strategy then chose up to {kTokens(budget)} tokens of code to show next to the change. We score
              what it chose against the answer key:
            </div>
          </div>
        </header>
        <ul className="cr-sb-defs">
          <li>
            <b>
              <Term k="recall">Recall</Term>
            </b>{" "}
            How much of the needed code it found. Low recall means the reviewer misses context.
          </li>
          <li>
            <b>
              <Term k="precision">Precision</Term>
            </b>{" "}
            How much of what it sent was needed. Low precision means noise.
          </li>
          <li>
            <b>
              <Term k="f1">F1</Term>
            </b>{" "}
            One number that is high only when both are.
          </li>
        </ul>
        <div className="cr-panel-controls">
          <Seg
            label="Budget"
            value={budget}
            onChange={setPick}
            options={report.budgets.map((b) => [b, kTokens(b), `${int(+b)} tokens${b === String(c.budget) ? " (headline)" : ""}`])}
          />
        </div>
        <div className="cr-sb-read">
          <p>
            <b>Reading the top row:</b> {L(top.s)} found {pct(top.recall, 0)} of the needed pieces of code. Of the {int(Math.round(top.tokens))} tokens it sent
            on average, {pct(top.precision, 0)} were on the answer key.
          </p>
          <p>
            <b>Most needed code found:</b> {L(top.s)}
            {tiedTop.length > 0 && <>, tied with {list(tiedTop.map((r) => L(r.s)))}</>}. <b>Highest precision:</b> {L(bestP.s)} ({pct(bestP.precision)}).{" "}
            <b>Highest F1:</b> {L(bestF.s)} ({pct(bestF.f1)}). <b>Most needed files touched:</b> {L(bestFile.s)} ({pct(bestFile.fileRecall)}). Precision and
            F1 have no intervals, so gaps of a point or two there may be noise.
          </p>
          {explore.length > 0 && <ExploreNote report={report} strategies={explore} setCohort={setCohort} />}
        </div>
        <div className="cr-panel-body">
          <div className="cr-tablewrap">
            <table className="cr-table cr-sb-table">
              <caption className="cr-sr">
                Recall, precision and F1 for code and for files, {c.label} cohort, {kTokens(budget)} tokens
              </caption>
              <thead>
                <tr className="cr-sb-groups">
                  <td />
                  <th scope="colgroup" colSpan={3}>
                    Code
                  </th>
                  <th scope="colgroup" colSpan={3}>
                    Files
                  </th>
                  <td />
                </tr>
                <tr>
                  <th scope="col" className="cr-left">
                    Strategy
                  </th>
                  {SB_COLS.map(head)}
                  <th scope="col" aria-sort={sort.key === "tokens" ? (sort.desc ? "descending" : "ascending") : undefined}>
                    <button type="button" onClick={() => setSort({ key: "tokens", desc: sort.key === "tokens" ? !sort.desc : true })}>
                      Tokens sent
                      <span aria-hidden="true" className="cr-sortmark">
                        {sort.key === "tokens" ? (sort.desc ? "↓" : "↑") : ""}
                      </span>
                    </button>
                    <small>per change</small>
                  </th>
                </tr>
              </thead>
              <tbody>
                {shown.map((r) => (
                  <tr key={r.s}>
                    <th scope="row" className="cr-left">
                      <span className="cr-sb-name">
                        <StrategyName report={report} s={r.s} short={shortLabel} />
                        {explore.includes(r.s) && <ExploreTag />}
                        {headline && r.tied && (
                          <span className="cr-tag cr-sb-tie">{rows.filter((x) => x.tied).length > 1 ? "Tied for first" : "Leader"}</span>
                        )}
                      </span>
                    </th>
                    <ScoreCell v={r.recall} max={max.recall} best={r.s === top.s}>
                      <small className="cr-sb-ci">{ciPct(r.ci, 0)}</small>
                    </ScoreCell>
                    <ScoreCell v={r.precision} max={max.precision} best={r.s === bestP.s} />
                    <ScoreCell v={r.f1} max={max.f1} best={r.s === bestF.s} />
                    <ScoreCell v={r.fileRecall} max={max.fileRecall} best={r.s === bestFile.s} />
                    <ScoreCell v={r.filePrecision} max={max.filePrecision} best={r.s === bestOf("filePrecision").s} />
                    <ScoreCell v={r.fileF1} max={max.fileF1} best={r.s === bestOf("fileF1").s} />
                    <td className="cr-sb-cell">
                      <span className="cr-sb-v">{r.tokens == null ? "—" : int(Math.round(r.tokens))}</span>
                      {r.utilization != null && <small className="cr-sb-ci">{pct(r.utilization, 0)} full</small>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <footer className="cr-panel-foot">
          Bold marks the best value in each column; bars are scaled to that best value. Code scores use the {int(top.n)} changes that need unchanged
          code; file scores use all {int(rows[0].fileN)} compared changes. Only recall has been tested statistically (the range under it is its 95%
          interval{headline ? ", and \u201ctied for first\u201d comes from the report\u2019s paired test against the leader" : `; ties are tested only at ${kTokens(c.budget)}`}).
          Precision and F1 have no intervals, so small differences in them may be noise. F1 is not in the report: it is computed here from the average
          recall and average precision. Precision is low for everyone because each strategy fills nearly its whole budget while the needed code is
          often much smaller; diffctx stops by its own rule and can leave budget unused. To see the needed code next to what a strategy sent for one
          change, open a change from <a href="#h2h">Head-to-head</a>.
        </footer>
      </section>
    </div>
  );
}

/* ============================================================================================
   Leaderboard
   ========================================================================================= */

function Axis100({ oracle }) {
  return (
    <div className="cr-axis" aria-hidden="true">
      {TICKS.map((t) => (
        <span key={t} style={{ left: t * 100 + "%" }}>
          {t * 100}%
        </span>
      ))}
      {oracle != null && (
        <span className="cr-axis-ref" style={{ left: oracle * 100 + "%" }}>
          Best possible {pct(oracle, 0)}
        </span>
      )}
    </div>
  );
}

function Grid100({ oracle }) {
  return (
    <>
      {TICKS.map((t) => (
        <s key={t} className="cr-grid" style={{ left: t * 100 + "%" }} />
      ))}
      {oracle != null && <s className="cr-ref" style={{ left: oracle * 100 + "%" }} />}
    </>
  );
}

function Leaderboard({ report, cohort }) {
  const { rows, leader, budget, cohort: c } = useMemo(() => leaderboard(report, cohort), [report, cohort]);
  const tip = useTipProps();
  const oracle = c.oracle[budget];
  const tied = rows.filter((r) => r.tied);
  const behind = rows.filter((r) => !r.tied);
  const L = report.labels;
  const explore = exploratory(report, cohort);
  const row = (r) => {
    const content = {
      title: r.label,
      rows: [
        { value: pct(r.recall), label: `of needed code, 95% CI ${ciPct(r.ci)}`, tone: tone(r.s), shape: "dot" },
        r.vs && { value: pts(r.vs.delta), label: `vs ${L[leader]}, 95% CI ${ciPts(r.vs.cluster_ci)}, ${r.tied ? "tied" : "credibly behind"} (n = ${r.vs.n})` },
        { value: usd(r.cost), label: "per change" },
        { value: ms(r.p50), label: `median time · p95 ${ms(r.p95)}` },
      ].filter(Boolean),
      note: `${r.n} changes with needed code.`,
    };
    return (
      <div key={r.s} className="cr-lb-row" role="row">
        <span role="rowheader" className="cr-lb-name">
          <StrategyName report={report} s={r.s} />
          {explore.includes(r.s) && <ExploreTag />}
        </span>
        <span role="cell" className="cr-lb-track" {...tip(content, `${r.label}: ${pct(r.recall)}, interval ${ciPct(r.ci)}`)}>
          <Grid100 oracle={oracle} />
          <u className="cr-whisker cr-whisker-strong" style={{ left: r.ci[0] * 100 + "%", width: (r.ci[1] - r.ci[0]) * 100 + "%" }} />
          <i className={`cr-dot cr-fill-${tone(r.s)}`} style={{ left: r.recall * 100 + "%" }} />
        </span>
        <span role="cell" className="cr-lb-val">
          <b>{pct(r.recall)}</b>
          <small>{ciPct(r.ci)}</small>
        </span>
        <span role="cell" className="cr-lb-num">
          {r.vs ? (
            <>
              {pts(r.vs.delta)}
              <small>{ciPts(r.vs.cluster_ci)}</small>
            </>
          ) : (
            <span className="cr-muted">Leader</span>
          )}
        </span>
        <span role="cell" className="cr-lb-num">
          {usd(r.cost)}
        </span>
        <span role="cell" className="cr-lb-num">
          {ms(r.p50)}
        </span>
      </div>
    );
  };
  const table = (
    <SortTable
      caption="All metrics for every strategy"
      rowKey={(r) => r.s}
      columns={[
        { key: "name", label: "Strategy", left: true, render: (r) => r.label },
        { key: "recall", label: "Recall", value: (r) => r.recall, render: (r) => pct(r.recall) },
        { key: "ci", label: "95% CI (clustered)", render: (r) => ciPct(r.ci) },
        { key: "n", label: "n", value: (r) => r.n },
        { key: "vs", label: "vs leader", value: (r) => r.vs?.delta ?? 0, render: (r) => (r.vs ? `${pts(r.vs.delta)} [${ciPts(r.vs.cluster_ci)}]` : "Leader") },
        { key: "tied", label: "Tied with leader", render: (r) => (r.tied ? "Yes" : "No") },
        { key: "inside", label: "Inside", value: (r) => r.inside, render: (r) => pct(r.inside) },
        { key: "outside", label: "Other files", value: (r) => r.outside, render: (r) => pct(r.outside) },
        { key: "tp", label: "Token precision", value: (r) => r.token_precision, render: (r) => pct(r.token_precision) },
        { key: "fr", label: "File recall", value: (r) => r.file_recall, render: (r) => pct(r.file_recall) },
        { key: "fp", label: "File precision", value: (r) => r.file_precision, render: (r) => pct(r.file_precision) },
        { key: "nt", label: "Non-trivial files", value: (r) => r.nontrivial, render: (r) => pct(r.nontrivial) },
        { key: "ndcg", label: "nDCG@10", value: (r) => r.ndcg, render: (r) => (r.ndcg == null ? "—" : r.ndcg.toFixed(3)) },
        { key: "mrr", label: "MRR", value: (r) => r.mrr, render: (r) => (r.mrr == null ? "—" : r.mrr.toFixed(3)) },
        { key: "p50", label: "Median time", value: (r) => r.p50, ascending: true, render: (r) => ms(r.p50) },
        { key: "p95", label: "p95 time", value: (r) => r.p95, ascending: true, render: (r) => ms(r.p95) },
        { key: "cost", label: "Cost / change", value: (r) => r.cost, ascending: true, render: (r) => usd(r.cost) },
      ]}
      rows={rows}
      initial={{ key: "recall", desc: true }}
    />
  );
  return (
    <Panel
      id="leaderboard"
      question="Who finds the most needed code?"
      title={`Leaderboard at ${kTokens(budget)} tokens`}
      lede={
        <>
          The dot is the average share of needed code found; the whisker is its <Term k="ci">95% interval</Term>, <Term k="clustered">clustered</Term>{" "}
          by repository. Strategies are <Term k="tied">tied</Term> with the leader when their measured difference from it could be zero. Every strategy
          is compared on the same {int(c.compared)} changes, {int(rows[0].n)} of which need unchanged code.
        </>
      }
      table={table}
      foot={
        <>
          The dashed line is the <Term k="oracle">best possible</Term> selection from the same candidates and budget ({pct(oracle)}). File recall,
          precision, nDCG and MRR are in the table view.
          {c.partial.length > 0 && ` Partial coverage: ${c.partial.map((s) => `${L[s]} (${c.coverage[s]} of ${c.instances})`).join(", ")}.`}
          {explore.length > 0 &&
            ` ${explore.map((s) => L[s]).join(" and ")} ${explore.length > 1 ? "were" : "was"} added after the run and designed on the validation changes: its place here is exploratory. Its test is the held-out confirmation cohort.`}
        </>
      }
    >
      <div className="cr-lb" role="table" aria-label={`Leaderboard, ${c.label} cohort`}>
        <div className="cr-lb-row cr-lb-headrow" role="row">
          <span role="columnheader">Strategy</span>
          <span role="columnheader" className="cr-lb-track cr-lb-axis">
            <Axis100 oracle={oracle} />
          </span>
          <span role="columnheader" className="cr-lb-val">
            Needed code found
          </span>
          <span role="columnheader" className="cr-lb-num">
            vs leader
          </span>
          <span role="columnheader" className="cr-lb-num">
            Cost / change
          </span>
          <span role="columnheader" className="cr-lb-num">
            <Term k="latency">Median time</Term>
          </span>
        </div>
        <div className="cr-lb-group cr-lb-tied" role="rowgroup">
          <p className="cr-lb-grouphead">
            {tied.length === 1
              ? "Clear leader: every other strategy is credibly behind"
              : `Tied for first: the data can't separate ${tied.length === 2 ? "these two" : `these ${tied.length}`}`}
          </p>
          {tied.map(row)}
        </div>
        {behind.length > 0 && (
          <div className="cr-lb-group" role="rowgroup">
            <p className="cr-lb-grouphead">Credibly behind {L[leader]}</p>
            {behind.map(row)}
          </div>
        )}
      </div>
    </Panel>
  );
}

/* ============================================================================================
   Complementarity: inside vs other files
   ========================================================================================= */

function Complement({ report, cohort }) {
  const { rows, cohort: c } = useMemo(() => leaderboard(report, cohort), [report, cohort]);
  const tip = useTipProps();
  const inLead = [...rows].sort((a, b) => b.inside - a.inside)[0];
  const outLead = [...rows].sort((a, b) => b.outside - a.outside)[0];
  const ppr = rows.find((r) => r.s === "ppr");
  const insideN = rows[0].inside_n,
    outsideN = rows[0].outside_n;
  const panel = (key, title, n, ref, refLabel) => (
    <div className="cr-cmp-head" aria-hidden="true">
      <b>{title}</b>
      <small>{n} changes</small>
    </div>
  );
  const bar = (r, key) => {
    const v = r[key],
      ci = r[key + "_ci"];
    const end = Math.max(v, ci ? ci[1] : v);
    const content = {
      title: `${r.label}, ${key === "inside" ? "inside the changed files" : "in other files"}`,
      rows: [{ value: pct(v), label: ci ? `95% CI ${ciPct(ci)}` : "no interval in the report", tone: tone(r.s) }],
      note: `${r[key + "_n"]} changes with needed code here.`,
    };
    return (
      <span className="cr-cmp-track" {...tip(content, `${r.label} ${key === "inside" ? "inside" : "other files"}: ${pct(v)}`)}>
        <Grid100 oracle={key === "inside" ? c.discovery.inside_recall : c.discovery.outside_recall} />
        <i className={`cr-hbar cr-fill-${tone(r.s)}`} style={{ width: v * 100 + "%" }} />
        {ci && <u className="cr-whisker" style={{ left: ci[0] * 100 + "%", width: (ci[1] - ci[0]) * 100 + "%" }} />}
        <b className="cr-hbar-label" style={{ left: `calc(${end * 100}% + 6px)` }}>
          {pct(v, 0)}
        </b>
      </span>
    );
  };
  const table = (
    <SortTable
      caption="Recall inside the changed files and in other files"
      rowKey={(r) => r.s}
      columns={[
        { key: "name", label: "Strategy", left: true, render: (r) => r.label },
        { key: "inside", label: "Inside changed files", value: (r) => r.inside, render: (r) => pct(r.inside) },
        { key: "in_n", label: "n", render: (r) => r.inside_n },
        { key: "outside", label: "In other files", value: (r) => r.outside, render: (r) => pct(r.outside) },
        { key: "out_ci", label: "95% CI", render: (r) => ciPct(r.outside_ci) },
        { key: "out_n", label: "n", render: (r) => r.outside_n },
      ]}
      rows={rows}
      initial={{ key: "inside", desc: true }}
    />
  );
  return (
    <Panel
      id="complement"
      question="Do the best strategies find the same code?"
      title="Inside the edited files vs in other files"
      lede={
        <>
          <b>
            {inLead.label} finds the most needed code <Term k="inside">inside the changed files</Term> ({pct(inLead.inside, 0)})
            {outLead.s !== inLead.s ? (
              <>
                ; {outLead.label} finds the most <Term k="outside">in other files</Term> ({pct(outLead.outside, 0)}
                {ppr && outLead.s !== "ppr" ? `, against ${pct(ppr.outside, 0)} for PPR` : ""}).
              </>
            ) : (
              "."
            )}
          </b>{" "}
          Code in other files is much harder for every strategy. Both panels use the same 0–100% scale.
        </>
      }
      badge={<Evidence kind="exploratory" />}
      table={table}
      foot={
        <>
          The dashed line in each panel is how much needed code <Term k="discovery">discovery</Term> found there at all (
          {pct(c.discovery.inside_recall, 0)} inside, {pct(c.discovery.outside_recall, 0)} in other files): no strategy can pass it. Whiskers are
          95% clustered intervals; the report has none for inside recall. Only changes with needed code in that place count, so the two panels
          use different changes.
        </>
      }
    >
      <div className="cr-cmp">
        <div className="cr-cmp-row cr-cmp-headrow">
          <span />
          {panel("inside", "Inside the changed files", insideN)}
          {panel("outside", "In other files", outsideN)}
        </div>
        <div className="cr-cmp-row cr-cmp-axisrow" aria-hidden="true">
          <span />
          <span className="cr-cmp-axis">
            <Axis100 />
          </span>
          <span className="cr-cmp-axis">
            <Axis100 />
          </span>
        </div>
        {rows.map((r) => (
          <div key={r.s} className={"cr-cmp-row" + (CONTENDERS.includes(r.s) ? " cr-em" : "")}>
            <span className="cr-lb-name">
              <StrategyName report={report} s={r.s} short={shortLabel} />
            </span>
            {bar(r, "inside")}
            {bar(r, "outside")}
          </div>
        ))}
      </div>
    </Panel>
  );
}

/* ============================================================================================
   Budget curves
   ========================================================================================= */

function BudgetCurves({ report, cohort }) {
  const c = report.cohorts[cohort];
  const [ref, width] = useWidth(720);
  const [hover, setHover] = useState(null);
  const tip = useTipProps();
  const budgets = report.budgets.map(String);
  const strategies = c.strategies;
  const val = (s, b) => c.leaderboard[s].budgets[b].recall.mean;
  const H = 300,
    m = { l: 44, r: 150, t: 16, b: 40 };
  const x = (i) => m.l + 24 + (i / (budgets.length - 1)) * (width - m.l - m.r - 48);
  const y = linear(0, 1, H - m.b, m.t);
  const others = strategies.filter((s) => !CONTENDERS.includes(s));
  const main = CONTENDERS.filter((s) => strategies.includes(s));
  const path = (vals) => vals.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  const last = budgets.length - 1;
  /* End labels for the coloured lines, only where they sit well apart; the legend always names them. */
  const labels = [];
  for (const s of [...main].sort((a, b) => val(b, budgets[last]) - val(a, budgets[last]))) {
    const yy = y(val(s, budgets[last]));
    if (labels.every((l) => Math.abs(l.y - yy) >= 14)) labels.push({ s, y: yy });
  }
  const oracle = budgets.map((b) => c.oracle[b]);
  const colTip = (i) => {
    const b = budgets[i];
    const list = [...strategies].sort((a, z) => val(z, b) - val(a, b));
    return {
      title: `${kTokens(b)} tokens${b === c.budget ? " (headline)" : ""}`,
      rows: [
        { value: pct(c.oracle[b]), label: "Best possible", tone: "ref" },
        ...list.map((s) => ({ value: pct(val(s, b)), label: report.labels[s], tone: tone(s) })),
      ],
    };
  };
  const gain = (s) => val(s, budgets[last]) - val(s, c.budget);
  const lead = main[0] || strategies[0];
  const table = (
    <SortTable
      caption="Recall by budget"
      rowKey={(r) => r.s}
      columns={[
        { key: "name", label: "Strategy", left: true, render: (r) => r.label },
        ...budgets.map((b) => ({ key: b, label: kTokens(b) + (b === c.budget ? " (headline)" : ""), value: (r) => r.v[b], render: (r) => pct(r.v[b]) })),
      ]}
      rows={[
        ...strategies.map((s) => ({ s, label: report.labels[s], v: Object.fromEntries(budgets.map((b) => [b, val(s, b)])) })),
        { s: "oracle", label: "Best possible (oracle)", v: Object.fromEntries(budgets.map((b) => [b, c.oracle[b]])) },
      ]}
      initial={{ key: c.budget, desc: true }}
    />
  );
  return (
    <Panel
      id="budget"
      question="Does showing more code help?"
      title="Needed code found at 4K, 8K and 16K tokens"
      lede={
        <>
          Every strategy improves with a bigger <Term k="budget">budget</Term>, but none closes the gap to the <Term k="oracle">best possible</Term>.
          Doubling from {kTokens(c.budget)} to {kTokens(budgets[last])} adds {pts(gain(lead))} for {report.labels[lead]}, while the best possible
          moves only {pts(c.oracle[budgets[last]] - c.oracle[c.budget])}.
        </>
      }
      table={table}
      controls={
        <div className="cr-legend">
          {main.map((s) => (
            <Key key={s} tone={tone(s)} shape="line">
              {report.labels[s]}
            </Key>
          ))}
          <Key tone="other" shape="line">
            Other strategies
          </Key>
          <Key tone="ref" shape="dash">
            Best possible
          </Key>
        </div>
      }
      foot={`The same rankings, packed into each budget; a bigger budget costs no extra API calls. Hover or focus a budget to list every strategy. Headline budget for this cohort: ${kTokens(c.budget)}.`}
    >
      <div ref={ref} className="cr-svgwrap">
        <svg width={width} height={H} role="img" aria-label="Line chart of recall against budget for every strategy">
          {TICKS.map((t) => (
            <g key={t}>
              <line className="cr-gridline" x1={m.l} x2={width - m.r + 20} y1={y(t)} y2={y(t)} />
              <text className="cr-tick" x={m.l - 8} y={y(t) + 4} textAnchor="end">
                {t * 100}%
              </text>
            </g>
          ))}
          {budgets.map((b, i) => (
            <text key={b} className={"cr-tick" + (b === c.budget ? " cr-tick-strong" : "")} x={x(i)} y={H - m.b + 20} textAnchor="middle">
              {kTokens(b)} tokens{b === c.budget ? " ★" : ""}
            </text>
          ))}
          {hover != null && <line className="cr-crosshair" x1={x(hover)} x2={x(hover)} y1={m.t} y2={H - m.b} />}
          <path className="cr-refline" d={path(oracle)} />
          <text className="cr-reflabel" x={x(last) + 10} y={y(oracle[last]) + 4}>
            Best possible {pct(oracle[last], 0)}
          </text>
          {others.map((s) => (
            <path key={s} className="cr-line cr-line-other" d={path(budgets.map((b) => val(s, b)))} />
          ))}
          {main.map((s) => (
            <g key={s}>
              <path className={`cr-line cr-stroke-${tone(s)}`} d={path(budgets.map((b) => val(s, b)))} />
              {budgets.map((b, i) => (
                <circle key={b} className={`cr-pt cr-fill-${tone(s)}`} cx={x(i)} cy={y(val(s, b))} r={4} />
              ))}
            </g>
          ))}
          {labels.map((l) => (
            <text key={l.s} className="cr-endlabel" x={x(last) + 10} y={l.y + 4}>
              {shortLabel(report.labels[l.s])} {pct(val(l.s, budgets[last]), 0)}
            </text>
          ))}
          {budgets.map((b, i) => {
            const w = (width - m.l - m.r) / budgets.length;
            return (
              <rect
                key={b}
                className="cr-hit"
                x={x(i) - w / 2}
                y={m.t}
                width={w}
                height={H - m.t - m.b}
                onPointerEnter={() => setHover(i)}
                onPointerLeave={() => setHover(null)}
                onFocus={() => setHover(i)}
                onBlur={() => setHover(null)}
                {...tip(colTip(i), `${kTokens(b)} tokens: ${main.map((s) => `${report.labels[s]} ${pct(val(s, b))}`).join(", ")}`)}
              />
            );
          })}
        </svg>
      </div>
    </Panel>
  );
}

/* ============================================================================================
   Quality vs cost and speed
   ========================================================================================= */

function placeLabels(points, width, height) {
  /* Greedy placement: right, left, above, below; a label that fits nowhere is left to the
     tooltip and the table. */
  const boxes = points.map((p) => ({ x0: p.x - 6, x1: p.x + 6, y0: p.y - 6, y1: p.y + 6 }));
  const out = [];
  const overlaps = (b) => boxes.some((o) => b.x0 < o.x1 && b.x1 > o.x0 && b.y0 < o.y1 && b.y1 > o.y0);
  for (const p of points) {
    const w = p.text.length * 6.4 + 4,
      h = 14;
    const tries = [
      [p.x + 9, p.y - h / 2, "start"],
      [p.x - 9 - w, p.y - h / 2, "end"],
      [p.x - w / 2, p.y - 10 - h, "middle"],
      [p.x - w / 2, p.y + 10, "middle"],
    ];
    for (const [x0, y0, anchor] of tries) {
      const b = { x0, x1: x0 + w, y0, y1: y0 + h };
      if (b.x0 < 0 || b.x1 > width || b.y0 < 0 || b.y1 > height || overlaps(b)) continue;
      boxes.push(b);
      out.push({ s: p.s, text: p.text, x: anchor === "start" ? x0 : anchor === "end" ? x0 + w : x0 + w / 2, y: y0 + 11, anchor });
      break;
    }
  }
  return out;
}

function CostSpeed({ report, cohort, f }) {
  const { rows, cohort: c } = useMemo(() => leaderboard(report, cohort), [report, cohort]);
  const front = useMemo(() => frontier(rows), [rows]);
  const tip = useTipProps();
  const [ref, width] = useWidth(640);
  const H = 340,
    m = { l: 48, r: 16, t: 14, b: 44 };
  const lo = Math.min(...rows.map((r) => r.p50)),
    hi = Math.max(...rows.map((r) => r.p50));
  const d0 = lo / 1.5,
    d1 = hi * 1.5;
  const x = logScale(d0, d1, m.l, width - m.r);
  const top = Math.min(1, Math.ceil((Math.max(...rows.map((r) => r.ci[1])) + 0.05) * 10) / 10);
  const y = linear(0, top, H - m.b, m.t);
  const xticks = [10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000, 300000].filter((v) => v >= d0 && v <= d1);
  const tickMs = (v) => (v >= 1000 ? v / 1000 + " s" : v + " ms");
  const yticks = [];
  for (let v = 0; v <= top + 1e-9; v += 0.1) yticks.push(+v.toFixed(1));
  const pts_ = [...rows].sort((a, b) => CONTENDERS.indexOf(b.s) - CONTENDERS.indexOf(a.s));
  const frontRows = front.map((s) => rows.find((r) => r.s === s));
  const labels = placeLabels(
    [...rows]
      .sort((a, b) => (CONTENDERS.includes(b.s) ? 1 : 0) - (CONTENDERS.includes(a.s) ? 1 : 0) || (front.includes(b.s) ? 1 : 0) - (front.includes(a.s) ? 1 : 0))
      .map((r) => ({ s: r.s, x: x(r.p50), y: y(r.recall), text: shortLabel(r.label) })),
    width,
    H - m.b,
  );
  const paidRows = rows.filter((r) => r.cost > 0);
  const offline = rows.filter((r) => r.offline);
  const graph = rows.find((r) => r.s === "ppr");
  const table = (
    <SortTable
      caption="Recall, cost and time per change"
      rowKey={(r) => r.s}
      columns={[
        { key: "name", label: "Strategy", left: true, render: (r) => r.label },
        { key: "recall", label: "Recall", value: (r) => r.recall, render: (r) => `${pct(r.recall)} (${ciPct(r.ci)})` },
        { key: "cost", label: "Cost / change", value: (r) => r.cost, ascending: true, render: (r) => usd(r.cost) },
        { key: "p50", label: "Median time", value: (r) => r.p50, ascending: true, render: (r) => ms(r.p50) },
        { key: "p95", label: "p95 time", value: (r) => r.p95, ascending: true, render: (r) => ms(r.p95) },
        { key: "e2e", label: "Median incl. discovery", value: (r) => r.e2e50, ascending: true, render: (r) => ms(r.e2e50) },
        { key: "off", label: "Offline indexing", value: (r) => r.offline, ascending: true, render: (r) => ms(r.offline) },
        { key: "front", label: "On frontier", render: (r) => (front.includes(r.s) ? "Yes" : "") },
      ]}
      rows={rows}
      initial={{ key: "recall", desc: true }}
    />
  );
  const q6 = cohort === "combined" ? f.q6 : null;
  return (
    <Panel
      id="cost"
      question="What does the quality cost?"
      title="Needed code found against time per change"
      lede={
        <>
          Up and to the left is better. The line joins the <Term k="frontier">efficient frontier</Term>:{" "}
          {front.map((s) => report.labels[s]).join(", ")}. A frontier point can still be tied with its neighbours; check the leaderboard before
          reading a small step as a win.
          {q6 && ` Pre-registered question 6 picks ${report.labels[q6.choice]}: the cheapest and fastest strategy not credibly below the best.`}
        </>
      }
      table={table}
      controls={
        <div className="cr-legend">
          {CONTENDERS.filter((s) => c.strategies.includes(s)).map((s) => (
            <Key key={s} tone={tone(s)} shape={paid(s) ? "diamond" : "dot"}>
              {report.labels[s]}
            </Key>
          ))}
          <Key tone="other" shape="dot">
            Other strategies
          </Key>
          {paidRows.length > 0 && (
            <Key tone="other" shape="diamond">
              Paid (Jev API)
            </Key>
          )}
          <Key tone="ref" shape="dash">
            Efficient frontier
          </Key>
        </div>
      }
      foot={
        <>
          Time is the median to rank and pack one change, on a log scale; it excludes the shared <Term k="discovery">discovery</Term> step (
          {ms(c.discovery_ms)} on average, the same for every strategy). Whiskers are 95% clustered intervals of recall.
        </>
      }
    >
      <div className="cr-cost">
        <div ref={ref} className="cr-svgwrap">
          <svg width={width} height={H} role="img" aria-label="Scatter of recall against median time per change">
            {yticks.map((t) => (
              <g key={t}>
                <line className="cr-gridline" x1={m.l} x2={width - m.r} y1={y(t)} y2={y(t)} />
                <text className="cr-tick" x={m.l - 8} y={y(t) + 4} textAnchor="end">
                  {Math.round(t * 100)}%
                </text>
              </g>
            ))}
            {xticks.map((t) => (
              <g key={t}>
                <line className="cr-gridline" x1={x(t)} x2={x(t)} y1={m.t} y2={H - m.b} />
                <text className="cr-tick" x={x(t)} y={H - m.b + 18} textAnchor="middle">
                  {tickMs(t)}
                </text>
              </g>
            ))}
            <text className="cr-axistitle" x={(m.l + width - m.r) / 2} y={H - 6} textAnchor="middle">
              Median time per change (log scale) →
            </text>
            <text className="cr-axistitle" x={12} y={m.t + 4} transform={`rotate(-90 12 ${m.t + 4})`} textAnchor="end">
              Needed code found →
            </text>
            <polyline className="cr-refline" points={frontRows.map((r) => `${x(r.p50)},${y(r.recall)}`).join(" ")} />
            {pts_.map((r) => (
              <line key={r.s + "ci"} className={`cr-ci cr-stroke-${tone(r.s)}`} x1={x(r.p50)} x2={x(r.p50)} y1={y(r.ci[0])} y2={y(r.ci[1])} />
            ))}
            {pts_.map((r) => {
              const cx = x(r.p50),
                cy = y(r.recall);
              const content = {
                title: r.label,
                rows: [
                  { value: pct(r.recall), label: `recall, 95% CI ${ciPct(r.ci)}`, tone: tone(r.s), shape: r.cost > 0 ? "diamond" : "dot" },
                  { value: ms(r.p50), label: `median time · p95 ${ms(r.p95)}` },
                  { value: usd(r.cost), label: "per change" },
                  r.offline && { value: ms(r.offline), label: "offline indexing (not in time)" },
                ].filter(Boolean),
                note: front.includes(r.s) ? "On the efficient frontier." : undefined,
              };
              return (
                <g key={r.s} className="cr-mark" {...tip(content, `${r.label}: ${pct(r.recall)}, ${ms(r.p50)}, ${usd(r.cost)}`)}>
                  <circle className="cr-hit" cx={cx} cy={cy} r={13} />
                  {r.cost > 0 ? (
                    <rect className={`cr-pt cr-fill-${tone(r.s)}`} x={cx - 5} y={cy - 5} width={10} height={10} transform={`rotate(45 ${cx} ${cy})`} />
                  ) : (
                    <circle className={`cr-pt cr-fill-${tone(r.s)}`} cx={cx} cy={cy} r={5} />
                  )}
                </g>
              );
            })}
            {labels.map((l) => (
              <text key={l.s} className="cr-ptlabel" x={l.x} y={l.y} textAnchor={l.anchor}>
                {l.text}
              </text>
            ))}
          </svg>
        </div>
        <aside className="cr-cost-side">
          <div className="cr-stat">
            <span className="cr-stat-label">Cost per change</span>
            {paidRows.length ? (
              <ul>
                {paidRows.map((r) => (
                  <li key={r.s}>
                    <b>{usd(r.cost)}</b> {shortLabel(r.label)}
                    <small>${(r.cost * 1000).toFixed(2)} per 1,000 changes</small>
                  </li>
                ))}
                <li>
                  <b>Free</b> every other strategy
                </li>
              </ul>
            ) : (
              <p>
                <b>Free.</b> Every strategy in this cohort runs locally.
              </p>
            )}
          </div>
          {offline.length > 0 && (
            <div className="cr-stat">
              <span className="cr-stat-label">
                <Term k="offline">Offline indexing</Term>, not in the chart
              </span>
              <p>
                {offline.map((r) => shortLabel(r.label)).join(" and ")} first embed the code: <b>{ms(offline[0].offline)}</b> per change on
                average. A deployed system does this before review starts.
              </p>
            </div>
          )}
          {graph && (
            <div className="cr-stat">
              <span className="cr-stat-label">The slow tail</span>
              <p>
                Graph-based strategies ({rows.filter((r) => ["ppr", "rrf", "diffctx", "hybrid@100", "hybrid@200", "ppr_jev"].includes(r.s)).map((r) => shortLabel(r.label)).join(", ")}) take{" "}
                <b>{ms(graph.p95)}</b> at the 95th percentile, mostly building the code graph for large repositories. Keyword and embedding search stay under {ms(Math.max(...rows.filter((r) => ["bm25", "semantic", "bm25_semantic"].includes(r.s)).map((r) => r.p95)))}.
              </p>
            </div>
          )}
        </aside>
      </div>
    </Panel>
  );
}

/* ============================================================================================
   Where code is lost
   ========================================================================================= */

function Losses({ report, cohort }) {
  const c = report.cohorts[cohort];
  const [scope, setScope] = useState("all");
  const [ref, width] = useWidth(700);
  const tip = useTipProps();
  const order = [...c.strategies].sort((a, b) => (c.losses[b][scope]?.found ?? 0) - (c.losses[a][scope]?.found ?? 0));
  const focus = c.strategies.includes("ppr_jev") ? "ppr_jev" : c.strategies.includes("ppr") ? "ppr" : order[0];
  const fl = c.losses[focus][scope];
  const n = fl?.instances;
  const trackW = Math.max(120, width - 220 - 70);
  const where = { all: "", inside: " inside the changed files", outside: " in other files" }[scope];
  const sl = Object.entries(c.shortlist || {});
  const table = (
    <SortTable
      caption="Where needed code is lost"
      rowKey={(r) => r}
      columns={[
        { key: "name", label: "Strategy", left: true, render: (s) => report.labels[s] },
        ...LOSS.map(([k, name]) => ({ key: k, label: name, value: (s) => c.losses[s][scope]?.[k], render: (s) => share(c.losses[s][scope]?.[k]) })),
        { key: "n", label: "n", render: (s) => c.losses[s][scope]?.instances },
      ]}
      rows={order}
      initial={{ key: "found", desc: true }}
    />
  );
  return (
    <Panel
      id="losses"
      question="Where does needed code get lost?"
      title="What happened to the needed code"
      lede={
        <>
          <b>
            For {report.labels[focus]}{where}: {share(fl.found)} found, {share(fl.missed_ranking)} ranked too low, {share(fl.missed_budget)}{" "}
            didn't fit and {share(fl.missed_discovery)} never discovered.
          </b>{" "}
          Ranking, not the budget, is where most code is lost. {int(n)} changes have needed code{where}.
        </>
      }
      table={table}
      controls={
        <>
          <Seg
            label="Where the needed code is"
            value={scope}
            onChange={setScope}
            options={[
              ["all", "Everywhere"],
              ["inside", "Inside changed files"],
              ["outside", "In other files"],
            ]}
          />
          <div className="cr-legend">
            {LOSS.map(([k, name, t, term]) => (
              <Key key={k} tone={t}>
                {term ? <Term k={term}>{name}</Term> : name}
              </Key>
            ))}
          </div>
        </>
      }
      foot={
        <>
          Shares of the annotated needed code at {kTokens(c.budget)} tokens. <Term k="discovery">Never discovered</Term> is the same for every
          strategy because they share one candidate pool.
          {sl.length > 0 &&
            ` Jev only reorders RRF's top 100 or 200 candidates; before any budget those hold ${share(c.shortlist["100"]?.recall)} and ${share(c.shortlist["200"]?.recall)} of the needed code.`}
        </>
      }
    >
      <div ref={ref} className="cr-loss">
        {order.map((s) => {
          const v = c.losses[s][scope];
          return (
            <div key={s} className={"cr-loss-row" + (CONTENDERS.includes(s) ? " cr-em" : "")}>
              <span className="cr-lb-name">
                <StrategyName report={report} s={s} short={shortLabel} />
              </span>
              <span className="cr-stack" role="img" aria-label={`${report.labels[s]}: ` + LOSS.map(([k, name]) => `${name} ${share(v?.[k])}`).join(", ")}>
                {LOSS.map(([k, name, t]) => {
                  const w = v?.[k] || 0;
                  if (w <= 0) return null;
                  const fits = w * trackW >= 38;
                  return (
                    <i
                      key={k}
                      className={`cr-seg-${t}`}
                      style={{ flexGrow: w }}
                      {...tip({ title: report.labels[s], rows: [{ value: share(w), label: name.toLowerCase() + where, tone: t, shape: "rect" }] }, `${name} ${share(w)}`)}
                      tabIndex={-1}
                    >
                      {fits && share(w)}
                    </i>
                  );
                })}
              </span>
              <b className="cr-loss-val">{share(v?.found)}</b>
            </div>
          );
        })}
      </div>
    </Panel>
  );
}

/* ============================================================================================
   Head-to-head
   ========================================================================================= */

function DiffBar({ p, aName, bName }) {
  const [ref, width] = useWidth(520);
  const H = 76,
    m = { l: 12, r: 12 };
  const reach = Math.max(0.05, ...[...p.cluster_ci, ...p.ci].map(Math.abs)) * 1.15;
  const x = linear(-reach, reach, m.l, width - m.r);
  const step = reach > 0.3 ? 0.1 : reach > 0.12 ? 0.05 : 0.02;
  const ticks = [];
  for (let v = -Math.floor(reach / step) * step; v <= reach + 1e-9; v += step) ticks.push(+v.toFixed(3));
  return (
    <div ref={ref} className="cr-svgwrap">
      <svg width={width} height={H} role="img" aria-label={`Difference ${pts(p.delta)}, clustered interval ${ciPts(p.cluster_ci)}`}>
        {ticks.map((t) => (
          <g key={t}>
            <line className={t === 0 ? "cr-zeroline" : "cr-gridline"} x1={x(t)} x2={x(t)} y1={14} y2={50} />
            <text className="cr-tick" x={x(t)} y={64} textAnchor="middle">
              {t === 0 ? "0 pts" : (t > 0 ? "+" : "−") + Math.abs(Math.round(t * 100))}
            </text>
          </g>
        ))}
        <text className="cr-axistitle" x={m.l} y={10}>
          ← {bName} better
        </text>
        <text className="cr-axistitle" x={width - m.r} y={10} textAnchor="end">
          {aName} better →
        </text>
        <line className="cr-ci-thin" x1={x(p.ci[0])} x2={x(p.ci[1])} y1={40} y2={40} />
        <rect className="cr-ci-band" x={x(p.cluster_ci[0])} y={26} width={Math.max(2, x(p.cluster_ci[1]) - x(p.cluster_ci[0]))} height={8} rx={4} />
        <circle className="cr-pt cr-fill-ink" cx={x(p.delta)} cy={30} r={6} />
      </svg>
    </div>
  );
}

function ChangeScatter({ pairs, a, b, report, open }) {
  const [ref, width] = useWidth(340);
  const tip = useTip();
  const S = Math.min(width, 360),
    m = { l: 52, r: 10, t: 10, b: 40 };
  const x = linear(0, 1, m.l, S - m.r),
    y = linear(0, 1, S - m.b, m.t);
  const near = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left,
      py = e.clientY - r.top;
    let best = null,
      bd = 14 * 14;
    for (const p of pairs) {
      const d = (x(p.x) - px) ** 2 + (y(p.y) - py) ** 2;
      if (d < bd) (bd = d), (best = p);
    }
    return best;
  };
  const [hot, setHot] = useState(null);
  const same = hot ? pairs.filter((p) => p.x === hot.x && p.y === hot.y).length : 0;
  return (
    <div ref={ref} className="cr-svgwrap cr-scatterwrap">
      <svg
        width={S}
        height={S}
        role="img"
        aria-label={`Each dot is one change: ${report.labels[a]} recall across, ${report.labels[b]} recall up. Use the table view to open changes with the keyboard.`}
        onPointerMove={(e) => {
          const p = near(e);
          setHot(p);
          if (p)
            tip.at(e.clientX, e.clientY, {
              title: `${p.repo} · ${p.language}`,
              rows: [
                { value: pct(p.x, 0), label: report.labels[a] },
                { value: pct(p.y, 0), label: report.labels[b] },
              ],
              note: (pairs.filter((q) => q.x === p.x && q.y === p.y).length > 1 ? `${pairs.filter((q) => q.x === p.x && q.y === p.y).length} changes share this spot. ` : "") + "Click to open this change.",
            });
          else tip.hide();
        }}
        onPointerLeave={() => {
          setHot(null);
          tip.hide();
        }}
        onClick={(e) => {
          const p = near(e);
          if (p) open(p.id);
        }}
        style={{ cursor: hot ? "pointer" : "default" }}
      >
        {TICKS.map((t) => (
          <g key={t}>
            <line className="cr-gridline" x1={x(t)} x2={x(t)} y1={m.t} y2={S - m.b} />
            <line className="cr-gridline" x1={m.l} x2={S - m.r} y1={y(t)} y2={y(t)} />
            <text className="cr-tick" x={x(t)} y={S - m.b + 16} textAnchor="middle">
              {t * 100}%
            </text>
            <text className="cr-tick" x={m.l - 6} y={y(t) + 4} textAnchor="end">
              {t * 100}%
            </text>
          </g>
        ))}
        <line className="cr-diag" x1={x(0)} y1={y(0)} x2={x(1)} y2={y(1)} />
        <text className="cr-region" x={x(0.04)} y={y(0.92)}>
          {shortLabel(report.labels[b])} found more
        </text>
        <text className="cr-region" x={x(0.96)} y={y(0.06)} textAnchor="end">
          {shortLabel(report.labels[a])} found more
        </text>
        {pairs.map((p) => (
          <circle key={p.id} className="cr-cdot" cx={x(p.x)} cy={y(p.y)} r={4} />
        ))}
        {hot && <circle className="cr-cdot-hot" cx={x(hot.x)} cy={y(hot.y)} r={6} />}
        <text className="cr-axistitle" x={(m.l + S - m.r) / 2} y={S - 6} textAnchor="middle">
          {shortLabel(report.labels[a])} →
        </text>
        <text className="cr-axistitle" x={10} y={(m.t + S - m.b) / 2} transform={`rotate(-90 10 ${(m.t + S - m.b) / 2})`} textAnchor="middle">
          {shortLabel(report.labels[b])} →
        </text>
      </svg>
      <p className="cr-hint">
        Each dot is one change ({pairs.length}). Click a dot to see what each strategy picked.{same > 1 ? ` ${same} changes share the highlighted spot.` : ""}
      </p>
    </div>
  );
}

function HeadToHead({ report, cohort, open, hrefFor }) {
  const c = report.cohorts[cohort];
  const names = c.strategies;
  const pick = (want, fallback) => (names.includes(want) ? want : fallback);
  const [sel, setSel] = useState(names.includes("ppr_jev") ? { a: "ppr_jev", b: "ppr" } : { a: "ppr", b: "hybrid@200" });
  const a = pick(sel.a, names[0]);
  let b = pick(sel.b, names.includes("rrf") ? "rrf" : names[1]);
  if (b === a) b = names.find((s) => s !== a);
  const p = c.pairwise[`${a}|${b}`];
  const pre = preregistered(report, a, b, cohort);
  const pairs = useMemo(() => changePairs(report, cohort, a, b, c.budget), [report, cohort, a, b, c.budget]);
  const L = report.labels;
  const lbA = c.leaderboard[a].budgets[c.budget].recall,
    lbB = c.leaderboard[b].budgets[c.budget].recall;
  const tie = includesZero(p.cluster_ci);
  const verdict = tie ? "No credible difference" : p.delta > 0 ? `${L[a]} is credibly better` : `${L[b]} is credibly better`;
  const total = p.wins + p.losses + p.ties;
  const tip = useTipProps();
  const [page, setPage] = useState(0);
  const sorted = useMemo(() => [...pairs].sort((x, z) => Math.abs(z.d) - Math.abs(x.d)), [pairs]);
  const select = (key, value) => (
    <label className="cr-select">
      <span>{key === "a" ? "Strategy A" : "Strategy B"}</span>
      <select value={value} onChange={(e) => setSel({ ...sel, a, b, [key]: e.target.value })}>
        {names.map((s) => (
          <option key={s} value={s} disabled={s === (key === "a" ? b : a)}>
            {L[s]}
          </option>
        ))}
      </select>
    </label>
  );
  const table = (
    <SortTable
      caption={`Per-change recall, ${L[a]} against ${L[b]}`}
      rowKey={(r) => r.id}
      columns={[
        {
          key: "change",
          label: "Change",
          left: true,
          value: (r) => r.repo + r.id,
          ascending: true,
          render: (r) => (
            <a
              href={hrefFor(r.id)}
              onClick={(e) => {
                e.preventDefault();
                open(r.id);
              }}
            >
              {r.repo} <small className="cr-muted">{r.language} · {r.id.slice(-8)}</small>
            </a>
          ),
        },
        { key: "x", label: shortLabel(L[a]), value: (r) => r.x, render: (r) => pct(r.x, 0) },
        { key: "y", label: shortLabel(L[b]), value: (r) => r.y, render: (r) => pct(r.y, 0) },
        { key: "d", label: "A − B", value: (r) => r.d, render: (r) => pts(r.d, 0) },
        { key: "changed", label: "Changed tokens", value: (r) => r.changed, render: (r) => int(r.changed) },
      ]}
      rows={sorted}
      initial={{ key: "d", desc: true }}
    />
  );
  return (
    <Panel
      id="h2h"
      question="How do two strategies compare, change by change?"
      title="Head-to-head"
      lede={
        <>
          Pick any two strategies. The difference is measured on the {p.n} changes both completed with needed code, from {p.repositories} repositories,
          at {kTokens(c.budget)} tokens. These are the report's own pairwise numbers; nothing new is tested here.
        </>
      }
      badge={pre ? <Evidence kind={tie ? "tie" : "confirmed"} n={p.n} /> : <Evidence kind={tie ? "tie" : "exploratory"} n={p.n} />}
      table={table}
      controls={
        <div className="cr-h2h-controls">
          {select("a", a)}
          <button type="button" className="cr-btn" onClick={() => setSel({ a: b, b: a })} aria-label="Swap A and B">
            <ArrowLeftRight aria-hidden="true" /> Swap
          </button>
          {select("b", b)}
        </div>
      }
      foot={
        <>
          The thick band is the repository-<Term k="clustered">clustered</Term> 95% interval, which every claim uses; the thin line is the narrower
          interval that resamples single changes.{" "}
          {pre?.confirmation
            ? "This is one of the two comparisons pre-registered for the confirmation run; both pass after Holm correction for two tests."
            : pre
              ? "This is one of the 13 pre-registered comparisons, so the p-value is Holm-corrected."
              : "This pair was not pre-registered, so the p-value is unadjusted: with many possible pairs, some will look significant by chance."}{" "}
          The table view lists every change, with the biggest differences first.
        </>
      }
    >
      <div className="cr-h2h">
        <div className="cr-h2h-main">
          <p className="cr-h2h-verdict">
            <b className={tie ? "cr-tone-tie" : ""}>{verdict}.</b> On these changes {L[a]} found {pct(p.a)} and {L[b]} found {pct(p.b)}: a
            difference of <b>{pts(p.delta)}</b>, 95% interval {ciPts(p.cluster_ci)} points.
          </p>
          <DiffBar p={p} aName={shortLabel(L[a])} bName={shortLabel(L[b])} />
          <dl className="cr-h2h-stats">
            <div>
              <dt>Each on its own (leaderboard)</dt>
              <dd>
                <MiniBars
                  label="Each strategy's own recall and interval"
                  rows={[
                    { key: "a", name: "A · " + shortLabel(L[a]), v: lbA.mean, ci: lbA.cluster_ci, tone: tone(a) },
                    { key: "b", name: "B · " + shortLabel(L[b]), v: lbB.mean, ci: lbB.cluster_ci, tone: tone(b) },
                  ]}
                />
                <small className="cr-muted">
                  On the {lbA.n} changes every strategy completed, so slightly different from the pair's own figures above.
                </small>
              </dd>
            </div>
            <div>
              <dt>
                <Term k="wlt">Wins, ties, losses</Term> for A
              </dt>
              <dd>
                <div className="cr-wlt" role="img" aria-label={`${L[a]} found more on ${p.wins}, tied ${p.ties}, ${L[b]} found more on ${p.losses}`}>
                  {[
                    ["win", p.wins, `${shortLabel(L[a])} found more`],
                    ["tie", p.ties, "Same"],
                    ["loss", p.losses, `${shortLabel(L[b])} found more`],
                  ].map(([k, v, name]) =>
                    v > 0 ? (
                      <i key={k} className={`cr-wlt-${k}`} style={{ flexGrow: v }} {...tip({ rows: [{ value: `${v} changes`, label: name, tone: k, shape: "rect" }] }, `${name}: ${v}`)} tabIndex={-1}>
                        {v / total > 0.08 ? v : ""}
                      </i>
                    ) : null,
                  )}
                </div>
                <div className="cr-legend cr-legend-small">
                  <Key tone="win">{shortLabel(L[a])} more ({p.wins})</Key>
                  <Key tone="tie">Same ({p.ties})</Key>
                  <Key tone="loss">{shortLabel(L[b])} more ({p.losses})</Key>
                </div>
              </dd>
            </div>
            <div className="cr-h2h-p">
              <dt>
                <Term k="p">p-value</Term>
              </dt>
              <dd>
                {pre?.confirmation ? (
                  <>
                    <b>{pval(p.p)}</b> pre-registered for the confirmation, one of two tests
                  </>
                ) : pre ? (
                  <>
                    <b>{pval(pre.p_holm)}</b> Holm-corrected, pre-registered
                  </>
                ) : (
                  <>
                    <b>{pval(p.p)}</b> unadjusted, not pre-registered
                  </>
                )}
              </dd>
            </div>
          </dl>
        </div>
        <ChangeScatter pairs={pairs} a={a} b={b} report={report} open={open} />
      </div>
    </Panel>
  );
}

/* ============================================================================================
   Breakdowns
   ========================================================================================= */

const SMALL = 10;

function Breakdowns({ report, cohort }) {
  const c = report.cohorts[cohort];
  const [by, setBy] = useState("by_language");
  const [all, setAll] = useState(false);
  const [more, setMore] = useState(false);
  const key = ["ppr_jev", "ppr", "hybrid@100", "hybrid@200", "rrf", "semantic", "diffctx"].filter((s) => c.strategies.includes(s));
  const cols = all ? leaderboard(report, cohort).rows.map((r) => r.s) : key;
  const groups = useMemo(() => (by === "repo" ? byRepository(report, cohort, c.budget) : c[by]), [by, report, cohort, c]);
  const shown = by === "repo" && !more ? groups.slice(0, 15) : groups;
  const tip = useTipProps();
  const small = groups.filter((g) => g.with_context < SMALL).length;
  return (
    <Panel
      id="breakdowns"
      question="Does it hold across languages, repositories and change sizes?"
      title="Breakdowns"
      badge={<Evidence kind="exploratory" />}
      lede={
        <>
          Recall at {kTokens(c.budget)} tokens for each group. Groups are small, so read these as leads, not results: <b>n</b> is the number of
          changes with needed code, and groups with fewer than {SMALL} ({small} here) are faded and marked. No intervals are available per group.
        </>
      }
      controls={
        <>
          <Seg
            label="Group by"
            value={by}
            onChange={(v) => {
              setBy(v);
              setMore(false);
            }}
            options={[
              ["by_language", "Language"],
              ["by_size", "Change size"],
              ["repo", "Repository"],
            ]}
          />
          <Seg
            label="Strategies"
            value={all ? "all" : "key"}
            onChange={(v) => setAll(v === "all")}
            options={[
              ["key", "Main ones"],
              ["all", "All"],
            ]}
          />
        </>
      }
      foot={
        <>
          Darker cells mean more needed code found. Change size is the number of changed-code tokens.{" "}
          {by === "repo" && "Repository figures are simple means of the per-change recall in this report; changes without needed code are left out."}
        </>
      }
    >
      <div className="cr-tablewrap">
        <table className="cr-table cr-heat">
          <caption className="cr-sr">Recall by group, exploratory</caption>
          <thead>
            <tr>
              <th scope="col" className="cr-left">
                {by === "by_language" ? "Language" : by === "by_size" ? "Changed tokens" : "Repository"}
              </th>
              <th scope="col">n</th>
              <th scope="col">{by === "repo" ? "Language" : "Repos"}</th>
              {cols.map((s) => (
                <th key={s} scope="col">
                  <span className="cr-th-strategy">
                    <i className={`cr-key cr-key-dot cr-fill-${tone(s)}`} aria-hidden="true" />
                    {shortLabel(report.labels[s])}
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((g) => {
              const isSmall = g.with_context < SMALL;
              return (
                <tr key={g.label} className={isSmall ? "cr-small" : undefined}>
                  <th scope="row" className="cr-left">
                    {g.label}
                    {isSmall && <span className="cr-tag cr-tag-quiet">small</span>}
                  </th>
                  <td>
                    {g.with_context}
                    <small className="cr-muted"> of {g.instances}</small>
                  </td>
                  <td>{by === "repo" ? g.language : g.repositories}</td>
                  {cols.map((s) => {
                    const v = g.recall[s];
                    return (
                      <td
                        key={s}
                        className="cr-heatcell"
                        style={v == null ? undefined : { "--v": v.toFixed(3) }}
                        {...tip({ title: `${g.label} · ${report.labels[s]}`, rows: [{ value: pct(v), label: `recall, ${g.with_context} changes` }] }, `${report.labels[s]} ${pct(v)}`)}
                        tabIndex={-1}
                      >
                        {pct(v, 0)}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {by === "repo" && groups.length > 15 && (
        <button type="button" className="cr-btn cr-btn-quiet" onClick={() => setMore(!more)}>
          {more ? "Show the 15 largest" : `Show all ${groups.length} repositories`}
        </button>
      )}
    </Panel>
  );
}

/* ============================================================================================
   Method and limitations
   ========================================================================================= */

function Forest({ report }) {
  const fam = family(report);
  const tip = useTipProps();
  const L = report.labels;
  const reach = Math.max(...fam.flatMap((x) => x.cluster_ci.map(Math.abs))) * 1.08;
  const at = (v) => 50 + (v / reach) * 50;
  const METRIC = { recall: "needed code", outside_recall: "needed code in other files", file_recall: "files named" };
  const table = (
    <SortTable
      caption="The 13 pre-registered comparisons"
      columns={[
        { key: "cmp", label: "Comparison", left: true, render: (x) => `${L[x.a_name]} vs ${L[x.b_name]}` },
        { key: "metric", label: "Measure", render: (x) => METRIC[x.metric] || x.metric },
        { key: "cohort", label: "Cohort", render: (x) => x.cohort },
        { key: "n", label: "n", value: (x) => x.n },
        { key: "d", label: "Difference", value: (x) => x.delta, render: (x) => pts(x.delta) },
        { key: "ci", label: "Clustered 95% CI", render: (x) => ciPts(x.cluster_ci) },
        { key: "pci", label: "Paired 95% CI", render: (x) => ciPts(x.ci) },
        { key: "p", label: "Holm p", value: (x) => x.p_holm, render: (x) => pval(x.p_holm) },
        { key: "wlt", label: "W–L–T", render: (x) => `${x.wins}–${x.losses}–${x.ties}` },
      ]}
      rows={fam}
      initial={{ key: "cmp" }}
    />
  );
  return (
    <Panel
      id="prereg"
      question="Which comparisons did we commit to in advance?"
      title={`The ${fam.length} pre-registered comparisons`}
      badge={<Evidence kind="confirmed" n={fam.length} />}
      lede={
        <>
          First strategy minus second, with the repository-clustered 95% interval. A filled dot is significant after <Term k="holm">Holm correction</Term>;
          a hollow one is not. Right of zero favours the first-named strategy.
        </>
      }
      table={table}
    >
      <div className="cr-forest">
        <div className="cr-forest-row cr-forest-axisrow" aria-hidden="true">
          <span />
          <span className="cr-forest-track">
            <span className="cr-forest-ax" style={{ left: "0%" }}>
              {pts(-reach, 0)}
            </span>
            <span className="cr-forest-ax" style={{ left: "50%" }}>
              0
            </span>
            <span className="cr-forest-ax" style={{ left: "100%" }}>
              {pts(reach, 0)}
            </span>
          </span>
          <span />
        </div>
        {fam.map((x, i) => {
          const sig = x.p_holm < 0.05;
          const text = `${L[x.a_name]} minus ${L[x.b_name]}, ${METRIC[x.metric]}: ${pts(x.delta)} (${ciPts(x.cluster_ci)}), Holm p ${pval(x.p_holm)}, n = ${x.n}`;
          return (
            <div key={i} className="cr-forest-row">
              <span className="cr-forest-name">
                {L[x.a_name]} <span className="cr-muted">vs</span> {L[x.b_name]}
                <small>
                  {METRIC[x.metric]} · {x.cohort} · n = {x.n}
                </small>
              </span>
              <span
                className="cr-forest-track"
                {...tip({ title: `${L[x.a_name]} vs ${L[x.b_name]}`, rows: [{ value: pts(x.delta), label: `95% CI ${ciPts(x.cluster_ci)}` }, { value: pval(x.p_holm), label: "Holm p" }, { value: `${x.wins}–${x.losses}–${x.ties}`, label: "wins–losses–ties" }] }, text)}
              >
                <s className="cr-zero" style={{ left: "50%" }} />
                <u className="cr-whisker cr-whisker-strong" style={{ left: at(x.cluster_ci[0]) + "%", width: at(x.cluster_ci[1]) - at(x.cluster_ci[0]) + "%" }} />
                <i className={"cr-dot " + (sig ? "cr-fill-ink" : "cr-hollow")} style={{ left: at(x.delta) + "%" }} />
              </span>
              <span className="cr-forest-val">
                <b>{pts(x.delta)}</b>
                <small>{sig ? "significant" : "not significant"}</small>
              </span>
            </div>
          );
        })}
      </div>
    </Panel>
  );
}

function Method({ report, f }) {
  const fails = failureGroups(report);
  const cost = report.cost;
  const V = report.cohorts.validation;
  const pv = f.pilot;
  const lim = report.summary.filter((q) => q.limitations).map((q) => [q.id, q.question, q.limitations]);
  const STAGE = {
    prepare: ["Preparation", "preparation", "diffctx could not build the graph and candidates in time, so no strategy could be scored."],
    aider: ["Aider", null, "Aider's repo map crashed (recursion depth) on these changes; every other strategy ran."],
  };
  return (
    <>
      <Forest report={report} />
      <section className="cr-panel" id="method" aria-labelledby="method-h">
        <header className="cr-panel-head">
          <div className="cr-panel-titles">
            <p className="cr-q">Can I trust this?</p>
            <h2 id="method-h">Method, limitations and spend</h2>
          </div>
        </header>
        <div className="cr-method">
          <div className="cr-method-col">
            <h3>How the test was run</h3>
            <ol className="cr-steps">
              <li>
                <b>Pilot.</b> {report.cohorts.pilot.instances} changes, examined while choosing settings (budget {kTokens(report.cohorts.pilot.budget)}).
              </li>
              <li>
                <b>Freeze.</b> Settings and code locked on {fmtDate(report.frozen.frozen_at)} (code <code>{report.frozen.code_sha256.slice(0, 12)}</code>, run{" "}
                <code>{report.frozen.fingerprint}</code>). The runner refuses to continue if either changes.
              </li>
              <li>
                <b>Validation.</b> {V.instances} unseen changes scored with every strategy, including the paid hybrid, at {kTokens(V.budget)}.
              </li>
              <li>
                <b>Everything local.</b> All {int(report.evaluated)} changes scored with the free strategies.
              </li>
              {f.conf && (
                <li>
                  <b>Held-out confirmation.</b> PPR + Jev was designed after looking at validation, so it was tested on the{" "}
                  {f.conf.C.instances} changes where Jev had never run. Its two comparisons and pass rule were written into{" "}
                  <code>configs/confirm249.toml</code>, and the run was frozen on {fmtDate(f.conf.run.frozen.frozen_at)} (run{" "}
                  <code>{f.conf.run.fingerprint}</code>) before any result existed. The local strategies' scores matched the original run exactly.
                </li>
              )}
            </ol>
            <p>
              Every strategy ranks the same <Term k="candidate">candidates</Term> (diffctx's discovery) and is packed into the budget by one rule. The
              answer key is read only after every strategy has ranked.
            </p>

            <h3>Pilot against validation</h3>
            <p>
              On the pilot at {kTokens(report.cohorts.pilot.budget)}, PPR looked ahead of the top-200 hybrid ({pct(pv.lb.rows.find((r) => r.s === "ppr").recall)} vs{" "}
              {pct(pv.lb.rows.find((r) => r.s === "hybrid@200").recall)}), but the interval of the difference was {ciPts(pv.pprVsH200.cluster_ci)} points on only{" "}
              {pv.pprVsH200.n} changes. At 8K on the same pilot the order flips ({pct(pv.at8k["hybrid@200"])} vs {pct(pv.at8k.ppr)} for PPR). The unseen
              validation changes settle it as a tie. Pilot results are exploratory.
            </p>

            {f.conf && (
              <>
                <h3>Offline estimate against the held-out test</h3>
                <p>
                  Before the run, re-scoring the saved validation selections estimated PPR + Jev at +6.2 points over PPR (recorded in the config). On
                  the held-out changes it measured {pts(f.conf.vsPpr.delta)} ({ciPts(f.conf.vsPpr.cluster_ci)}) over PPR and {pts(f.conf.vsH200.delta)} (
                  {ciPts(f.conf.vsH200.cluster_ci)}) over the top-200 hybrid. At 4K it leads {pct(f.conf.at["4000"].ppr_jev)} to{" "}
                  {pct(f.conf.at["4000"].ppr)} for PPR; at 16K, {pct(f.conf.at["16000"].ppr_jev)} to {pct(f.conf.at["16000"].ppr)}.
                </p>
              </>
            )}

            {report.rescore && V.pairwise["ppr_jev|ppr"] && (
              <>
                <h3>PPR + Jev on the first 250 changes</h3>
                <p>
                  After the confirmation, the main run was scored again with PPR + Jev added (run <code>{report.rescore.fingerprint}</code>,{" "}
                  <code>configs/expansion500-pprjev.toml</code>), using only saved Jev answers. Every other strategy's per-change scores matched the
                  original run exactly, and only PPR + Jev's numbers are taken from it. On validation it measured {pts(V.pairwise["ppr_jev|ppr"].delta)} (
                  {ciPts(V.pairwise["ppr_jev|ppr"].cluster_ci)}) over PPR. It is marked exploratory in these cohorts because it was designed on these
                  same validation changes; the held-out cohort is its test.
                </p>
              </>
            )}

            <h3>Why the number of changes differs</h3>
            <ul>
              <li>
                <b>Leaderboard:</b> changes every strategy completed. In validation Aider failed on {V.instances - V.compared}, leaving {V.compared}, of which{" "}
                {V.with_context} need unchanged code.
              </li>
              <li>
                <b>Head-to-head:</b> changes both strategies completed, so usually a few more ({f.pprVsH200.n} for PPR against the hybrid).
              </li>
              <li>
                <b>Inside or other files:</b> only changes with needed code in that place ({f.ppr.inside_n} and {f.ppr.outside_n} in validation).
              </li>
              <li>
                <b>File recall:</b> every change, since every change has files ({int(f.rrfVsDiffctxFile.n)} across all changes).
              </li>
              <li>
                <b>Recall</b> leaves out changes with no needed unchanged code: {int(report.instances.filter((i) => i.gold_spans === 0).length)} of{" "}
                {int(report.instances.length)}.
              </li>
            </ul>
          </div>

          <div className="cr-method-col">
            <h3>Limitations</h3>
            <ul>
              <li>Annotations are not exhaustive, so some code a strategy found may be useful but uncounted.</li>
              <li>Only one small embedding model (47M parameters) was tested, chosen for speed; a larger one may do better.</li>
              <li>
                Validation has {V.instances} changes from {V.repositories} repositories, but only {f.pprVsH200.n} of them, from{" "}
                {f.pprVsH200.repositories} repositories, need unchanged code. Intervals of ±5 to ±7 points cannot rule out modest differences between
                the leaders.
              </li>
              <li>Time excludes the shared discovery step; cost counts the Jev API only.</li>
              <li>diffctx uses its own stopping rule and may leave budget unused.</li>
              {lim
                .filter(([id]) => [2, 7].includes(id))
                .map(([id, , text]) => (
                  <li key={id}>{text}</li>
                ))}
            </ul>

            <h3>Failures and coverage</h3>
            <ul>
              {Object.entries(fails).map(([stage, list]) => {
                const [name, term, why] = STAGE[stage] || [stage, null, ""];
                return (
                  <li key={stage}>
                    <b>
                      {list.length} at {term ? <Term k={term}>{name.toLowerCase()}</Term> : name}.
                    </b>{" "}
                    {why}
                    <details>
                      <summary>Show the {list.length} changes</summary>
                      <ul className="cr-faillist">
                        {list.map((x) => (
                          <li key={x.instance}>
                            <code>{x.instance}</code> <span className="cr-muted">{x.error}</span>
                          </li>
                        ))}
                      </ul>
                    </details>
                  </li>
                );
              })}
              <li>
                Coverage:{" "}
                {report.order
                  .filter((s) => report.coverage[s] < report.evaluated)
                  .map((s) => `${report.labels[s]} ${report.coverage[s]}`)
                  .join(", ")}{" "}
                of {report.evaluated} changes; every other strategy ran on all of them.
              </li>
            </ul>

            <h3>Jev spend</h3>
            <dl className="cr-ledger">
              <div>
                <dt>Spent</dt>
                <dd>${cost.ledger.cost_usd.toFixed(4)}</dd>
              </div>
              <div>
                <dt>Cap</dt>
                <dd>${cost.cap_usd.toFixed(4)}</dd>
              </div>
              <div>
                <dt>Remaining</dt>
                <dd>${cost.remaining_usd.toFixed(4)}</dd>
              </div>
              <div>
                <dt>Requests</dt>
                <dd>
                  {int(cost.ledger.requests)} ({int(cost.ledger.unsuccessful)} failed)
                </dd>
              </div>
              <div>
                <dt>Input tokens</dt>
                <dd>{(cost.ledger.input_tokens / 1e6).toFixed(1)}M</dd>
              </div>
            </dl>
            {f.conf && (
              <>
                <p className="cr-muted">
                  The confirmation run kept its own ledger, so neither cap covered the other.
                </p>
                <dl className="cr-ledger">
                  <div>
                    <dt>Confirmation spent</dt>
                    <dd>${f.conf.run.cost.ledger.cost_usd.toFixed(4)}</dd>
                  </div>
                  <div>
                    <dt>Its cap</dt>
                    <dd>${f.conf.run.cost.cap_usd.toFixed(4)}</dd>
                  </div>
                  <div>
                    <dt>Requests</dt>
                    <dd>
                      {int(f.conf.run.cost.ledger.requests)} ({int(f.conf.run.cost.ledger.unsuccessful)} failed)
                    </dd>
                  </div>
                  <div>
                    <dt>Input tokens</dt>
                    <dd>{(f.conf.run.cost.ledger.input_tokens / 1e6).toFixed(1)}M</dd>
                  </div>
                </dl>
              </>
            )}
            {report.rescore && (
              <p className="cr-muted">
                Re-scoring PPR + Jev on the first 250 changes used a copy of this ledger with a $0 cap, so any answer missing from the cache would have
                been refused, not bought. None was missing ({int(report.rescore.cost.ledger.unsuccessful)} refused): spending stayed at $
                {report.rescore.cost.ledger.cost_usd.toFixed(4)}.
              </p>
            )}

            <h3>Numbers this page cannot show yet</h3>
            <p className="cr-muted">Proposed additions to the report; nothing here was recomputed in the browser.</p>
            <ul>
              <li>Intervals for recall inside the changed files (only the mean is reported).</li>
              <li>Per-change inside and other-file recall, to show which changes PPR + Jev wins and why.</li>
              <li>The best possible recall of the union of PPR's and the hybrid's selections.</li>
              <li>Pairwise differences at 4K and 16K, and for inside and other-file recall.</li>
              <li>Per-change precision and F1 with intervals, so the scoreboard's precision and F1 columns can be tested like recall.</li>
            </ul>
          </div>
        </div>
      </section>
    </>
  );
}

function Glossary({ report }) {
  return (
    <section className="cr-panel" id="glossary" aria-labelledby="glossary-h">
      <header className="cr-panel-head">
        <div className="cr-panel-titles">
          <p className="cr-q">What does that word mean?</p>
          <h2 id="glossary-h">
            <BookOpen aria-hidden="true" /> Glossary
          </h2>
        </div>
      </header>
      <div className="cr-glossary">
        <dl>
          {Object.entries(TERMS).map(([k, t]) => (
            <div key={k}>
              <dt>{t.term}</dt>
              <dd>{t.text}</dd>
            </div>
          ))}
        </dl>
        <div>
          <h3>The strategies</h3>
          <dl>
            {report.order.map((s) => (
              <div key={s}>
                <dt>
                  <span className="cr-name">
                    <i className={`cr-key cr-key-dot cr-fill-${tone(s)}`} aria-hidden="true" />
                    {report.labels[s]}
                  </span>
                </dt>
                <dd>
                  {STRATEGY[s]} <span className="cr-muted">Technical: {report.about[s]}.</span>
                </dd>
              </div>
            ))}
          </dl>
        </div>
      </div>
    </section>
  );
}

/* ============================================================================================
   Page
   ========================================================================================= */

export default function ContextResults({ report, cohort, setCohort, open, hrefFor, theme, setTheme, summary }) {
  const f = useMemo(() => findings(report), [report]);
  return (
    <div className={`cr cr-cohort-${cohort}`}>
      <TipProvider>
        <Header report={report} theme={theme} setTheme={setTheme} summary={summary} />
        <CohortBar report={report} cohort={cohort} setCohort={setCohort} />
        <Scoreboard report={report} cohort={cohort} setCohort={setCohort} />
        <Verdict report={report} f={f} setCohort={setCohort} />
        <div className={`cr-evidence cr-role-${(ROLE[cohort] || ["descriptive"])[0]}`}>
          <Leaderboard report={report} cohort={cohort} />
          <Complement report={report} cohort={cohort} />
          <BudgetCurves report={report} cohort={cohort} />
          <CostSpeed report={report} cohort={cohort} f={f} />
          <Losses report={report} cohort={cohort} />
          <HeadToHead report={report} cohort={cohort} open={open} hrefFor={hrefFor} />
          <Breakdowns report={report} cohort={cohort} />
        </div>
        <Method report={report} f={f} />
        <Glossary report={report} />
        <p className="cr-footnote">
          <FlaskConical aria-hidden="true" /> Source: <code>benchmarks/context-retrieval/work/report.json</code>, run {report.fingerprint}. Every
          figure on this page is read from that file.
        </p>
      </TipProvider>
    </div>
  );
}
