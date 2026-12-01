import React, { useEffect, useState } from "react";
import { ArrowRight, Database, RefreshCw, Search } from "lucide-react";
import { lexicalRequest as api } from "./lexicalApi";
import { Results } from "./SearchResults";

const usd = (n) => "$" + Number(n || 0).toFixed(6);
const space = (n) => ((n || 0) / 1048576).toFixed(2) + " MiB";
export default function SemanticPlayground({
  url,
  repository,
  sha,
  open,
  lexicalReady,
}) {
  const [configuration, setConfiguration] = useState(null),
    [draft, setDraft] = useState(null),
    [state, setState] = useState(null);
  const [query, setQuery] = useState(""),
    [k, setK] = useState(10),
    [compare, setCompare] = useState(false);
  const [review, setReview] = useState(null),
    [consent, setConsent] = useState(false),
    [result, setResult] = useState(null),
    [metrics, setMetrics] = useState(null);
  const [busy, setBusy] = useState(""),
    [error, setError] = useState(""),
    [revision, poll] = useState(0);
  const endpoint =
    url.replace("/lexical?", "/semantic?") +
    (configuration ? "&" + new URLSearchParams(configuration) : "");
  useEffect(() => {
    let timer;
    const ctl = new AbortController();
    async function check() {
      try {
        const d = await api(endpoint, null, ctl.signal);
        if (ctl.signal.aborted) return;
        setState(d);
        setDraft((old) => old || { model: d.model, dimensions: d.dimensions });
        if (d.state === "indexing") timer = setTimeout(check, 900);
      } catch (e) {
        if (!ctl.signal.aborted) setError(e.message);
      }
    }
    check();
    return () => {
      ctl.abort();
      clearTimeout(timer);
    };
  }, [endpoint, revision]);
  function clear() {
    setReview(null);
    setConsent(false);
    setResult(null);
    setMetrics(null);
    setError("");
  }
  async function preview(kind) {
    clear();
    setBusy("estimate");
    try {
      setReview(await api(endpoint, { action: "preview", kind, query }));
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }
  async function execute() {
    const kind = review.kind;
    setError("");
    setBusy(kind);
    const payload = {
      query,
      k: Number(k),
      plan: review.plan,
      ["authorize_" + (review.provider || "openai")]: consent,
    };
    try {
      if (kind === "index") {
        await api(endpoint, {
          ...payload,
          action: state.publication ? "refresh" : "build",
        });
        setState({
          ...state,
          state: "indexing",
          done: 0,
          total: review.cache_hits + review.cache_misses,
        });
      } else if (kind === "query") {
        const lexical = compare
          ? (
              await api(url, {
                action: "search",
                query,
                k: Number(k),
                configurations: ["D"],
              })
            ).runs
          : [];
        const semantic = await api(endpoint, { ...payload, action: "search" });
        setResult({ query, runs: [...lexical, semantic], semantic });
      } else
        setMetrics(await api(endpoint, { ...payload, action: "evaluate" }));
      setReview(null);
      setConsent(false);
    } catch (e) {
      setError(e.message);
      setReview(null);
      setConsent(false);
    } finally {
      setBusy("");
      poll((v) => v + 1);
    }
  }
  async function remove() {
    if (
      !window.confirm(
        "Delete this semantic index and its unshared cached vectors?",
      )
    )
      return;
    clear();
    setBusy("delete");
    try {
      await api(endpoint, { action: "delete" });
      setState({ ...state, state: "absent", publication: null });
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
      poll((v) => v + 1);
    }
  }
  const locked = Boolean(busy) || state?.state === "indexing",
    ready = Boolean(state?.publication);
  const usage = state?.usage || {},
    pub = state?.publication;
  return (
    <div className="lx-admin">
      {error && (
        <p role="alert" className="lx-error">
          {error}{" "}
          <button
            className="lx-link"
            onClick={() => {
              setError("");
              poll((v) => v + 1);
            }}
          >
            Reload status
          </button>
        </p>
      )}
      {state?.error && (
        <p role="alert" className="lx-error">
          {state.error}
        </p>
      )}
      {!state ? (
        <p role="status">Loading embedding index…</p>
      ) : (
        <>
          <section className="lx-admin-card">
            <div className="lx-row">
              <h3>
                <Database size={16} /> Embedding index
              </h3>
              <span className="lx-status" data-state={state.state}>
                <i />
                {
                  {
                    absent: "Not built",
                    indexing: "Indexing",
                    ready: "Ready",
                    failed: "Failed",
                    interrupted: "Interrupted",
                  }[state.state]
                }
              </span>
            </div>
            <p>
              {state.model} · {state.dimensions.toLocaleString()} dimensions
            </p>
            {pub && (
              <dl className="lx-stats">
                {[
                  [
                    "Published coverage",
                    pub.chunks.toLocaleString() +
                      " / " +
                      pub.chunks.toLocaleString(),
                  ],
                  ["Index payload", space(state.payload_bytes)],
                  ["Indexing time", (pub.duration_ms / 1000).toFixed(2) + " s"],
                  ["Index API usage", usd(usage.index?.cost)],
                ].map(([l, v]) => (
                  <div key={l}>
                    <dt>{l}</dt>
                    <dd>{v}</dd>
                  </div>
                ))}
              </dl>
            )}
            {state.state === "indexing" && (
              <div role="status" className="lx-progress">
                {state.done} of {state.total} distinct inputs covered
                <progress max={state.total || 1} value={state.done} />
              </div>
            )}
            {state.state === "failed" && (
              <small>
                {state.done} of {state.total} distinct inputs covered. Review a
                refresh to reuse completed vectors.
              </small>
            )}
            {Boolean(usage.index?.reserved || usage.query?.reserved) && (
              <p>
                Outstanding budget reservations ·{" "}
                {usd(
                  (usage.index?.reserved || 0) + (usage.query?.reserved || 0),
                )}
              </p>
            )}
            <div className="lx-actions">
              <button
                className={ready ? "lx-secondary" : "lx-primary"}
                disabled={locked}
                onClick={() => preview("index")}
              >
                <RefreshCw />
                {ready ? "Review refresh" : "Estimate index build"}
              </button>
              {(ready ||
                state.state === "failed" ||
                state.state === "interrupted") && (
                <button
                  className="lx-danger"
                  disabled={locked}
                  onClick={remove}
                >
                  Delete index
                </button>
              )}
            </div>
            {draft && (
              <details>
                <summary>Embedding configuration</summary>
                <p>
                  Stored vectors {space(state.vector_bytes)} · Repository
                  database {space(state.repository_db_bytes)}
                </p>
                <form
                  className="lx-formgrid"
                  onSubmit={(e) => {
                    e.preventDefault();
                    clear();
                    setState(null);
                    setConfiguration({
                      ...draft,
                      dimensions: Number(draft.dimensions),
                    });
                    poll((v) => v + 1);
                  }}
                >
                  <label>
                    Model
                    <select
                      disabled={locked}
                      aria-label="Embedding model"
                      value={draft.model}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          model: e.target.value,
                          dimensions: state.discrete_dimensions?.[e.target.value]
                            ? 1024
                            : state.models[e.target.value],
                        })
                      }
                    >
                      {Object.keys(state.models).map((m) => (
                        <option key={m}>{m}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Dimensions
                    {state.discrete_dimensions?.[draft.model] ? (
                      <select disabled={locked} value={draft.dimensions}
                        onChange={(e) => setDraft({ ...draft, dimensions: Number(e.target.value) })}>
                        {state.discrete_dimensions[draft.model].map((n) => <option key={n}>{n}</option>)}
                      </select>
                    ) : (<input
                      required
                      type="number"
                      disabled={locked}
                      min="1"
                      max={state.models[draft.model]}
                      value={draft.dimensions}
                      onChange={(e) =>
                        setDraft({ ...draft, dimensions: e.target.value })
                      }
                    />)}
                  </label>
                  <button
                    className="lx-secondary"
                    disabled={
                      locked ||
                      (draft.model === state.model &&
                        Number(draft.dimensions) === state.dimensions)
                    }
                  >
                    Open configuration
                  </button>
                </form>
              </details>
            )}
          </section>
          {ready && (
            <form
              className="lx-admin-card"
              onSubmit={(e) => {
                e.preventDefault();
                preview("query");
              }}
            >
              <h3>Search by meaning</h3>
              <label>
                Search query
                <input
                  required
                  disabled={locked}
                  maxLength={512}
                  placeholder="Where are expired sessions handled?"
                  value={query}
                  onChange={(e) => {
                    clear();
                    setQuery(e.target.value);
                  }}
                />
              </label>
              <div className="lx-formgrid">
                <label>
                  Results per method
                  <input
                    required
                    disabled={locked}
                    type="number"
                    min="1"
                    max="100"
                    value={k}
                    onChange={(e) => {
                      clear();
                      setK(e.target.value);
                    }}
                  />
                </label>
                <label>
                  Search methods
                  <select
                    disabled={locked}
                    value={compare ? "both" : "semantic"}
                    onChange={(e) => {
                      clear();
                      setCompare(e.target.value === "both");
                    }}
                  >
                    <option value="semantic">Semantic</option>
                    <option value="both" disabled={!lexicalReady}>
                      Lexical and semantic
                    </option>
                  </select>
                </label>
              </div>
              <div className="lx-actions">
                <button
                  disabled={locked || !query.trim()}
                  className="lx-primary"
                >
                  <Search />
                  Review search
                </button>
                <button
                  type="button"
                  disabled={
                    locked ||
                    !lexicalReady ||
                    !(
                      Number(k) >= 1 &&
                      Number(k) <= 100 &&
                      Number.isInteger(Number(k))
                    )
                  }
                  className="lx-secondary"
                  onClick={() => preview("evaluation")}
                >
                  Review benchmark comparison
                </button>
              </div>
            </form>
          )}
          {review && (
            <section className="lx-editor" aria-label="Embedding estimate">
              <h3>
                {
                  {
                    index: "Review embedding build",
                    query: "Review query embedding",
                    evaluation: "Review benchmark embeddings",
                  }[review.kind]
                }
              </h3>
              <p>
                {repository} · {sha.slice(0, 7)} ·{" "}
                {review.total.toLocaleString()}{" "}
                {review.kind === "index" ? "chunks" : "queries"} ·{" "}
                {review.cache_hits} cached inputs · {review.requests} planned
                requests
              </p>
              <p>
                {review.input_tokens.toLocaleString()} input tokens{review.provider === "voyage" && " (conservative estimate)"} ·{" "}
                {usd(review.estimated_cost)} estimated ·{" "}
                {usd(review.available_cost)} available
                {review.available_tokens !== null &&
                  " · " + review.available_tokens + " tokens available"}
              </p>
              {review.cache_misses > 0 && (
                <>
                  <small>
                    Up to {usd(review.max_cost)} including bounded retries,
                    subject to the remaining budget.
                  </small>
                  <label className="sem-consent">
                    <input
                      type="checkbox"
                      checked={consent}
                      disabled={locked}
                      onChange={(e) => setConsent(e.target.checked)}
                    />
                    <span>
                      {review.kind === "index"
                        ? "I authorize sending cleaned repository code, symbols, paths, language, descriptions and keywords"
                        : review.kind === "query"
                          ? "I authorize sending this search query"
                          : "I authorize sending the uncached saved benchmark queries for this snapshot"} to {review.provider === "voyage" ? "Voyage AI" : "OpenAI"}.
                    </span>
                  </label>
                </>
              )}
              {!review.fits && (
                <p role="alert">
                  The estimate exceeds this repository’s remaining budget.
                </p>
              )}
              <div className="lx-actions">
                <button
                  className="lx-primary"
                  disabled={
                    locked ||
                    !review.fits ||
                    (review.cache_misses > 0 && !consent)
                  }
                  onClick={execute}
                >
                  {
                    {
                      index: "Index snapshot",
                      query: "Run search",
                      evaluation: "Evaluate methods",
                    }[review.kind]
                  }
                  <ArrowRight />
                </button>
                <button
                  className="lx-secondary"
                  disabled={locked}
                  onClick={() => setReview(null)}
                >
                  Cancel
                </button>
              </div>
            </section>
          )}
          {busy && (
            <p role="status">
              {busy === "estimate" ? "Calculating locally…" : "Processing…"}
            </p>
          )}
          {result && (
            <>
              <p>
                Query embedding {result.semantic.embedding_ms.toFixed(1)} ms
                {result.semantic.cache_hit ? " (cached)" : ""} · vector search{" "}
                {result.semantic.vector_search_ms.toFixed(1)} ms ·{" "}
                {usd(result.semantic.query_cost)}
              </p>
              <Results response={result} open={open} />
            </>
          )}
          {metrics && (
            <section className="lx-metrics">
              <h3>
                {metrics.queries} benchmark queries · top {metrics.k}
              </h3>
              <div className="lx-table">
                <table>
                  <thead>
                    <tr>
                      {[
                        "Method",
                        "Precision@K",
                        "Recall@K",
                        "MRR",
                        "Mean latency",
                        "Query cost",
                        "Index cost",
                        "Storage",
                      ].map((x) => (
                        <th key={x}>{x}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(metrics.methods).map(([m, v]) => (
                      <tr key={m}>
                        <th>{m}</th>
                        <td>{v.precision.toFixed(3)}</td>
                        <td>{v.recall?.toFixed(3) ?? "—"}</td>
                        <td>{v.mrr.toFixed(3)}</td>
                        <td>{v.latency_ms.toFixed(1)} ms</td>
                        <td>{usd(v.query_cost)}</td>
                        <td>{usd(v.index_cost)}</td>
                        <td>{space(v.storage_bytes)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <small>
                Lexical uses enriched BM25 (D). Storage shows the lexical
                database and the semantic snapshot payload. Index cost is
                embedding API usage for this configuration.
              </small>
            </section>
          )}
        </>
      )}
    </div>
  );
}
