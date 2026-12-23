import React, { useEffect, useMemo, useState } from "react";
import { FlaskConical } from "lucide-react";
import ContextInspector from "./ContextInspector";
import ContextResults from "./ContextResults";
import { mergeConfirmation, mergeRescore } from "./resultsModel";
import "./context.css";
import "./results.css";

const BASE = "/context-retrieval";
const THEME_KEY = "tortoise-results-theme";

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
    cohort: q.get("cohort"),
    budget: q.get("budget"),
    strategy: q.get("strategy"),
  };
}

function href(id, state) {
  const q = new URLSearchParams();
  if (state.cohort) q.set("cohort", state.cohort);
  if (id && state.budget) q.set("budget", state.budget);
  if (id && state.strategy) q.set("strategy", state.strategy);
  const s = q.toString();
  return (id ? `${BASE}/${encodeURIComponent(id)}` : BASE) + (s ? "?" + s : "");
}

/* Light, dark or the system's choice. The results page is dark-ready; the per-change inspector
   is not yet, so the page theme applies only while the dashboard is showing. */
function useTheme(active) {
  const [theme, setTheme] = useState(() => {
    const q = new URLSearchParams(location.search).get("theme");
    if (["auto", "light", "dark"].includes(q)) return q;
    try {
      return localStorage.getItem(THEME_KEY) || "auto";
    } catch {
      return "auto";
    }
  });
  const [systemDark, setSystemDark] = useState(() => matchMedia("(prefers-color-scheme: dark)").matches);
  useEffect(() => {
    const mq = matchMedia("(prefers-color-scheme: dark)");
    const on = (e) => setSystemDark(e.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  const effective = theme === "auto" ? (systemDark ? "dark" : "light") : theme;
  useEffect(() => {
    const root = document.documentElement;
    if (active) root.dataset.theme = effective;
    else delete root.dataset.theme;
    return () => delete root.dataset.theme;
  }, [active, effective]);
  const choose = (t) => {
    setTheme(t);
    try {
      localStorage.setItem(THEME_KEY, t);
    } catch {
      /* private mode: the choice lasts for this visit */
    }
  };
  return [theme, choose];
}

export default function ContextRetrieval() {
  const [data, setData] = useState(undefined),
    [error, setError] = useState(""),
    [url, setUrl] = useState(readUrl);

  useEffect(() => {
    document.title = "Tortoise · Context retrieval results";
    const ctl = new AbortController();
    get("/api/benchmarks/context-retrieval", ctl.signal)
      .then((d) => setData({ report: d.report, confirmation: d.confirmation || null, rescore: d.rescore || null }))
      .catch((e) => !ctl.signal.aborted && setError(e.message));
    const back = () => setUrl(readUrl());
    addEventListener("popstate", back);
    return () => {
      ctl.abort();
      removeEventListener("popstate", back);
    };
  }, []);

  const raw = data === undefined ? undefined : data.report;
  const report = useMemo(
    () => (raw && raw.schema === 4 ? mergeConfirmation(mergeRescore(raw, data.rescore), data.confirmation) : raw),
    [raw, data],
  );
  const ready = report && report.schema === 4;
  const state = useMemo(() => {
    if (!ready) return null;
    const cohort = report.cohorts[url.cohort] ? url.cohort : report.cohort_order.includes("validation") ? "validation" : report.cohort_order[0];
    const c = report.cohorts[cohort];
    return {
      id: url.id,
      cohort,
      budget: report.budgets.map(String).includes(url.budget) ? url.budget : c.budget,
      strategy: report.order.includes(url.strategy) ? url.strategy : null,
    };
  }, [ready, report, url]);

  const [theme, setTheme] = useTheme(!!state && !state.id);

  function navigate(next, push) {
    const merged = { ...state, ...next };
    const target = href(next.id === undefined ? state.id : next.id, merged);
    if (push) {
      history.pushState(null, "", target);
      scrollTo(0, 0);
    } else history.replaceState(null, "", target);
    setUrl(readUrl());
  }

  const wrap = (body) => <div className="cx">{body}</div>;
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
          Run <code>python -m context_retrieval report --config configs/expansion500.toml</code> in{" "}
          <code>benchmarks/context-retrieval</code>, then reload this page.
        </p>
      </div>,
    );
  // A change is read from the run that holds every strategy shown for its cohort: the confirmation
  // run for held-out changes, the re-scored run (same changes, with PPR + Jev added) for cohorts it
  // extends, otherwise the main run.
  const inspected =
    state.cohort === "confirmation" && data.confirmation
      ? data.confirmation
      : report.rescore?.cohorts.includes(state.cohort) && data.rescore
        ? data.rescore
        : report;
  if (state.id)
    return (
      <div className="cx">
        <ContextInspector
          key={state.id}
          report={inspected}
          id={state.id}
          budget={state.budget}
          strategy={state.strategy}
          set={(next) => navigate(next)}
          home={href(null, { ...state, strategy: null })}
          back={() => navigate({ id: null, strategy: null }, true)}
        />
      </div>
    );
  return (
    <ContextResults
      report={report}
      cohort={state.cohort}
      setCohort={(c) => navigate({ cohort: c, budget: report.cohorts[c].budget })}
      open={(id) => navigate({ id, budget: report.cohorts[state.cohort].budget }, true)}
      hrefFor={(id) => href(id, { ...state, budget: report.cohorts[state.cohort].budget })}
      theme={theme}
      setTheme={setTheme}
    />
  );
}
