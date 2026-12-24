import assert from "node:assert/strict";
import test from "node:test";
import { existsSync, readFileSync } from "node:fs";
import {
  byRepository,
  changePairs,
  ciPts,
  findings,
  frontier,
  includesZero,
  leaderboard,
  pct,
  preregistered,
  pts,
  share,
  usd,
} from "../src/resultsModel.js";

const path = new URL("../../benchmarks/context-retrieval/work/report.json", import.meta.url);
const report = existsSync(path) ? JSON.parse(readFileSync(path, "utf8")) : null;
const skip = report ? false : "benchmarks/context-retrieval/work/report.json is not present";
const near = (a, b, tol = 0.0005) => assert.ok(Math.abs(a - b) <= tol, `${a} is not ${b}`);

test("formatting never rounds a real share to zero", () => {
  assert.equal(share(0.0038), "<1%");
  assert.equal(share(0), "0%");
  assert.equal(share(0.554), "55%");
  assert.equal(pct(0.5536), "55.4%");
  assert.equal(pts(-0.0753), "−7.5 pts");
  assert.equal(ciPts([-0.042, 0.073]), "−4.2 to +7.3");
  assert.equal(usd(0), "Free");
  assert.equal(usd(0.00228), "$0.0023");
  assert.ok(includesZero([-0.01, 0.02]) && !includesZero([0.01, 0.02]));
});

test("frontier keeps only strategies nothing beats on recall, time and cost", () => {
  const rows = [
    { s: "a", recall: 0.5, p50: 100, cost: 0 },
    { s: "b", recall: 0.4, p50: 200, cost: 0 },
    { s: "c", recall: 0.6, p50: 300, cost: 0.01 },
    { s: "d", recall: 0.6, p50: 300, cost: 0 },
  ];
  assert.deepEqual(frontier(rows), ["a", "d"]);
});

test("leaderboard ties come from the paired clustered difference, not interval overlap", { skip }, () => {
  const val = leaderboard(report, "validation");
  assert.equal(val.leader, "ppr");
  assert.deepEqual(val.rows.filter((r) => r.tied).map((r) => r.s), ["ppr", "hybrid@100", "hybrid@200"]);
  /* RRF's own interval overlaps PPR's, yet the paired difference excludes zero. */
  const rrf = val.rows.find((r) => r.s === "rrf");
  assert.ok(rrf.ci[1] > val.rows[0].ci[0]);
  assert.equal(rrf.tied, false);
  const combined = leaderboard(report, "combined");
  assert.equal(combined.leader, "hybrid@100");
  assert.ok(combined.rows.find((r) => r.s === "ppr").tied);
  assert.equal(leaderboard(report, "pilot").rows.filter((r) => r.tied).length, 6);
});

test("verdict figures match report.md", { skip }, () => {
  const f = findings(report);
  near(f.ppr.recall, 0.554, 0.0005); // validation PPR 0.554 [0.50, 0.61]
  near(f.ppr.ci[0], 0.5, 0.005);
  near(f.ppr.ci[1], 0.61, 0.005);
  near(f.h100.recall, 0.547);
  near(f.h200.recall, 0.54);
  near(f.fppr.recall, 0.554); // all 500: PPR 0.554
  near(f.fdiff.recall, 0.279); // all 500: diffctx 0.279
  near(f.ppr.inside, 0.824);
  near(f.h200.inside, 0.69);
  near(f.ppr.outside, 0.077);
  near(f.h200.outside, 0.305);
  near(f.jevVsRrf100.delta, 0.083);
  near(f.jevVsRrf100.cluster_ci[0], 0.041);
  near(f.jevVsRrf100.cluster_ci[1], 0.134);
  near(f.rrfVsPpr.delta, -0.075);
  near(f.jevVsDiffctx.delta, 0.281);
  near(f.rrfVsDiffctxFile.delta, -0.026);
  near(f.jevVsRrfOutside.delta, 0.181);
  assert.equal(f.significant, 12);
  assert.equal(f.tested, 13);
  assert.equal(f.pprVsH200.n, 153);
  near(f.oracleVal, 0.889);
  near(f.oracleFull, 0.893);
  assert.equal(share(f.lossesFull.all.found), "55%");
  assert.equal(share(f.lossesFull.all.missed_ranking), "34%");
  assert.equal(share(f.lossesFull.all.missed_budget), "1%");
  assert.equal(share(f.lossesFull.all.missed_discovery), "10%");
  assert.equal(share(f.lossesFull.outside.found), "9%");
  assert.equal(share(f.lossesFull.outside.missed_discovery), "22%");
  near(f.pilot.lb.rows.find((r) => r.s === "ppr").recall, 0.49);
  near(f.pilot.lb.rows.find((r) => r.s === "hybrid@200").recall, 0.454);
  near(f.pilot.at8k["hybrid@200"], 0.575);
  near(f.pilot.at8k.ppr, 0.512);
  assert.equal(usd(report.cohorts.validation.leaderboard["hybrid@100"].cost_usd), "$0.0023");
  assert.equal(usd(report.cohorts.validation.leaderboard["hybrid@200"].cost_usd), "$0.0044");
  near(report.cost.ledger.cost_usd, 2.6867, 0.00005);
  near(report.cost.cap_usd, 3.0137, 0.00005);
});

test("pre-registered lookup finds the family entry in either direction", { skip }, () => {
  assert.ok(preregistered(report, "rrf", "ppr", "full"));
  assert.equal(preregistered(report, "ppr", "rrf", "full").flipped, true);
  assert.equal(preregistered(report, "ppr", "hybrid@200", "validation"), null);
});

test("per-change rows agree with the report's own counts", { skip }, () => {
  const v = report.cohorts.validation;
  const pairs = changePairs(report, "validation", "ppr", "hybrid@200", v.budget);
  const p = v.pairwise["ppr|hybrid@200"];
  assert.equal(pairs.length, p.n);
  near(pairs.reduce((a, x) => a + x.x, 0) / pairs.length, p.a, 1e-9);
  near(pairs.reduce((a, x) => a + x.y, 0) / pairs.length, p.b, 1e-9);
  const repos = byRepository(report, "validation", v.budget);
  assert.equal(repos.reduce((a, g) => a + g.instances, 0), v.instances);
  assert.equal(repos.reduce((a, g) => a + g.with_context, 0), p.n);
  assert.equal(repos.length, v.repositories);
});

test("scoreboard: precision and F1 against report.md", { skip: !report && "report.json not present" }, async () => {
  const { scoreboard, f1 } = await import("../src/resultsModel.js");
  assert.equal(f1(0.5, 0.5), 0.5);
  assert.equal(f1(0, 0), 0);
  const { rows, headline } = scoreboard(report, "validation");
  assert.equal(headline, true);
  const row = (s) => rows.find((r) => r.s === s);
  assert.equal(row("ppr").precision.toFixed(3), "0.117");
  assert.equal(row("ppr").filePrecision.toFixed(3), "0.496");
  assert.equal(row("hybrid@200").precision.toFixed(3), "0.124");
  assert.equal(row("hybrid@200").fileRecall.toFixed(3), "0.850");
  assert.equal(row("aider").precision.toFixed(3), "0.026");
  assert.ok(Math.abs(row("ppr").f1 - (2 * 0.117 * 0.554) / (0.117 + 0.554)) < 0.002);
  assert.deepEqual(rows.filter((r) => r.tied).map((r) => r.s).sort(), ["hybrid@100", "hybrid@200", "ppr"]);
  const at16 = scoreboard(report, "validation", "16000");
  assert.equal(at16.headline, false);
  assert.ok(at16.rows.every((r) => r.tied === null));
});

const confirmPath = new URL("../../benchmarks/context-retrieval/work-confirm/report.json", import.meta.url);
const confirmation = existsSync(confirmPath) ? JSON.parse(readFileSync(confirmPath, "utf8")) : null;

test("confirmation run merges as a fifth cohort without changing the main report", { skip: !(report && confirmation) && "reports not present" }, async () => {
  const m = await import("../src/resultsModel.js");
  const before = JSON.stringify(report);
  const merged = m.mergeConfirmation(report, confirmation);
  assert.equal(JSON.stringify(report), before, "main report is not mutated");
  assert.deepEqual(merged.cohort_order, [...report.cohort_order, "confirmation"]);
  assert.equal(merged.labels.ppr_jev, "PPR + Jev");
  const C = merged.cohorts.confirmation;
  assert.equal(C.instances, 249);
  assert.equal(C.with_context, 186);
  // Values against work-confirm/report.md
  assert.equal(C.leaderboard.ppr_jev.budgets["8000"].recall.mean.toFixed(3), "0.633");
  assert.equal(C.leaderboard.ppr.budgets["8000"].recall.mean.toFixed(3), "0.559");
  assert.equal(C.leaderboard["hybrid@200"].budgets["8000"].recall.mean.toFixed(3), "0.543");
  const f = m.findings(merged);
  assert.equal(f.conf.passed, true);
  assert.equal((f.conf.vsPpr.delta * 100).toFixed(1), "7.4");
  assert.equal((f.conf.vsH200.delta * 100).toFixed(1), "9.0");
  assert.equal(f.conf.vsPpr.n, 186);
  // Leaderboard: PPR + Jev leads and nothing is tied with it.
  const lb = m.leaderboard(merged, "confirmation");
  assert.equal(lb.leader, "ppr_jev");
  assert.deepEqual(lb.rows.filter((r) => r.tied).map((r) => r.s), ["ppr_jev"]);
  // Per-change rows: only the 249 gain the cohort, and their local scores are untouched.
  const rows = merged.instances.filter((i) => i.cohorts.includes("confirmation"));
  assert.equal(rows.length, 249);
  const orig = Object.fromEntries(report.instances.map((i) => [i.id, i]));
  for (const i of rows) assert.deepEqual(i.recall.ppr, orig[i.id].recall.ppr);
  const pairs = m.changePairs(merged, "confirmation", "ppr_jev", "ppr", "8000");
  assert.equal(pairs.length, 186);
  assert.equal(pairs.filter((p) => p.d > 1e-9).length, f.conf.vsPpr.wins);
  assert.equal(pairs.filter((p) => p.d < -1e-9).length, f.conf.vsPpr.losses);
  // The pre-registered lookup knows the two confirmation tests, in either order.
  assert.equal(m.preregistered(merged, "ppr", "ppr_jev", "confirmation").flipped, true);
  assert.equal(m.preregistered(merged, "ppr_jev", "rrf", "confirmation"), null);
  assert.equal(m.mergeConfirmation(report, null), report);
});

const rescorePath = new URL("../../benchmarks/context-retrieval/work-pprjev/report.json", import.meta.url);
const rescore = existsSync(rescorePath) ? JSON.parse(readFileSync(rescorePath, "utf8")) : null;

test("re-scored run adds PPR + Jev to the first 250 and leaves every other number alone", { skip: !(report && rescore) && "reports not present" }, async () => {
  const m = await import("../src/resultsModel.js");
  const before = JSON.stringify(report);
  const merged = m.mergeRescore(report, rescore);
  assert.equal(JSON.stringify(report), before, "the main report is not mutated");
  assert.deepEqual(merged.rescore.strategies, ["ppr_jev"]);
  assert.deepEqual(merged.rescore.cohorts, ["pilot", "validation", "combined"]);
  assert.equal(merged.cohorts.full, report.cohorts.full, "full has no Jev strategies");
  for (const key of merged.rescore.cohorts) {
    const [a, b] = [report.cohorts[key], merged.cohorts[key]];
    assert.deepEqual(b.strategies, [...a.strategies, "ppr_jev"]);
    for (const s of a.strategies) assert.equal(b.leaderboard[s], a.leaderboard[s], `${key} ${s} kept from the main report`);
    for (const k of Object.keys(a.pairwise)) assert.equal(b.pairwise[k], a.pairwise[k]);
    assert.deepEqual(m.exploratory(merged, key), ["ppr_jev"]);
  }
  assert.deepEqual(m.exploratory(merged, "full"), []);
  // Values against work-pprjev/report.json
  near(merged.cohorts.validation.leaderboard.ppr_jev.budgets["8000"].recall.mean, 0.617);
  near(merged.cohorts.combined.leaderboard.ppr_jev.budgets["8000"].recall.mean, 0.607);
  near(merged.cohorts.pilot.leaderboard.ppr_jev.budgets["4000"].recall.mean, 0.505);
  const vs = merged.cohorts.validation.pairwise["ppr_jev|ppr"];
  assert.equal(vs.n, 153);
  assert.equal(`${vs.wins}/${vs.losses}`, "27/4");
  assert.equal(merged.instances.filter((i) => i.recall.ppr_jev).length, 249);
  // The verdict ignores the exploratory strategy, so it reads exactly as before.
  const [f0, f1] = [m.findings(report), m.findings(merged)];
  assert.deepEqual(f1.tiedTop, f0.tiedTop);
  assert.equal(f1.leaderVal, f0.leaderVal);
  // The displayed leaderboard includes it, with ties from the report's own pairs.
  assert.equal(m.leaderboard(merged, "validation").leader, "ppr_jev");
  // Merged with the confirmation run, PPR + Jev is listed once.
  if (confirmation) {
    const both = m.mergeConfirmation(merged, confirmation);
    assert.equal(both.order.filter((s) => s === "ppr_jev").length, 1);
    assert.ok(both.cohorts.confirmation.strategies.includes("ppr_jev"));
  }
  assert.equal(m.mergeRescore(report, null), report);
});

test("summary scope helpers reproduce the report's held-out numbers from per-change scores", { skip: !(report && confirmation && rescore) && "reports not present" }, async () => {
  const m = await import("../src/resultsModel.js");
  const merged = m.mergeConfirmation(m.mergeRescore(report, rescore), confirmation);
  const C = merged.cohorts.confirmation;
  // Won / lost / tied and the paired difference match the report's pairwise at the cohort budget.
  for (const base of ["ppr", "rrf", "bm25", "ego", "hybrid@200"]) {
    const p = m.paired(merged, "confirmation", "ppr_jev", base, C.budget);
    const r = C.pairwise[`ppr_jev|${base}`];
    assert.deepEqual([p.n, p.wins, p.losses, p.ties], [r.n, r.wins, r.losses, r.ties], base);
    near(p.delta, r.delta, 1e-9);
  }
  // Group means match the report's by_language and by_size.
  const g = m.gainByGroup(m.paired(merged, "confirmation", "ppr_jev", "ppr", C.budget));
  for (const [mine, theirs] of [
    [g.language, C.by_language],
    [g.size, C.by_size],
  ])
    for (const t of theirs) {
      const x = mine.find((y) => y.label === t.label);
      assert.ok(x, t.label);
      assert.equal(x.n, t.with_context, t.label);
      near(x.a, t.recall.ppr_jev, 1e-9);
      near(x.b, t.recall.ppr, 1e-9);
    }
  // The leaderboard at another budget reads that budget's entries.
  const lb = m.leaderboardAt(merged, "confirmation", 16000);
  near(lb.rows.find((r) => r.s === "ppr").recall, C.leaderboard.ppr.budgets[16000].recall.mean, 1e-12);
  // PPR + Jev at 8K matches PPR at 16K once rounded; it does not beat PPR at 8K with 4K.
  assert.deepEqual(m.halfBudget(merged, "confirmation", "ppr_jev", "ppr").map((h) => h.small), [8000]);
});
