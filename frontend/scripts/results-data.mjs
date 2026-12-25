// Adds the benchmark results to the built results site (dist-results/) so it needs no server:
// data/results.json holds the main report and the optional confirmation and re-scored runs, and
// data/inspect/<run>/ holds the per-change files the page opens. Reads the benchmark workdirs and
// never writes to them. Local paths in error messages are shortened to "~/" in the published copy.
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(new URL("..", import.meta.url));
const out = resolve(here, process.argv[2] || "dist-results");
const bench = resolve(here, process.env.CONTEXT_BENCH || "../benchmarks/context-retrieval");
const dirs = { report: "work", confirmation: "work-confirm", rescore: "work-pprjev" };
// The custom domain GitHub Pages serves the site at; RESULTS_DOMAIN="" publishes without one.
const domain = process.env.RESULTS_DOMAIN ?? "tortoise.ypatodkar.com";

const home = /\/(?:Users|home)\/[^/\s"']+\//g;
const scrub = (report) => {
  for (const f of report.failures || []) if (typeof f.error === "string") f.error = f.error.replace(home, "~/");
  return report;
};

const data = {};
for (const [key, dir] of Object.entries(dirs)) {
  const path = join(bench, dir, "report.json");
  data[key] = existsSync(path) ? scrub(JSON.parse(readFileSync(path, "utf8"))) : null;
}
if (!data.report) throw Error(`No report at ${join(bench, dirs.report, "report.json")}`);
const leaks = JSON.stringify(data).match(home);
if (leaks) throw Error(`Local paths left in the data: ${[...new Set(leaks)].join(", ")}`);

// The page opens main-run changes from the re-scored run when there is one (same selections, plus
// PPR + Jev), held-out changes from the confirmation run.
const runs = [[data.rescore ? "rescore" : "report"], ["confirmation"]]
  .map(([k]) => [dirs[k], data[k]?.fingerprint])
  .filter(([, fp]) => fp);

mkdirSync(join(out, "data"), { recursive: true });
writeFileSync(join(out, "data", "results.json"), JSON.stringify(data));
let files = 0;
for (const [dir, fp] of runs) {
  const from = join(bench, dir, "inspect", fp);
  const to = join(out, "data", "inspect", fp);
  mkdirSync(to, { recursive: true });
  for (const name of readdirSync(from)) {
    if (!name.endsWith(".json.gz")) continue;
    copyFileSync(join(from, name), join(to, name));
    files++;
  }
}
if (existsSync(join(out, "results.html"))) renameSync(join(out, "results.html"), join(out, "index.html"));
writeFileSync(join(out, ".nojekyll"), "");
if (domain) writeFileSync(join(out, "CNAME"), domain + "\n");
console.log(`results site data: ${Object.keys(data).filter((k) => data[k]).join(", ")}; ${files} change files from ${runs.map(([d]) => d).join(", ")}`);
