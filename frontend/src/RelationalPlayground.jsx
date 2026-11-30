import React, { useEffect, useState } from "react";
import {
  ArrowLeft,
  ArrowUpRight,
  Braces,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  Code2,
  Database,
  FileCode2,
  GitFork,
  List,
  Network,
  SlidersHorizontal,
} from "lucide-react";
import { lexicalRequest as api } from "./lexicalApi";
import Judgments from "./RelationalJudgments";
import RelationalMap, { RelationshipPath, verbs } from "./RelationalMap";
import RelationalSearch from "./RelationalSearch";
import RelationalIndex from "./RelationalIndex";
import "./relational.css";
const operations = {
  get_callees: "Calls made",
  get_callers: "Called by",
  nested: "Nested symbols",
  find_references: "References to symbol",
  get_imports: "Imports",
  get_importers: "Imported by",
  get_dependencies: "Depends on",
  get_dependents: "Used by",
  get_related_context: "Custom relationships",
};
const types = Object.keys(verbs);
const statuses = [
  "resolved",
  "inferred",
  "ambiguous",
  "external",
  "unresolved",
];
const stateNames = {
  ready: "Index ready",
  indexing: "Index updating",
  failed: "Index failed",
  absent: "No index",
  interrupted: "Index interrupted",
};
export default function RelationalPlayground({ url }) {
  const endpoint = url.replace("/lexical?", "/relational?");
  const [state, setState] = useState(null),
    [reload, setReload] = useState(0),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [tab, setTab] = useState("explore");
  const [starts, setStarts] = useState(null),
    [view, setView] = useState("map"),
    [filtersOpen, setFiltersOpen] = useState(false),
    [selected, setSelected] = useState(null),
    [history, setHistory] = useState([]);
  const [op, setOp] = useState("get_callees"),
    [direction, setDirection] = useState("both"),
    [depth, setDepth] = useState(1),
    [maxNodes, setMaxNodes] = useState(25),
    [maxEdges, setMaxEdges] = useState(50),
    [filter, setFilter] = useState("all"),
    [rels, setRels] = useState(types);
  const [data, setData] = useState(null),
    [definition, setDefinition] = useState(null),
    [chunk, setChunk] = useState(null),
    [site, setSite] = useState(null);
  const pub = state?.publication,
    active = state?.state === "indexing",
    generation = pub?.updated_at;
  useEffect(() => {
    const ctl = new AbortController();
    let timer;
    async function poll() {
      try {
        const d = await api(endpoint, null, ctl.signal);
        if (ctl.signal.aborted) return;
        setState(d);
        if (d.state === "indexing") timer = setTimeout(poll, 650);
      } catch (e) {
        if (!ctl.signal.aborted) setError(e.message);
      }
    }
    poll();
    return () => {
      ctl.abort();
      clearTimeout(timer);
    };
  }, [endpoint, reload]);
  useEffect(() => {
    if (!generation) return;
    const ctl = new AbortController();
    setStarts(null);
    api(
      endpoint,
      { action: "query", operation: "starting_symbols", limit: 6 },
      ctl.signal,
    )
      .then((d) => {
        if (!ctl.signal.aborted) {
          setStarts(d.nodes);
          setSelected((current) => current || d.nodes[0] || null);
        }
      })
      .catch((e) => {
        if (!ctl.signal.aborted) setError(e.message);
      });
    return () => ctl.abort();
  }, [endpoint, generation, reload]);
  useEffect(() => {
    setData(null);
    if (!selected || !generation) return;
    const ctl = new AbortController();
    api(
      endpoint,
      {
        action: "query",
        operation: op === "nested" ? "get_related_context" : op,
        ...(op === "nested"
          ? { types: ["DEFINES"], direction: "outgoing" }
          : {}),
        symbol_id: selected.id,
        depth,
        max_nodes: maxNodes,
        max_edges: maxEdges,
        ...(filter === "all" ? {} : { statuses: [filter] }),
        ...(op === "get_related_context" ? { types: rels, direction } : {}),
      },
      ctl.signal,
    )
      .then(setData)
      .catch((e) => {
        if (!ctl.signal.aborted) setError(e.message);
      });
    return () => ctl.abort();
  }, [
    endpoint,
    selected,
    op,
    depth,
    maxNodes,
    maxEdges,
    filter,
    rels,
    direction,
    generation,
    reload,
  ]);
  useEffect(() => {
    setDefinition(null);
    setChunk(null);
    if (!selected || !generation || view !== "source") return;
    const ctl = new AbortController();
    api(
      endpoint,
      { action: "query", operation: "get_definition", symbol_id: selected.id },
      ctl.signal,
    )
      .then((d) => setDefinition(d.definition))
      .catch((e) => {
        if (!ctl.signal.aborted) setError(e.message);
      });
    return () => ctl.abort();
  }, [endpoint, selected, generation, view, reload]);
  const [evidenceId, setEvidenceId] = useState(""),
    [evidence, setEvidence] = useState(null);
  useEffect(() => {
    setEvidence(null);
    if (!data?.matches.some((m) => m.edge.id === evidenceId)) return;
    const c = new AbortController();
    api(
      endpoint,
      { action: "query", operation: "get_evidence", edge_id: evidenceId },
      c.signal,
    )
      .then(setEvidence)
      .catch((e) => {
        if (!c.signal.aborted) setError(e.message);
      });
    return () => c.abort();
  }, [endpoint, data, evidenceId, reload]);
  const [chunkId, setChunkId] = useState("");
  useEffect(() => {
    setChunk(null);
    if (!chunkId || !selected?.chunk_ids.includes(chunkId)) return;
    const ctl = new AbortController();
    api(
      endpoint,
      { action: "query", operation: "get_chunk", chunk_id: chunkId },
      ctl.signal,
    )
      .then((d) => setChunk(d.chunk))
      .catch((e) => {
        if (!ctl.signal.aborted) setError(e.message);
      });
    return () => ctl.abort();
  }, [endpoint, chunkId, selected]);
  function select(n) {
    setView("map");
    setEvidenceId("");
    if (n.id === selected?.id) return;
    if (selected) setHistory([...history, selected]);
    setSelected(n);
    setChunkId("");
    setSite(null);
    setTab("explore");
  }
  async function maintain(action) {
    if (
      action === "delete" &&
      !window.confirm(
        "Delete this snapshot’s graph index? Saved judgments are kept.",
      )
    )
      return;
    setBusy(true);
    setError("");
    try {
      await api(endpoint, { action });
      setState((s) => ({ ...s, state: "indexing", done: 0, total: 0 }));
      setSelected(null);
      setEvidenceId("");
      setChunkId("");
      setView("map");
      if (action === "delete") setTab("explore");
      setSite(null);
      setHistory([]);
      setReload((v) => v + 1);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const all = new Map(
    [...(data?.nodes || []), ...(selected ? [selected] : [])].map((n) => [
      n.id,
      n,
    ]),
  );
  function judge(edge) {
    const src = all.get(edge.src);
    if (!src) return;
    setSite({
      ...edge,
      source: {
        path: src.path,
        qualified: src.qualified,
        start_line: src.start_line,
      },
    });
    setTab("judgments");
  }
  const [limit, setLimit] = useState(5);
  useEffect(() => {
    setLimit(5);
    setEvidenceId("");
  }, [op, filter, depth, maxNodes, maxEdges, direction, rels, selected]);
  function inspect(edge) {
    setView("list");
    setEvidenceId(edge.id);
    setLimit((v) =>
      Math.max(
        v,
        (data?.matches.findIndex((m) => m.edge.id === edge.id) ?? -1) + 1,
      ),
    );
  }
  function changeOperation(value) {
    setOp(value);
    if (value === "get_related_context") setFiltersOpen(true);
  }
  const source = chunkId ? chunk : definition,
    meta = chunkId ? chunk : definition?.chunk;
  const filterCount =
    (maxNodes !== 25 ? 1 : 0) +
    (maxEdges !== 50 ? 1 : 0) +
    (filter !== "all" ? 1 : 0) +
    (op === "get_related_context" &&
    (direction !== "both" || rels.length !== types.length)
      ? 1
      : 0);
  function clearFilters() {
    setFilter("all");
    setMaxNodes(25);
    setMaxEdges(50);
    setDirection("both");
    setRels(types);
  }
  const linked = data?.matches.length || 0;
  const limited = Boolean(data?.traversal?.limited_by.length);
  const emptyTitle = limited
    ? "The current limits leave no connections to display"
    : filterCount
      ? "No connections match these filters"
      : {
          get_callees: "No calls indexed directly inside this symbol",
          get_callers: "No callers found in this snapshot",
          nested: "No symbols defined inside this one",
          get_imports: "No imports recorded on this symbol",
          get_importers: "No importers found in this snapshot",
        }[op] || "No matching connections in this snapshot";
  return (
    <div className="rg-workspace">
      <header className="rg-page-title">
        <div>
          <h2>Code relationships</h2>
          <p>
            Follow calls, dependencies, and definitions across this snapshot.
          </p>
        </div>
        <span className="rg-state" data-state={state?.state}>
          <i />
          {stateNames[state?.state] || "Loading index"}
        </span>
      </header>
      {error && (
        <div className="lx-error" role="alert">
          {error}
          <button
            className="lx-link"
            onClick={() => {
              setError("");
              setReload((x) => x + 1);
            }}
          >
            Retry
          </button>
        </div>
      )}
      {state?.error && (
        <p className="lx-error" role="alert">
          {state.error}
        </p>
      )}
      {active && (
        <div className="lx-progress" role="status">
          Updating the graph
          {state.total > 0
            ? " · " + state.done + " / " + state.total + " files"
            : ""}
          <progress
            max={state.total || 1}
            value={state.total ? state.done : undefined}
          />
        </div>
      )}
      {!pub ? (
        <section className="rg-onboard">
          <div className="rg-onboard-icon">
            <Network />
          </div>
          <h3>
            {!state
              ? "Loading snapshot…"
              : active
                ? "Building your code graph"
                : "Explore how this code connects"}
          </h3>
          {state && !active && (
            <>
              <p>
                Build a local graph from this snapshot’s indexed Python and
                JavaScript files.
              </p>
              <button
                className="lx-primary"
                disabled={busy}
                onClick={() => maintain("build")}
              >
                <GitFork />
                Build graph
              </button>
            </>
          )}
        </section>
      ) : (
        <>
          <nav className="rg-tabs" aria-label="Relational tools">
            {[
              ["explore", "Explorer", GitFork],
              ["judgments", "Evaluation", CheckCheck],
              ["index", "Index details", Database],
            ].map(([key, label, Icon]) => (
              <button
                key={key}
                aria-current={tab === key ? "page" : undefined}
                onClick={() => {
                  if (key === "judgments" && tab !== key) setSite(null);
                  setTab(key);
                }}
              >
                <Icon />
                {label}
              </button>
            ))}
          </nav>
          {tab === "index" ? (
            <RelationalIndex
              state={state}
              busy={busy || active}
              maintain={maintain}
            />
          ) : tab === "judgments" ? (
            <Judgments url={endpoint} selected={selected} site={site} />
          ) : (
            <section className="rg-explore">
              <RelationalSearch
                endpoint={endpoint}
                starts={starts || []}
                select={select}
              />
              {!selected ? (
                <div className="rg-blank" role="status">
                  {starts === null
                    ? "Finding a starting symbol…"
                    : "This snapshot contains no indexed symbols."}
                </div>
              ) : (
                <article className="rg-board">
                  <header className="rg-symbol-head">
                    <span className="rg-sym-icon">
                      <Braces />
                    </span>
                    <div>
                      <div className="rg-kicker">{selected.kind}</div>
                      <h3>{selected.qualified}</h3>
                      <p>
                        <FileCode2 size={13} />
                        {selected.path} · L{selected.start_line}–
                        {selected.end_line}
                      </p>
                    </div>
                    {history.length > 0 && (
                      <button
                        className="rg-back"
                        aria-label="Back to previous symbol"
                        title="Back to previous symbol"
                        onClick={() => {
                          setSelected(history.at(-1));
                          setHistory(history.slice(0, -1));
                          setSite(null);
                          setChunkId("");
                          setView("map");
                        }}
                      >
                        <ArrowLeft />
                        Back
                      </button>
                    )}
                  </header>
                  <div className="rg-toolbar">
                    <div className="rg-views" aria-label="Symbol view">
                      {[
                        ["map", "Map", Network],
                        ["list", "List", List],
                        ["source", "Source", Code2],
                      ].map(([k, label, Icon]) => (
                        <button
                          key={k}
                          aria-pressed={view === k}
                          onClick={() => setView(k)}
                        >
                          <Icon />
                          {label}
                        </button>
                      ))}
                    </div>
                    {view !== "source" && (
                      <div className="rg-controls">
                        <select
                          aria-label="Relationships"
                          value={op}
                          onChange={(e) => changeOperation(e.target.value)}
                        >
                          {Object.entries(operations).map(([k, label]) => (
                            <option key={k} value={k}>
                              {label}
                            </option>
                          ))}
                        </select>
                        <select
                          aria-label="Traversal depth"
                          title="Maximum traversal depth"
                          value={depth}
                          onChange={(e) => setDepth(Number(e.target.value))}
                        >
                          {[1, 2, 3, 4, 5].map((n) => (
                            <option key={n} value={n}>
                              {n === 1 ? "1 hop" : "Up to " + n + " hops"}
                            </option>
                          ))}
                        </select>
                        <button
                          aria-expanded={filtersOpen}
                          aria-label="Filters"
                          className="rg-filter-button"
                          onClick={() => setFiltersOpen((v) => !v)}
                        >
                          <SlidersHorizontal />
                          {filterCount > 0 ? (
                            <b>{filterCount}</b>
                          ) : (
                            <span>Filters</span>
                          )}
                        </button>
                      </div>
                    )}
                  </div>
                  {view !== "source" && filtersOpen && (
                    <section className="rg-filters" aria-label="Graph filters">
                      <div className="lx-formgrid">
                        <label>
                          Node limit
                          <select
                            aria-label="Node limit"
                            value={maxNodes}
                            onChange={(e) =>
                              setMaxNodes(Number(e.target.value))
                            }
                          >
                            {[1, 5, 10, 25, 50, 101].map((n) => (
                              <option key={n}>{n}</option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Edge limit
                          <select
                            aria-label="Edge limit"
                            value={maxEdges}
                            onChange={(e) =>
                              setMaxEdges(Number(e.target.value))
                            }
                          >
                            {[1, 5, 10, 25, 50, 100].map((n) => (
                              <option key={n}>{n}</option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Resolution
                          <select
                            aria-label="Resolution"
                            value={filter}
                            onChange={(e) => setFilter(e.target.value)}
                          >
                            <option value="all">All statuses</option>
                            {statuses.map((s) => (
                              <option key={s} value={s}>
                                {s}
                              </option>
                            ))}
                          </select>
                        </label>
                        {op === "get_related_context" && (
                          <label>
                            Direction
                            <select
                              value={direction}
                              onChange={(e) => setDirection(e.target.value)}
                            >
                              {["both", "incoming", "outgoing"].map((s) => (
                                <option key={s}>{s}</option>
                              ))}
                            </select>
                          </label>
                        )}
                      </div>
                      {op === "get_related_context" && (
                        <div className="rg-type-filters">
                          {types.map((t) => (
                            <button
                              key={t}
                              aria-pressed={rels.includes(t)}
                              disabled={rels.length === 1 && rels[0] === t}
                              onClick={() =>
                                setRels(
                                  rels.includes(t)
                                    ? rels.filter((s) => s !== t)
                                    : [...rels, t],
                                )
                              }
                            >
                              {verbs[t]}
                            </button>
                          ))}
                        </div>
                      )}
                    </section>
                  )}
                  {view !== "source" &&
                    data?.traversal?.limited_by.length > 0 && (
                      <div className="rg-limit-note" role="status">
                        Results limited by{" "}
                        {data.traversal.limited_by
                          .map((k) =>
                            k === "nodes"
                              ? maxNodes + (maxNodes === 1 ? " node" : " nodes")
                              : maxEdges +
                                (maxEdges === 1 ? " edge" : " edges"),
                          )
                          .join(" and ")}
                        .
                        <button
                          className="lx-link"
                          onClick={() => setFiltersOpen(true)}
                        >
                          Adjust limits
                        </button>
                      </div>
                    )}
                  {view === "source" ? (
                    <section className="rg-source">
                      {definition && (
                        <label>
                          Source view
                          <select
                            value={chunkId}
                            onChange={(e) => setChunkId(e.target.value)}
                          >
                            <option value="">Symbol definition</option>
                            {definition.chunk_ids.map((id, i) => (
                              <option key={id} value={id}>
                                Structural chunk {i + 1}
                              </option>
                            ))}
                          </select>
                        </label>
                      )}
                      {source ? (
                        <>
                          <div className="lx-code">
                            <pre tabIndex={0}>{source.original}</pre>
                          </div>
                          {source.truncated && (
                            <small>
                              Preview limited to 16,000 bytes. Choose a chunk
                              for its complete source.
                            </small>
                          )}
                          {meta?.description && <p>{meta.description}</p>}
                          {!!meta?.keywords?.length && (
                            <small>{meta.keywords.join(" · ")}</small>
                          )}
                        </>
                      ) : (
                        <p role="status">Loading source…</p>
                      )}
                    </section>
                  ) : !data ? (
                    <div className="rg-blank" role="status">
                      Loading connections…
                    </div>
                  ) : !linked ? (
                    <section className="rg-blank">
                      <GitFork />
                      <h4>{emptyTitle}</h4>
                      <p>
                        {limited
                          ? "Increase the limits in Filters to include neighboring symbols."
                          : op === "get_callees" && !filterCount
                            ? "Calls inside a nested function belong to that function."
                            : "Try another relationship or inspect the original definition."}
                      </p>
                      <div className="lx-actions">
                        {filterCount > 0 && (
                          <button
                            className="lx-secondary"
                            onClick={clearFilters}
                          >
                            Clear filters
                          </button>
                        )}
                        {op !== "nested" && (
                          <button
                            className="lx-secondary"
                            onClick={() => {
                              clearFilters();
                              changeOperation("nested");
                            }}
                          >
                            Show nested symbols
                          </button>
                        )}
                        {op !== "get_callers" && (
                          <button
                            className="lx-link"
                            onClick={() => {
                              clearFilters();
                              changeOperation("get_callers");
                            }}
                          >
                            Find callers
                          </button>
                        )}
                        <button
                          className="lx-link"
                          onClick={() => setView("source")}
                        >
                          View source
                        </button>
                      </div>
                    </section>
                  ) : view === "map" ? (
                    <>
                      <RelationalMap
                        data={data}
                        select={(n) =>
                          n.id === selected.id ? setView("source") : select(n)
                        }
                        inspect={inspect}
                      />
                      <footer className="rg-map-foot">
                        <span>
                          <i />
                          {data.traversal.node_count}{" "}
                          {data.traversal.node_count === 1 ? "node" : "nodes"}
                        </span>
                        <button onClick={() => setView("list")}>
                          See {linked}{" "}
                          {linked === 1 ? "connection" : "connections"}{" "}
                          <ArrowUpRight />
                        </button>
                      </footer>
                    </>
                  ) : (
                    <section className="rg-connections">
                      <div className="rg-list-head">
                        <h4>Connections</h4>
                        <small>
                          {linked} · {data.latency_ms.toFixed(1)} ms
                        </small>
                      </div>
                      {data.matches
                        .slice(0, limit)
                        .map(
                          ({ edge, node_id, distance, relationship_path }) => {
                            const n = all.get(node_id),
                              expanded = evidenceId === edge.id;
                            return (
                              <div className="rg-connection" key={edge.id}>
                                <button
                                  className="rg-edge-toggle"
                                  aria-expanded={expanded}
                                  onClick={() =>
                                    setEvidenceId(expanded ? "" : edge.id)
                                  }
                                >
                                  <span className="rg-edge-copy">
                                    <strong>
                                      {n?.qualified || edge.evidence}
                                    </strong>
                                    <small>
                                      {verbs[edge.type]} · {edge.path}:
                                      {edge.start_line}
                                      {distance === 1
                                        ? " · Direct · 1 hop"
                                        : " · Indirect · " + distance + " hops"}
                                    </small>
                                  </span>
                                  <span
                                    className="rg-resolution"
                                    data-status={edge.status}
                                  >
                                    {edge.status}
                                  </span>
                                  {expanded ? (
                                    <ChevronDown />
                                  ) : (
                                    <ChevronRight />
                                  )}
                                </button>
                                {expanded && (
                                  <div className="rg-evidence">
                                    <p>
                                      <b>{all.get(edge.src)?.qualified}</b>{" "}
                                      {verbs[edge.type]}{" "}
                                      <b>
                                        {all.get(edge.dst)?.qualified ||
                                          edge.evidence}
                                      </b>
                                    </p>
                                    {evidence?.edge.id === edge.id ? (
                                      <div className="lx-code">
                                        <pre tabIndex={0}>
                                          {evidence.original}
                                        </pre>
                                      </div>
                                    ) : (
                                      <small>Loading use site…</small>
                                    )}
                                    <RelationshipPath
                                      data={data}
                                      steps={relationship_path}
                                    />
                                    <div className="lx-actions">
                                      {n && n.id !== selected.id && (
                                        <button
                                          className="lx-link"
                                          onClick={() => select(n)}
                                        >
                                          Explore symbol <ArrowUpRight />
                                        </button>
                                      )}
                                      {!["DEFINES", "CONTAINS"].includes(
                                        edge.type,
                                      ) && (
                                        <button
                                          className="lx-link"
                                          onClick={() => judge(edge)}
                                        >
                                          Add evaluation case
                                        </button>
                                      )}
                                    </div>
                                  </div>
                                )}
                              </div>
                            );
                          },
                        )}
                      {linked > limit && (
                        <button
                          className="rg-show-more"
                          onClick={() => setLimit((n) => n + 10)}
                        >
                          Show more connections ({linked - limit})
                        </button>
                      )}
                    </section>
                  )}
                </article>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}
