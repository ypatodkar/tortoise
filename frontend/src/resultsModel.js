/* Pure derivations for the context-retrieval results page. Everything here reads report.json
   (schema 4) and never recomputes a statistic: intervals and p-values come from the report.
   Only simple views are derived — sorting, filtering, differences of means and group means. */

/* The three strategies the findings are about keep one color everywhere on the page; every
   other strategy is drawn in the neutral de-emphasis gray. Color follows the strategy. Three is
   the most the palette separates on a scatter, so Jev top 100 is gray. */
export const CONTENDERS = ["ppr", "hybrid@200", "ppr_jev"];
/* Strategies that call the paid Jev API. */
export const paid = (s) => s.startsWith("hybrid@") || s === "ppr_jev" || s === "jev";
export const tone = (s) => {
  const i = CONTENDERS.indexOf(s);
  return i < 0 ? "other" : "s" + (i + 1);
};

export const EVIDENCE = {
  confirmed: {
    label: "Confirmed",
    text: "Pre-registered comparison, significant after Holm correction, on changes that were not used to choose settings.",
  },
  tie: {
    label: "No credible difference",
    text: "The 95% interval of the difference includes zero: the data cannot tell these apart.",
  },
  mixed: {
    label: "Mixed",
    text: "Pre-registered, but the comparisons point in different directions.",
  },
  exploratory: {
    label: "Exploratory",
    text: "Not a pre-registered test, or small groups. Treat it as a strong lead, not a result.",
  },
};

export const ROLE = {
  pilot: ["exploratory", "Exploratory"],
  validation: ["confirmatory", "Confirmatory"],
  combined: ["descriptive", "Descriptive"],
  full: ["confirmatory", "Confirmatory"],
  confirmation: ["confirmatory", "Confirmatory"],
};

/* The two comparisons fixed in configs/confirm249.toml before the confirmation run. */
export const CONFIRM_TESTS = [
  ["ppr_jev", "ppr"],
  ["ppr_jev", "hybrid@200"],
];

/* Add the held-out confirmation run (its own report.json, same schema) to the main report as a
   fifth cohort. Its local strategies are the same runs as the main report's on those changes, so
   per-change rows gain only the Jev strategies and the cohort key. Nothing is recomputed. */
export function mergeConfirmation(report, confirmation) {
  if (!report || !confirmation || confirmation.schema !== report.schema || !confirmation.cohorts?.validation) return report;
  const src = confirmation.cohorts.validation;
  const cohort = {
    ...src,
    key: "confirmation",
    label: "Held-out confirmation",
    description:
      "The changes where Jev had never run, used to test PPR + Jev under a configuration frozen before the run (configs/confirm249.toml).",
    confirmatory: true,
  };
  const extra = Object.fromEntries(confirmation.instances.map((i) => [i.id, i]));
  const added = confirmation.order.filter((s) => !report.order.includes(s));
  const instances = report.instances.map((i) => {
    const x = extra[i.id];
    if (!x) return i;
    const recall = { ...i.recall };
    const file_recall = { ...i.file_recall };
    for (const s of Object.keys(x.recall)) if (!(s in recall)) recall[s] = x.recall[s];
    for (const s of Object.keys(x.file_recall || {})) if (!(s in file_recall)) file_recall[s] = x.file_recall[s];
    return { ...i, recall, file_recall, cohorts: [...i.cohorts, "confirmation"] };
  });
  return {
    ...report,
    order: [...report.order, ...added],
    labels: { ...report.labels, ...confirmation.labels },
    about: { ...report.about, ...confirmation.about },
    cohort_order: [...report.cohort_order, "confirmation"],
    cohorts: { ...report.cohorts, confirmation: cohort },
    instances,
    confirmation: {
      fingerprint: confirmation.fingerprint,
      created_at: confirmation.created_at,
      frozen: confirmation.frozen,
      cost: confirmation.cost,
      instances: confirmation.instances.length,
    },
  };
}

/* The main run re-scored with strategies added afterwards (PPR + Jev), from cached Jev answers.
   Only the added strategies are taken from it: every other number stays the main report's own.
   They are exploratory in the main run's cohorts, because they were designed after looking at
   those changes. Returned unchanged if the re-scored run does not cover the same changes. */
export function mergeRescore(report, rescore) {
  if (!report || !rescore || rescore.schema !== report.schema || !rescore.instances) return report;
  const ids = new Set(report.instances.map((i) => i.id));
  if (rescore.instances.length !== ids.size || !rescore.instances.every((i) => ids.has(i.id))) return report;
  const added = rescore.order.filter((s) => !report.order.includes(s));
  if (!added.length) return report;
  const pick = (obj) => Object.fromEntries(Object.entries(obj || {}).filter(([s]) => added.includes(s)));
  const isAdded = (key) => key.split("|").some((s) => added.includes(s));
  const rows = (mine, theirs) =>
    mine.map((row) => {
      const other = theirs?.find((x) => x.label === row.label);
      if (!other) return row;
      const out = { ...row };
      for (const [k, v] of Object.entries(other)) {
        if (v && typeof v === "object" && !Array.isArray(v) && row[k] && typeof row[k] === "object") out[k] = { ...row[k], ...pick(v) };
      }
      return out;
    });
  const cohorts = { ...report.cohorts };
  const touched = [];
  for (const key of report.cohort_order) {
    const mine = report.cohorts[key];
    const theirs = rescore.cohorts?.[key];
    const extra = theirs ? added.filter((s) => theirs.strategies.includes(s)) : [];
    if (!extra.length || theirs.instances !== mine.instances || theirs.budget !== mine.budget) continue;
    touched.push(key);
    cohorts[key] = {
      ...mine,
      strategies: [...mine.strategies, ...extra],
      leaderboard: { ...mine.leaderboard, ...pick(theirs.leaderboard) },
      losses: { ...mine.losses, ...pick(theirs.losses) },
      coverage: { ...mine.coverage, ...pick(theirs.coverage) },
      pairwise: { ...mine.pairwise, ...Object.fromEntries(Object.entries(theirs.pairwise).filter(([k]) => isAdded(k))) },
      by_language: rows(mine.by_language, theirs.by_language),
      by_size: rows(mine.by_size, theirs.by_size),
    };
  }
  if (!touched.length) return report;
  const extra = Object.fromEntries(rescore.instances.map((i) => [i.id, i]));
  const instances = report.instances.map((i) => {
    const x = extra[i.id];
    const recall = pick(x.recall);
    if (!Object.keys(recall).length) return i;
    return { ...i, recall: { ...i.recall, ...recall }, file_recall: { ...i.file_recall, ...pick(x.file_recall) } };
  });
  return {
    ...report,
    order: [...report.order, ...added],
    labels: { ...report.labels, ...pick(rescore.labels) },
    about: { ...report.about, ...pick(rescore.about) },
    cohorts,
    instances,
    rescore: {
      fingerprint: rescore.fingerprint,
      created_at: rescore.created_at,
      frozen: rescore.frozen,
      cost: rescore.cost,
      strategies: added,
      cohorts: touched,
    },
  };
}

/* Strategies whose numbers in this cohort are exploratory: added to the main run's cohorts after
   their design had looked at those changes. */
export const exploratory = (report, key) => (report.rescore?.cohorts.includes(key) ? report.rescore.strategies : []);

/* -- Formatting --------------------------------------------------------------------------- */

export const pct = (v, d = 1) => (v == null ? "—" : (v * 100).toFixed(d) + "%");
/* Shares of a whole: a value that rounds to 0 but is not zero reads "<1%", never "0%". */
export const share = (v) => (v == null ? "—" : v > 0 && v < 0.005 ? "<1%" : Math.round(v * 100) + "%");
export const pts = (v, d = 1) => (v == null ? "—" : (v >= 0 ? "+" : "−") + Math.abs(v * 100).toFixed(d) + " pts");
const signedNum = (v, d) => (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(d);
export const ciPct = (ci, d = 1) => (ci ? `${(ci[0] * 100).toFixed(d)}–${(ci[1] * 100).toFixed(d)}%` : "");
export const ciPts = (ci, d = 1) => (ci ? `${signedNum(ci[0] * 100, d)} to ${signedNum(ci[1] * 100, d)}` : "");
export const usd = (v) => (v == null ? "—" : v === 0 ? "Free" : "$" + v.toFixed(v < 0.01 ? 4 : 2));
export const ms = (v) => (v == null ? "—" : v >= 1000 ? (v / 1000).toFixed(1) + "\u00a0s" : Math.round(v) + "\u00a0ms");
export const pval = (p) => (p == null ? "—" : p < 0.001 ? "< 0.001" : p.toFixed(3));
export const int = (v) => (v == null ? "—" : Math.round(v).toLocaleString("en-US"));
export const kTokens = (b) => `${+b / 1000}K`;
export const includesZero = (ci) => !!ci && ci[0] <= 0 && ci[1] >= 0;
export const offlineMs = (entry) => {
  const o = entry?.offline_ms;
  if (o == null) return null;
  return typeof o === "number" ? o : Object.values(o).reduce((a, b) => a + (b || 0), 0);
};

/* -- Leaderboard -------------------------------------------------------------------------- */

/* One row per strategy at the cohort's headline budget, best mean first. "Tied" means the
   report's paired, repository-clustered 95% interval of the difference from the leader includes
   zero. Raw interval overlap is not used: it would call strategies tied that the report's paired
   test separates. */
export function leaderboard(report, key, skip = []) {
  const c = report.cohorts[key];
  const b = c.budget;
  const rows = c.strategies.filter((s) => !skip.includes(s)).map((s) => {
    const e = c.leaderboard[s];
    const m = e.budgets[b];
    return {
      s,
      label: report.labels[s],
      recall: m.recall.mean,
      ci: m.recall.cluster_ci,
      paired_ci: m.recall.ci,
      n: m.recall.n,
      inside: m.inside_recall.mean,
      inside_n: m.inside_recall.n,
      inside_ci: m.inside_recall.cluster_ci || null,
      outside: m.outside_recall.mean,
      outside_n: m.outside_recall.n,
      outside_ci: m.outside_recall.cluster_ci || null,
      file_recall: m.file_recall.mean,
      file_n: m.file_recall.n,
      file_precision: m.file_precision.mean,
      nontrivial: m.nontrivial_file_recall.mean,
      token_precision: m.token_precision.mean,
      per1k: m.recall_per_1k.mean,
      utilization: m.utilization?.mean,
      tokens: m.tokens_used?.mean,
      ndcg: e.ranking?.["ndcg@10"] ?? null,
      mrr: e.ranking?.mrr ?? null,
      p50: e.latency_ms.p50,
      p95: e.latency_ms.p95,
      e2e50: e.end_to_end_ms?.p50 ?? null,
      offline: offlineMs(e),
      cost: e.cost_usd,
      partial: e.partial,
      kind: e.kind,
    };
  });
  rows.sort((x, y) => (y.recall ?? -1) - (x.recall ?? -1));
  const leader = rows[0].s;
  for (const r of rows) {
    if (r.s === leader) {
      r.vs = null;
      r.tied = true;
      continue;
    }
    const p = c.pairwise[`${r.s}|${leader}`];
    r.vs = p || null;
    r.tied = p ? includesZero(p.cluster_ci) : null;
  }
  return { rows, leader, budget: b, cohort: c };
}

/* Strategies no other strategy beats on all three of: higher recall, lower median latency,
   lower cost. A simple dominance check on the reported means. */
export function frontier(rows) {
  const ok = rows.filter((r) => r.recall != null && r.p50 != null);
  const out = ok.filter(
    (a) =>
      !ok.some(
        (b) =>
          b !== a &&
          b.recall >= a.recall &&
          b.p50 <= a.p50 &&
          (b.cost ?? 0) <= (a.cost ?? 0) &&
          (b.recall > a.recall || b.p50 < a.p50 || (b.cost ?? 0) < (a.cost ?? 0)),
      ),
  );
  return out.sort((a, b) => a.p50 - b.p50).map((r) => r.s);
}

/* -- Pre-registered family ---------------------------------------------------------------- */

export function family(report) {
  return report.summary.find((q) => q.id === 7)?.comparisons || [];
}

/* The pre-registered entry for this exact comparison, if any (either direction). */
export function preregistered(report, a, b, cohort, metric = "recall") {
  if (cohort === "confirmation" && metric === "recall") {
    const c = report.cohorts.confirmation;
    for (const [x, y] of CONFIRM_TESTS) {
      if (x === a && y === b) return { ...c.pairwise[`${a}|${b}`], confirmation: true, flipped: false };
      if (x === b && y === a) return { ...c.pairwise[`${b}|${a}`], confirmation: true, flipped: true };
    }
    return null;
  }
  for (const x of family(report)) {
    if (x.cohort !== cohort || x.metric !== metric) continue;
    if (x.a_name === a && x.b_name === b) return { ...x, flipped: false };
    if (x.a_name === b && x.b_name === a) return { ...x, flipped: true };
  }
  return null;
}

/* -- Findings for the verdict ------------------------------------------------------------- */

const find = (rows, s) => rows.find((r) => r.s === s);

export function findings(report) {
  /* The verdict is about the pre-registered test, so strategies added afterwards and exploratory
     in these cohorts are left out of it; they have their own card from the confirmation run. */
  const val = leaderboard(report, "validation", exploratory(report, "validation"));
  const full = leaderboard(report, "full");
  const V = report.cohorts.validation;
  const F = report.cohorts.full;
  const q = Object.fromEntries(report.summary.map((x) => [x.id, x]));
  const cmp = (id, a, b, metric = "recall") =>
    q[id]?.comparisons.find((x) => x.a_name === a && x.b_name === b && x.metric === metric);

  const ppr = find(val.rows, "ppr");
  const h100 = find(val.rows, "hybrid@100");
  const h200 = find(val.rows, "hybrid@200");
  const pprVsH200 = V.pairwise["ppr|hybrid@200"];
  const pprVsH100 = V.pairwise["ppr|hybrid@100"];
  const tiedTop = val.rows.filter((r) => r.tied).map((r) => r.s);

  const fppr = find(full.rows, "ppr");
  const fdiff = find(full.rows, "diffctx");
  const fsem = find(full.rows, "semantic");
  const faider = find(full.rows, "aider");
  const funion = find(full.rows, "union");

  let conf = null;
  const C = report.cohorts.confirmation;
  if (C && C.strategies.includes("ppr_jev")) {
    const lb = leaderboard(report, "confirmation");
    const tests = CONFIRM_TESTS.map(([a, b]) => C.pairwise[`${a}|${b}`]);
    conf = {
      C,
      lb,
      combo: find(lb.rows, "ppr_jev"),
      ppr: find(lb.rows, "ppr"),
      h200: find(lb.rows, "hybrid@200"),
      vsPpr: tests[0],
      vsH200: tests[1],
      pprVsH200: C.pairwise["ppr|hybrid@200"],
      passed: tests.every((t) => t && t.delta > 0 && !includesZero(t.cluster_ci) && t.p != null && t.p < 0.025),
      at: Object.fromEntries(
        report.budgets.map((b) => [b, Object.fromEntries(["ppr_jev", "ppr", "hybrid@200"].map((s) => [s, C.leaderboard[s].budgets[b].recall.mean]))]),
      ),
      losses: C.losses.ppr_jev,
      run: report.confirmation,
    };
  }

  return {
    conf,
    val,
    full,
    tiedTop,
    leaderVal: val.leader,
    ppr,
    h100,
    h200,
    pprVsH200,
    pprVsH100,
    h200VsH100: V.pairwise["hybrid@200|hybrid@100"],
    fppr,
    fdiff,
    fsem,
    faider,
    funion,
    q6: q[6],
    q8: q[8],
    jevVsRrf100: cmp(3, "hybrid@100", "rrf"),
    jevVsRrf200: cmp(3, "hybrid@200", "rrf"),
    rrfVsPpr: cmp(2, "rrf", "ppr"),
    jevVsDiffctx: cmp(1, "hybrid@200", "diffctx"),
    rrfVsDiffctxFile: cmp(1, "rrf", "diffctx", "file_recall"),
    jevVsSemantic: cmp(4, "hybrid@200", "semantic"),
    jevVsRrfOutside: cmp(5, "hybrid@200", "rrf", "outside_recall"),
    status: Object.fromEntries(report.summary.map((x) => [x.id, x.status])),
    significant: family(report).filter((x) => x.p_holm != null && x.p_holm < 0.05).length,
    tested: family(report).length,
    lossesFull: F.losses.ppr,
    lossesVal: V.losses.ppr,
    oracleVal: V.oracle[V.budget],
    oracleFull: F.oracle[F.budget],
    discoveryVal: V.discovery,
    shortlistVal: V.shortlist,
    pilot: {
      lb: leaderboard(report, "pilot", exploratory(report, "pilot")),
      pprVsH200: report.cohorts.pilot.pairwise["ppr|hybrid@200"],
      at8k: Object.fromEntries(
        ["ppr", "hybrid@200", "hybrid@100"].map((s) => [s, report.cohorts.pilot.leaderboard[s].budgets["8000"].recall.mean]),
      ),
    },
  };
}

/* -- Breakdowns ---------------------------------------------------------------------------- */

/* Mean recall per repository at a budget, from the per-change rows. Changes with no needed
   unchanged code (gold_spans = 0) have no recall and are left out. Descriptive only. */
export function byRepository(report, key, budget) {
  const c = report.cohorts[key];
  const groups = new Map();
  for (const i of report.instances) {
    if (!i.cohorts.includes(key)) continue;
    let g = groups.get(i.repo);
    if (!g) groups.set(i.repo, (g = { label: i.repo, instances: 0, with_context: 0, language: i.language, sums: {}, ns: {} }));
    g.instances++;
    if (!(i.gold_spans > 0)) continue;
    g.with_context++;
    for (const s of c.strategies) {
      const v = i.recall[s]?.[budget];
      if (v == null) continue;
      g.sums[s] = (g.sums[s] || 0) + v;
      g.ns[s] = (g.ns[s] || 0) + 1;
    }
  }
  return [...groups.values()]
    .map((g) => ({
      label: g.label,
      language: g.language,
      instances: g.instances,
      with_context: g.with_context,
      repositories: 1,
      recall: Object.fromEntries(c.strategies.map((s) => [s, g.ns[s] ? g.sums[s] / g.ns[s] : null])),
    }))
    .sort((a, b) => b.with_context - a.with_context || a.label.localeCompare(b.label));
}

/* Per-change pairs for a head-to-head: changes in the cohort where both strategies have a
   recall at the budget. */
export function changePairs(report, key, a, b, budget) {
  const out = [];
  for (const i of report.instances) {
    if (!i.cohorts.includes(key)) continue;
    const x = i.recall[a]?.[budget],
      y = i.recall[b]?.[budget];
    if (x == null || y == null) continue;
    out.push({ id: i.id, repo: i.repo, language: i.language, changed: i.changed_tokens, x, y, d: x - y });
  }
  return out;
}

/* Failures grouped by stage, each with its first error line. */
export function failureGroups(report) {
  const g = {};
  for (const f of report.failures || []) {
    (g[f.stage] ||= []).push({ instance: f.instance, error: String(f.error || "").split("\n")[0] });
  }
  return g;
}

/* F1: the harmonic mean of a precision and a recall. The report stores no F1, so the
   scoreboard applies this to the two reported averages; it is not a mean of per-change F1s
   and has no interval. */
export const f1 = (p, r) => (p == null || r == null ? null : p + r === 0 ? 0 : (2 * p * r) / (p + r));

/* What each strategy was supposed to find versus what it sent, at any budget: recall,
   precision and F1 for code (tokens) and for files. The tie with the leader exists only at the
   cohort's headline budget, where the report has pairwise comparisons. */
export function scoreboard(report, key, budget) {
  const c = report.cohorts[key];
  const b = String(budget || c.budget);
  const headline = b === String(c.budget);
  const ties = headline ? Object.fromEntries(leaderboard(report, key).rows.map((r) => [r.s, r.tied])) : {};
  const rows = c.strategies
    .map((s) => {
      const m = c.leaderboard[s].budgets[b];
      if (!m) return null;
      const recall = m.recall.mean;
      const precision = m.token_precision.mean;
      const fileRecall = m.file_recall.mean;
      const filePrecision = m.file_precision.mean;
      return {
        s,
        label: report.labels[s],
        recall,
        ci: m.recall.cluster_ci,
        n: m.recall.n,
        precision,
        f1: f1(precision, recall),
        fileRecall,
        filePrecision,
        fileF1: f1(filePrecision, fileRecall),
        fileN: m.file_recall.n,
        tokens: m.tokens_used?.mean ?? null,
        utilization: m.utilization?.mean ?? null,
        tied: headline ? ties[s] : null,
      };
    })
    .filter(Boolean);
  rows.sort((x, y) => (y.recall ?? -1) - (x.recall ?? -1));
  return { rows, budget: b, headline, cohort: c };
}

/* -- Summary scope helpers -------------------------------------------------------------------
   Simple views of the per-change scores (means, differences, counts, grouping), so the summary
   can follow any budget and baseline. Intervals and p-values still come only from the report,
   which computes them at each cohort's own budget. */

/* The leaderboard of a cohort at another of its budgets. */
export function leaderboardAt(report, key, budget, skip = []) {
  const c = report.cohorts[key];
  return leaderboard({ ...report, cohorts: { ...report.cohorts, [key]: { ...c, budget: String(budget) } } }, key, skip);
}

/* Strategy a against b on each change of a cohort that has a score for both, at one budget.
   Won / lost / tied by exact comparison, as the report counts them. */
export function paired(report, key, a, b, budget) {
  const rows = [];
  for (const i of report.instances) {
    if (!i.cohorts.includes(key)) continue;
    const x = i.recall[a]?.[budget],
      y = i.recall[b]?.[budget];
    if (x == null || y == null) continue;
    rows.push({ id: i.id, repo: i.repo, language: i.language, changed_tokens: i.changed_tokens, a: x, b: y, d: x - y });
  }
  const n = rows.length;
  return {
    n,
    rows,
    delta: n ? rows.reduce((s, r) => s + r.d, 0) / n : null,
    wins: rows.filter((r) => r.d > 0).length,
    losses: rows.filter((r) => r.d < 0).length,
    ties: rows.filter((r) => r.d === 0).length,
  };
}

/* The report's change-size groups (changed-code tokens), labelled as the report labels them. */
const SIZES = [
  [0, 100],
  [100, 400],
  [400, 1600],
  [1600, null],
];
const n0 = (v) => v.toLocaleString("en-US");
export const sizeOf = (tokens) => {
  const [lo, hi] = SIZES.find(([lo, hi]) => tokens >= lo && (hi == null || tokens < hi));
  return hi == null ? `${n0(lo)}+` : !lo ? `under ${n0(hi)}` : `${n0(lo)}–${n0(hi - 1)}`;
};
export const SIZE_ORDER = SIZES.map(([lo]) => sizeOf(lo));

/* Mean of a, of b and their difference within each language and each change size. */
export function gainByGroup(pair) {
  const group = (keyOf, order) => {
    const m = new Map();
    for (const r of pair.rows) {
      const k = keyOf(r);
      if (!m.has(k)) m.set(k, { label: k, n: 0, a: 0, b: 0, repos: new Set() });
      const g = m.get(k);
      g.n++;
      g.a += r.a;
      g.b += r.b;
      g.repos.add(r.repo);
    }
    const out = [...m.values()].map((g) => ({ label: g.label, n: g.n, repos: g.repos.size, a: g.a / g.n, b: g.b / g.n, d: (g.a - g.b) / g.n }));
    return order ? out.sort((x, y) => order.indexOf(x.label) - order.indexOf(y.label)) : out.sort((x, y) => y.n - x.n || x.label.localeCompare(y.label));
  };
  return { language: group((r) => r.language), size: group((r) => sizeOf(r.changed_tokens), SIZE_ORDER) };
}

/* Budgets at which a, with half the tokens, finds at least as much as b (both rounded to 0.1 pt). */
export function halfBudget(report, key, a, b) {
  const L = report.cohorts[key].leaderboard;
  const at = (s, k) => L[s]?.budgets[k]?.recall.mean;
  const r1 = (v) => Math.round(v * 1000);
  const ks = report.budgets.map(Number);
  return ks
    .filter((k) => ks.includes(k * 2) && at(a, k) != null && at(b, k * 2) != null && r1(at(a, k)) >= r1(at(b, k * 2)))
    .map((k) => ({ small: k, big: k * 2, a: at(a, k), b: at(b, k * 2) }));
}
