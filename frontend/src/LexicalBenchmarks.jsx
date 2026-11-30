import React, { useEffect, useState } from "react";
import { ArrowRight, Bookmark, Plus, Play, Pencil, X } from "lucide-react";
import { corpora, lexicalRequest as api } from "./lexicalApi";

const blank = () => ({
  path: "",
  symbol: "",
  start_line: "",
  end_line: "",
  label: "",
});
function asInputs(target) {
  return Object.fromEntries(
    Object.entries(target).map(([key, v]) => [key, v ?? ""]),
  );
}
function sameLocation(a, b) {
  return ["path", "symbol", "start_line", "end_line"].every(
    (k) => String(a[k] ?? "") === String(b[k] ?? ""),
  );
}

export default function LexicalBenchmarks({
  url,
  options,
  ready,
  seed,
  onSeedUsed,
  settings,
}) {
  const [cases, setCases] = useState(null),
    [draft, setDraft] = useState(null),
    [scores, setScores] = useState(null);
  const [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [busy, setBusy] = useState(""),
    [reload, setReload] = useState(0);
  useEffect(() => {
    const ctl = new AbortController();
    api(url + "&view=benchmarks", null, ctl.signal)
      .then((d) => setCases(d.benchmarks))
      .catch((e) => {
        if (!ctl.signal.aborted) setError(e.message);
      });
    return () => ctl.abort();
  }, [url, reload]);
  useEffect(() => {
    if (!seed || !cases) return;
    const saved = cases.find((c) => c.query === seed.query);
    const targets = (saved?.targets ?? []).map(asInputs);
    if (!targets.some((t) => sameLocation(t, seed.target)))
      targets.push({ ...seed.target, label: "" });
    setDraft({ query: seed.query, originalQuery: saved?.query, targets });
    setNotice("");
    onSeedUsed();
  }, [cases, seed, onSeedUsed]);
  function edit(item) {
    setNotice("");
    setError("");
    setDraft(
      item
        ? {
            query: item.query,
            originalQuery: item.query,
            targets: item.targets.map(asInputs),
          }
        : { query: "", targets: [blank()] },
    );
  }
  function change(i, key, value) {
    setDraft((d) => ({
      ...d,
      targets: d.targets.map((t, j) => (i === j ? { ...t, [key]: value } : t)),
    }));
  }
  async function save(e) {
    e.preventDefault();
    setBusy("save");
    setError("");
    try {
      const query = draft.query.trim();
      if (
        query !== draft.originalQuery &&
        cases.some((item) => item.query === query)
      ) {
        throw new Error(
          "This query already has a benchmark. Open the saved query to edit its expected results.",
        );
      }
      const targets = draft.targets.map((t) => ({
        path: t.path.trim(),
        symbol: t.symbol.trim() || null,
        start_line: t.start_line === "" ? null : Number(t.start_line),
        end_line: t.end_line === "" ? null : Number(t.end_line),
        label: Number(t.label),
      }));
      await api(url, { action: "save_benchmark", query, targets });
      setCases((prev) => [
        ...(prev || []).filter((c) => c.query !== query),
        { query, targets },
      ]);
      setScores(null);
      setNotice("Benchmark saved.");
      setDraft(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }
  async function evaluate() {
    setBusy("evaluate");
    setError("");
    setNotice("");
    try {
      const d = await api(url, { action: "evaluate", ...options });
      setScores({
        metrics: d.metrics,
        k: options.k,
        tokenizer: options.tokenizer,
        weights: options.weights,
      });
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }
  const metrics =
    scores?.k === options.k &&
    scores.tokenizer === options.tokenizer &&
    scores.weights === options.weights
      ? scores.metrics
      : null;
  return (
    <div className="lx-bench">
      {error && (
        <p className="lx-error" role="alert">
          {error}{" "}
          {!cases && (
            <button
              className="lx-link"
              onClick={() => {
                setError("");
                setReload((v) => v + 1);
              }}
            >
              Retry
            </button>
          )}
        </p>
      )}
      {notice && (
        <p role="status" className="lx-notice">
          {notice}
        </p>
      )}
      {draft ? (
        <form className="lx-editor" onSubmit={save}>
          <header className="lx-row">
            <h3>Label a query</h3>
            <button
              className="lx-icon"
              aria-label="Close benchmark editor"
              type="button"
              onClick={() => setDraft(null)}
            >
              <X size={17} />
            </button>
          </header>
          <label>
            Search query
            <input
              required
              maxLength={512}
              value={draft.query}
              onChange={(e) => setDraft({ ...draft, query: e.target.value })}
            />
          </label>
          {draft.targets.map((t, i) => (
            <fieldset key={i}>
              <legend>Expected result {i + 1}</legend>
              <div className="lx-formgrid">
                <label>
                  File path
                  <input
                    required
                    value={t.path}
                    placeholder="src/…"
                    onChange={(e) => change(i, "path", e.target.value)}
                  />
                </label>
                <label>
                  Relevance
                  <select
                    required
                    aria-label="Relevance"
                    value={t.label}
                    onChange={(e) => change(i, "label", e.target.value)}
                  >
                    <option value="">Choose a label</option>
                    {[
                      "Irrelevant",
                      "Slightly relevant",
                      "Relevant",
                      "Highly relevant",
                    ].map((v, n) => (
                      <option key={v} value={n}>
                        {v} ({n})
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <details
                open={
                  Boolean(t.symbol || t.start_line || t.end_line) || undefined
                }
              >
                <summary>Symbol and line range</summary>
                <div className="lx-formgrid">
                  <label>
                    Symbol
                    <input
                      value={t.symbol}
                      onChange={(e) => change(i, "symbol", e.target.value)}
                    />
                  </label>
                  {["start_line", "end_line"].map((key, j) => (
                    <label key={key}>
                      {j ? "Last line" : "First line"}
                      <input
                        type="number"
                        min={j ? Number(t.start_line) || 1 : 1}
                        required={Boolean(j ? t.start_line : t.end_line)}
                        value={t[key]}
                        onChange={(e) => change(i, key, e.target.value)}
                      />
                    </label>
                  ))}
                </div>
              </details>
              {draft.targets.length > 1 && (
                <button
                  type="button"
                  className="lx-link"
                  onClick={() =>
                    setDraft({
                      ...draft,
                      targets: draft.targets.filter((_, j) => j !== i),
                    })
                  }
                >
                  Remove location
                </button>
              )}
            </fieldset>
          ))}
          <div className="lx-row">
            <button
              type="button"
              className="lx-link"
              onClick={() =>
                setDraft({ ...draft, targets: [...draft.targets, blank()] })
              }
            >
              <Plus />
              Add location
            </button>
            <button className="lx-primary" disabled={Boolean(busy)}>
              {busy === "save"
                ? "Saving…"
                : draft.originalQuery &&
                    draft.query.trim() !== draft.originalQuery
                  ? "Save as new benchmark"
                  : "Save benchmark"}
              <ArrowRight />
            </button>
          </div>
        </form>
      ) : (
        <>
          <div className="lx-row">
            <h3>
              {cases === null
                ? "Saved queries"
                : cases.length +
                  " saved " +
                  (cases.length === 1 ? "query" : "queries")}
            </h3>
            {!!cases?.length && (
              <button className="lx-secondary" onClick={() => edit(null)}>
                <Plus />
                New benchmark
              </button>
            )}
          </div>
          {cases === null ? (
            <p role="status">Loading benchmarks…</p>
          ) : cases.length === 0 ? (
            <div className="lx-empty">
              <Bookmark />
              <h3>Add your first benchmark</h3>
              <p>Save a query and the file or symbol you expect it to find.</p>
              <button className="lx-primary" onClick={() => edit(null)}>
                <Plus />
                New benchmark
              </button>
            </div>
          ) : (
            <>
              <div className="lx-list">
                {cases.map((item) => (
                  <button
                    className="lx-example"
                    key={item.query}
                    onClick={() => edit(item)}
                  >
                    <Bookmark />
                    <span>
                      <strong>{item.query}</strong>
                      <small>
                        {item.targets.length} expected{" "}
                        {item.targets.length === 1 ? "location" : "locations"}
                      </small>
                    </span>
                    <Pencil className="lx-tail" />
                  </button>
                ))}
              </div>
              {settings}
              <button
                className="lx-primary"
                disabled={!ready || Boolean(busy)}
                onClick={evaluate}
              >
                <Play />
                {busy === "evaluate" ? "Evaluating…" : "Evaluate benchmarks"}
              </button>
            </>
          )}
          {metrics && (
            <div className="lx-metrics">
              <h3>Results at top {scores.k}</h3>
              <div className="lx-table">
                <table>
                  <thead>
                    <tr>
                      {[
                        "Search method",
                        "Precision@K",
                        "Recall@K",
                        "MRR",
                        "Mean latency",
                      ].map((s) => (
                        <th key={s}>{s}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(metrics).map(([c, m]) => (
                      <tr key={c}>
                        <th>{corpora[c]}</th>
                        <td>{m.precision.toFixed(3)}</td>
                        <td>{m.recall?.toFixed(3) ?? "—"}</td>
                        <td>{m.mrr.toFixed(3)}</td>
                        <td>{m.latency_ms.toFixed(1)} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
