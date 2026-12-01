import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  BookMarked,
  Braces,
  ChevronRight,
  CircleAlert,
  Columns2,
  Database,
  FileCode2,
  GitCommitHorizontal,
  Layers3,
  Network,
  ListFilter,
  LoaderCircle,
  RefreshCw,
  Search,
  SlidersHorizontal,
  SquareCode,
  X,
} from "lucide-react";
import { Dialog } from "./KnowledgeInspector";
import { Results, SourceReader } from "./SearchResults";
import RelationalPlayground from "./RelationalPlayground";
import SemanticPlayground from "./SemanticPlayground";
import Benchmarks from "./LexicalBenchmarks";
import { corpora, fieldLabels, lexicalRequest as api } from "./lexicalApi";
import "./lexical.css";

const pages = [
  {
    id: "search",
    label: "Lexical search",
    icon: Search,
    title: "Search the repository",
    help: "Look up a symbol or search for words in the code and its AI summaries.",
  },
  {
    id: "semantic",
    label: "Semantic search",
    icon: Layers3,
    title: "Semantic search",
    help: "Find related code by meaning and compare it with lexical matches for the same query.",
  },
  {
    id: "relational",
    label: "Relational search",
    icon: Network,
    title: "Relational search",
    help: "Explore definitions, callers and dependencies in the selected snapshot.",
  },
  {
    id: "compare",
    label: "Compare",
    icon: Columns2,
    title: "Compare search methods",
    help: "Run one query against four versions of the index and compare their rankings.",
  },
  {
    id: "bench",
    label: "Benchmarks",
    icon: BookMarked,
    title: "Benchmarks",
    help: "Measure how well each search method finds the locations you label as relevant.",
  },
  {
    id: "index",
    label: "Index settings",
    icon: Database,
    title: "Index settings",
    help: "Manage the searchable copy of this repository snapshot.",
  },
];
const activeStates = ["building", "updating", "rebuilding", "deleting"];
const statusText = {
  ready: "Index ready",
  absent: "Index needed",
  building: "Building index",
  updating: "Refreshing index",
  rebuilding: "Rebuilding index",
  deleting: "Deleting index",
  failed: "Index operation failed",
  interrupted: "Index interrupted",
};
const experiments = ["A", "B", "C", "D"];
const corpusHelp = {
  A: "Source including comments",
  B: "Source with comments removed",
  C: "Descriptions and keywords",
  D: "Symbols, source and AI metadata",
};
const number = (n) => n.toLocaleString();
function Status({ state }) {
  return (
    <span className="lx-status" data-state={state?.state} role="status">
      <i />
      {statusText[state?.state] || "Checking index"}
    </span>
  );
}

function SearchOptions({ options, setOptions, config, state, compare, bench }) {
  const change = (key, value) => setOptions({ ...options, [key]: value });
  return (
    <details className="lx-options">
      <summary>
        <SlidersHorizontal size={15} />
        Search options
        <ChevronRight size={14} />
      </summary>
      <div className="lx-options-body">
        <div className="lx-formgrid">
          {!compare && !bench && (
            <label>
              Search method
              <select
                aria-label="Search method"
                value={config}
                onChange={(e) => change("config", e.target.value)}
              >
                {Object.entries(corpora).map(([k, n]) => (
                  <option key={k} value={k}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label>
            Tokenizer
            <select
              aria-label="Tokenizer"
              value={options.tokenizer}
              onChange={(e) => change("tokenizer", e.target.value)}
            >
              <option value="code">Code-aware</option>
              <option value="standard">Standard FTS5</option>
            </select>
          </label>
          <label>
            Result limit
            <input
              type="number"
              min="1"
              max="100"
              value={options.k}
              onChange={(e) =>
                change("k", e.target.value === "" ? "" : Number(e.target.value))
              }
            />
          </label>
        </div>
        {state?.weights && (
          <details>
            <summary>Field weights</summary>
            <div className="lx-formgrid">
              {Object.entries(options.weights || state.weights)
                .filter(([f]) =>
                  compare || bench
                    ? f !== "path"
                    : state.fields[config]?.includes(f),
                )
                .map(([f, w]) => (
                  <label key={f}>
                    {fieldLabels[f]}
                    <input
                      type="number"
                      min="0"
                      max="100"
                      step="any"
                      value={w}
                      onChange={(e) =>
                        change("weights", {
                          ...(options.weights || state.weights),
                          [f]: Number(e.target.value),
                        })
                      }
                    />
                  </label>
                ))}
            </div>
          </details>
        )}
      </div>
    </details>
  );
}

function IndexSettings({ state, maintain, busy, scope, apply }) {
  const [draft, setDraft] = useState(scope);
  const pub = state?.publication;
  return (
    <div className="lx-admin">
      <section className="lx-admin-card">
        <div className="lx-row">
          <h3>Snapshot index</h3>
          <Status state={state} />
        </div>
        {pub && (
          <dl className="lx-stats">
            {[
              ["Indexed chunks", number(pub.chunks)],
              ["With AI summaries", number(pub.corpus_counts.C)],
              ["Disk usage", (pub.size_bytes / 1048576).toFixed(2) + " MiB"],
              [
                "Last index operation",
                (pub.duration_ms / 1000).toFixed(2) + " s",
              ],
            ].map(([label, v]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{v}</dd>
              </div>
            ))}
          </dl>
        )}
        <div className="lx-actions">
          {(pub ? ["refresh", "rebuild", "delete"] : ["build"]).map((a) => (
            <button
              key={a}
              className={
                a === "delete"
                  ? "lx-danger"
                  : a === "rebuild"
                    ? "lx-secondary"
                    : "lx-primary"
              }
              disabled={busy || !state}
              onClick={() => maintain(a)}
            >
              {a === "refresh" && <RefreshCw />}
              {a[0].toUpperCase() + a.slice(1)} index
            </button>
          ))}
        </div>
      </section>
      <form
        className="lx-admin-card"
        onSubmit={(e) => {
          e.preventDefault();
          apply(draft);
        }}
      >
        <h3>Snapshot and enrichment</h3>
        <label>
          Commit SHA
          <input
            required
            pattern="[0-9a-f]{40}|[0-9a-f]{64}"
            value={draft.sha}
            onChange={(e) => setDraft({ ...draft, sha: e.target.value.trim() })}
          />
        </label>
        <div className="lx-formgrid">
          {[
            ["mode", "Enrichment requests", ["grouped", "individual"]],
            ["context", "Enrichment context", ["additional", "minimal"]],
          ].map(([k, label, values]) => (
            <label key={k}>
              {label}
              <select
                aria-label={label}
                value={draft[k]}
                onChange={(e) => setDraft({ ...draft, [k]: e.target.value })}
              >
                {values.map((v) => (
                  <option key={v}>{v}</option>
                ))}
              </select>
            </label>
          ))}
        </div>
        <button
          className="lx-secondary"
          disabled={Object.keys(scope).every((k) => scope[k] === draft[k])}
        >
          Open snapshot
          <ArrowRight />
        </button>
      </form>
    </div>
  );
}
function Workspace({ repo, scope, apply, close }) {
  const url =
    "/api/repositories/" + repo.id + "/lexical?" + new URLSearchParams(scope);
  const [state, setState] = useState(null),
    [refresh, setRefresh] = useState(0),
    [page, setPage] = useState("search");
  const [statusError, setStatusError] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState("");
  const [query, setQuery] = useState(""),
    [options, setOptions] = useState({
      config: "D",
      k: 10,
      tokenizer: "code",
      weights: null,
      exact: false,
    });
  const [response, setResponse] = useState(null),
    [hit, setHit] = useState(null),
    [seed, setSeed] = useState(null);
  const request = useRef(null),
    input = useRef(null);
  const clearSeed = useCallback(() => setSeed(null), []);
  const pub = state?.publication,
    active = activeStates.includes(state?.state);
  const current = pages.find((p) => p.id === page),
    compare = page === "compare",
    bench = page === "bench";
  useEffect(() => {
    const ctl = new AbortController();
    let timer;
    async function poll() {
      try {
        const data = await api(url, null, ctl.signal);
        if (!ctl.signal.aborted) {
          setState(data);
          setStatusError("");
          if (activeStates.includes(data.state)) timer = setTimeout(poll, 700);
        }
      } catch (e) {
        if (!ctl.signal.aborted) setStatusError(e.message);
      }
    }
    poll();
    return () => {
      ctl.abort();
      clearTimeout(timer);
    };
  }, [url, refresh]);
  useEffect(() => () => request.current?.abort(), []);
  function cancelSearch() {
    request.current?.abort();
    if (busy === "search") setBusy("");
    setResponse(null);
    setError("");
  }
  function configure(next) {
    cancelSearch();
    setOptions(next);
  }
  async function maintain(action) {
    if (
      action === "delete" &&
      !window.confirm(
        "Delete the search index for this snapshot? Your benchmark labels are kept.",
      )
    )
      return;
    setBusy(action);
    setError("");
    try {
      await api(url, { action });
      setResponse(null);
      setState((s) => ({
        ...s,
        state: {
          build: "building",
          rebuild: "rebuilding",
          delete: "deleting",
          refresh: "updating",
        }[action],
        processed: 0,
        total: 0,
      }));
      setRefresh((v) => v + 1);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }
  async function run(text = query, destination = page) {
    const value = text.trim();
    if (!value || !pub) return;
    cancelSearch();
    if (!Number.isInteger(options.k) || options.k < 1 || options.k > 100) {
      setError("Choose a result limit between 1 and 100 in Search options.");
      return;
    }
    const ctl = new AbortController();
    request.current = ctl;
    setBusy("search");
    try {
      const data = await api(
        url,
        {
          action: "search",
          query: value,
          configurations:
            destination === "compare" ? experiments : [options.config],
          tokenizer: options.tokenizer,
          k: options.k,
          weights: options.weights,
          exact: options.exact,
        },
        ctl.signal,
      );
      if (!ctl.signal.aborted) setResponse({ runs: data.runs, query: value });
    } catch (e) {
      if (!ctl.signal.aborted) setError(e.message);
    } finally {
      if (!ctl.signal.aborted) setBusy("");
    }
  }
  function navigate(id) {
    if (page === id) return;
    const rerun =
      response &&
      query.trim() === response.query &&
      ["compare", "search"].includes(id);
    cancelSearch();
    setPage(id);
    if (rerun) run(query, id);
  }
  function labelHit() {
    setSeed({
      query: hit.searchQuery || response.query,
      target: {
        path: hit.path,
        symbol: hit.symbol || "",
        start_line: hit.start_line,
        end_line: hit.end_line,
      },
    });
    setHit(null);
    navigate("bench");
  }
  const settings = (
    <SearchOptions
      options={options}
      setOptions={configure}
      config={options.config}
      compare={compare}
      bench={bench}
      state={state}
    />
  );
  return (
    <div className="lx">
      <header className="lx-bar">
        <div className="lx-mark">
          <Layers3 size={20} />
        </div>
        <strong>Retrieval playground</strong>
        <span className="lx-barline" />
        <span className="lx-reponame">{repo.name}</span>
        <code title={scope.sha}>
          <GitCommitHorizontal size={15} />
          {scope.sha.slice(0, 7)}
        </code>
        <button
          className="lx-icon lx-close"
          aria-label="Close retrieval playground"
          onClick={close}
        >
          <X />
        </button>
      </header>
      <div className="lx-layout">
        <nav aria-label="Playground navigation" className="lx-nav">
          {pages.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              className={id === "index" ? "lx-admin-nav" : ""}
              aria-current={id === page ? "page" : undefined}
              onClick={() => navigate(id)}
            >
              <Icon />
              {label}
            </button>
          ))}
          {page !== "semantic" && page !== "relational" && (
            <div className="lx-navstatus">
              <Status state={state} />
            </div>
          )}
        </nav>
        <section className="lx-content">
          {page !== "relational" && (
            <>
              <div className="lx-heading">
                <h2>{current.title}</h2>
                <p>{current.help}</p>
              </div>
              {statusError && (
                <p role="alert" className="lx-error">
                  {statusError}{" "}
                  <button
                    className="lx-link"
                    onClick={() => setRefresh((v) => v + 1)}
                  >
                    Retry
                  </button>
                </p>
              )}
              {error && (
                <p role="alert" className="lx-error">
                  {error}
                </p>
              )}
              {state?.error && (
                <p role="alert" className="lx-error">
                  <CircleAlert size={16} />
                  {state.error}
                </p>
              )}
              {active && (
                <div className="lx-progress" role="status">
                  <span>
                    {statusText[state.state]}
                    {state.total > 0 &&
                      " · " +
                        number(state.processed) +
                        " / " +
                        number(state.total)}
                  </span>
                  <progress
                    max={state.total || 1}
                    value={state.total ? state.processed : undefined}
                  />
                </div>
              )}
            </>
          )}
          {page === "relational" ? (
            <RelationalPlayground key={url} url={url} />
          ) : page === "semantic" ? (
            <SemanticPlayground
              url={url}
              repository={repo.name}
              sha={scope.sha}
              open={setHit}
              lexicalReady={Boolean(pub)}
            />
          ) : page === "index" ? (
            <IndexSettings
              state={state}
              maintain={maintain}
              busy={Boolean(busy) || active}
              scope={scope}
              apply={apply}
            />
          ) : bench ? (
            <Benchmarks
              url={url}
              ready={Boolean(pub)}
              options={{
                k: options.k,
                tokenizer: options.tokenizer,
                weights: options.weights,
              }}
              seed={seed}
              onSeedUsed={clearSeed}
              settings={settings}
            />
          ) : !pub ? (
            <div className="lx-empty">
              <Database />
              <h3>
                {!state
                  ? "Checking the snapshot…"
                  : active
                    ? "Preparing search"
                    : "Build the search index"}
              </h3>
              <p>
                {!state
                  ? "Loading index status."
                  : active
                    ? "You can search as soon as indexing finishes."
                    : "Index this snapshot’s existing code chunks to search and compare results."}
              </p>
              {state && !active && (
                <button
                  className="lx-primary"
                  disabled={Boolean(busy)}
                  onClick={() => maintain("build")}
                >
                  Build index
                  <ArrowRight />
                </button>
              )}
            </div>
          ) : (
            <>
              <form
                className="lx-composer"
                onSubmit={(e) => {
                  e.preventDefault();
                  run();
                }}
              >
                <div className="lx-query">
                  <Search aria-hidden="true" />
                  <input
                    autoComplete="off"
                    ref={input}
                    aria-label="Search this snapshot"
                    placeholder={
                      options.exact
                        ? "Enter an exact identifier…"
                        : "Search code or summaries…"
                    }
                    maxLength={512}
                    value={query}
                    onChange={(e) => {
                      cancelSearch();
                      setQuery(e.target.value);
                    }}
                  />
                  <button
                    className="lx-primary"
                    disabled={!query.trim() || busy === "search"}
                  >
                    {busy === "search" ? (
                      <LoaderCircle className="lx-spin" />
                    ) : compare ? (
                      "Compare"
                    ) : (
                      "Search"
                    )}
                    {busy !== "search" && <ArrowRight />}
                  </button>
                </div>
                <div className="lx-mode">
                  <div role="group" aria-label="Query matching">
                    {[
                      [false, "Keywords", ListFilter],
                      [true, "Exact identifier", Braces],
                    ].map(([exact, label, Icon]) => (
                      <button
                        key={label}
                        type="button"
                        aria-pressed={options.exact === exact}
                        onClick={() => {
                          configure({ ...options, exact });
                          input.current?.focus();
                        }}
                      >
                        <Icon />
                        {label}
                      </button>
                    ))}
                  </div>
                  <span>
                    {compare ? "4 search methods" : corpora[options.config]}
                  </span>
                </div>
              </form>
              {settings}
              {busy === "search" ? (
                <div className="lx-empty" role="status">
                  <LoaderCircle className="lx-spin" />
                  <h3>
                    {compare
                      ? "Comparing rankings…"
                      : "Searching this snapshot…"}
                  </h3>
                </div>
              ) : response ? (
                <Results response={response} open={setHit} />
              ) : (
                <>
                  <div className="lx-section-head">
                    <h3>
                      {compare
                        ? "Methods in this comparison"
                        : "Explore this snapshot"}
                    </h3>
                    {!compare && (
                      <span>{number(pub.chunks)} indexed chunks</span>
                    )}
                  </div>
                  {compare ? (
                    <div className="lx-methods">
                      {experiments.map((c) => (
                        <div key={c}>
                          <b className={"lx-letter lx-" + c}>{c}</b>
                          <span>
                            <strong>{corpora[c]}</strong>
                            <small>{corpusHelp[c]}</small>
                          </span>
                        </div>
                      ))}
                    </div>
                  ) : pub.examples?.length ? (
                    <>
                      <p className="lx-caption">
                        Choose a symbol to search for it.
                      </p>
                      <div className="lx-list">
                        {pub.examples.map((item) => (
                          <button
                            className="lx-example"
                            key={item.path}
                            onClick={() => {
                              setQuery(item.symbol);
                              run(item.symbol);
                            }}
                          >
                            <span className="lx-symbol">
                              <SquareCode />
                            </span>
                            <span>
                              <strong>{item.symbol}</strong>
                              <small>{item.path}</small>
                            </span>
                            <ArrowUpRight className="lx-tail" />
                          </button>
                        ))}
                      </div>
                    </>
                  ) : (
                    <div className="lx-empty">
                      <FileCode2 />
                      <h3>
                        {pub.chunks
                          ? "Search by name or behavior"
                          : "No searchable chunks yet"}
                      </h3>
                      <p>
                        {pub.chunks
                          ? "Enter a function name or words you expect in the code."
                          : "Build the structural knowledge base, then refresh this index."}
                      </p>
                    </div>
                  )}
                </>
              )}
            </>
          )}
        </section>
      </div>
      {hit && (
        <SourceReader hit={hit} close={() => setHit(null)} label={labelHit} />
      )}
    </div>
  );
}
export default function LexicalPlayground({ repo, sha }) {
  const [open, setOpen] = useState(false),
    [scope, setScope] = useState({
      sha,
      mode: "grouped",
      context: "additional",
    });
  return (
    <>
      <button className="btn" onClick={() => setOpen(true)}>
        <Search size={15} />
        Retrieval playground
      </button>
      {open && (
        <Dialog name="Retrieval playground" close={() => setOpen(false)}>
          <Workspace
            key={JSON.stringify(scope)}
            repo={repo}
            scope={scope}
            apply={setScope}
            close={() => setOpen(false)}
          />
        </Dialog>
      )}
    </>
  );
}
