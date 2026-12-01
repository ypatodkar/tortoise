import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  ArrowRight,
  BookOpen,
  Braces,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  Code2,
  FileCode2,
  GitBranch,
  GitCommitHorizontal,
  Layers,
  ListTree,
  LoaderCircle,
  RefreshCw,
  Search,
  Sparkles,
  Wallet,
  X,
} from "lucide-react";
import "./knowledge.css";

const number = (value) => Number(value).toLocaleString();
const tokenLimit = value => value == null ? "Unlimited tokens" : number(value) + " tokens";
const money = (value) =>
  "$" + Number(value).toFixed(value > 0 && value < 0.01 ? 4 : 2);
const working = (state) => ["indexing", "enriching"].includes(state);
const symbolName = (row) =>
  row.symbol === "<module>" ? "Module scope" : row.symbol;
const tabs = ["Source", "Cleaned", "Structure", "Summary"];

export function Dialog({ name, close, compact = false, children }) {
  const ref = useRef(null);
  useEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return createPortal(
    <dialog
      ref={ref}
      aria-label={name}
      className={"kb-dialog" + (compact ? " kb-confirm" : "")}
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      {children}
    </dialog>,
    document.body,
  );
}

const failureReasons = {
  insufficient_quota:
    "OpenAI reported insufficient quota. Check billing for the configured OpenAI project.",
  http_401: "OpenAI rejected the server’s API key.",
  http_403: "The provider denied access.",
  http_429: "OpenAI reported a rate or quota limit.",
  partial_output: "Only part of the request validated. Completed summaries were saved.",
  output_limit: "The response reached its output-token limit before completing the summary.",
  incomplete_output: "OpenAI returned an incomplete response.",
  invalid_output: "The model response did not match the required format.",
  unconfirmed: "The server could not confirm the provider response.",
};

function coverageMessage(s) {
  if (s.status === "enriching")
    return [
      "Generating summaries",
      "New summaries appear here as each chunk finishes.",
    ];
  if (s.status === "indexing")
    return [
      "Building local index",
      `${number(s.parsed + s.skipped + s.parse_failures)} of ${number(s.files)} files processed.`,
    ];
  if (s.status === "failed" || s.status === "interrupted")
    return [
      "Run stopped",
      "Completed work is saved. Review the run details before retrying.",
    ];
  if (s.status === "new")
    return [
      "Build the local index",
      "Parse the synced revision to browse its code and preview summary costs.",
    ];
  if (s.chunks === 0)
    return [
      "No chunks to summarize",
      "See index details for skipped files and parsing errors.",
    ];
  if (s.chunks === s.summaries)
    return ["Summaries complete", "Choose a chunk to read its summary."];
  if (s.oversized_chunks && !s.estimated_requests)
    return [
      "Remaining chunks exceed request limits",
      "Increase the group token limits on the server to summarize these chunks.",
    ];
  if (s.budget_block_reason)
    return [
      "More budget needed to start",
      s.budget_block_reason + (s.can_increase_budget
        ? " Use Increase repository budget below."
        : " A server administrator can increase this repository’s limit."),
    ];
  if (s.summary_failures)
    return [
      "Resume unfinished summaries",
      `${number(s.summaries)} saved · ${number(s.summary_failures)} failed · ${number(s.budget_deferred)} previously deferred by budget. ` +
        (failureReasons[s.last_failure] || "Review the remaining work to retry."),
    ];
  if (!s.provider_configured)
    return [
      "OpenAI key needed",
      "Set OPENAI_API_KEY in .env and restart Tortoise. You can browse source now.",
    ];
  if (s.summaries)
    return [
      "Partially summarized",
      "Generation can resume from the remaining chunks.",
    ];
  return [
    "No summaries yet",
    "Your code is indexed. Review the cost before generating summaries.",
  ];
}

function RunDetails({ s }) {
  return (
    <details className="kb-run-details">
      <summary>
        <Wallet size={14} /> Index details & usage <ChevronDown size={14} />
      </summary>
      <dl>
        {Object.entries({
          "Files parsed": `${number(s.parsed)} / ${number(s.files)}`,
          "Skipped files": number(s.skipped),
          "Parse failures": number(s.parse_failures),
          Model: s.model,
          "Experiment": s.enrichment_mode + " · " + s.context_mode,
          "Available budget": tokenLimit(s.available_tokens) + " / " + money(s.available_cost),
          "Planned requests": number(s.estimated_requests),
          "Chunks above request limits": number(s.oversized_chunks),
          "Remaining estimate": money(s.estimated_cost),
          "Paid tokens used": number(s.used_tokens),
          "Usage at configured rates": money(s.usage_cost),
          "Reserved tokens": number(s.reserved_tokens),
          "Reserved cost": money(s.reserved_cost),
          "Summary failures": number(s.summary_failures),
          "Deferred by budget": number(s.budget_deferred),
        }).map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

function Evaluation({ url }) {
  const [stats, setStats] = useState(null), [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const ctl = new AbortController();
    api(url + "&evaluation=1", { signal: ctl.signal })
      .then(setStats).catch(e => { if (!ctl.signal.aborted) setError(e.message); });
    return () => ctl.abort();
  }, [open, url]);
  const dist = d => d.count ? [d.min, d.median, d.p95, d.max].map(number).join(" / ") : "No samples";
  return <details className="kb-run-details" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>Evaluation for this experiment <ChevronDown size={14} /></summary>
    {error && <p role="alert">{error}</p>}
    {stats ? <dl>{Object.entries({
      "Coverage of parsed bytes": stats.coverage == null ? "No parsed bytes" : (100 * stats.coverage).toFixed(1) + "%",
      "Covered / parsed / tracked bytes": [stats.covered_bytes, stats.parsed_bytes, stats.tracked_bytes].map(number).join(" / "),
      "Chunk bytes · min / median / p95 / max": dist(stats.chunk_bytes),
      "Repeated bytes from overlapping ranges": number(stats.overlapping_bytes),
      "Chunks with duplicate source": number(stats.duplicate_chunks),
      "Description characters · min / median / p95 / max": dist(stats.description_chars),
      "Summary / source lexical tokens": stats.summary_source_ratio == null ? "No summarized source" : stats.summary_source_ratio.toFixed(3),
      "Cost per metered chunk attempt": stats.avg_cost_usd == null ? "No measured calls" : "$" + stats.avg_cost_usd.toFixed(6),
      "Request latency per attempted chunk": stats.avg_latency_ms == null ? "No measured calls" : stats.avg_latency_ms.toFixed(1) + " ms",
    }).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl> : open && !error && <p>Computing local statistics…</p>}
  </details>;
}

function BudgetForm({ s, save, busy }) {
  const [tokens, setTokens] = useState(s.token_budget), [cost, setCost] = useState(s.cost_budget);
  return <details className="kb-run-details"><summary>Increase repository budget <ChevronDown size={14} /></summary>
    <form className="kb-settings" onSubmit={e => {
      e.preventDefault();
      save("increase_budget", { token_budget: tokens === null ? null : Number(tokens), cost_budget: Number(cost) });
    }}>
      {tokens === null ? <p>Token limit removed</p> : <label>Total token limit <input type="number" required min={s.token_budget} step="1" value={tokens} onChange={e => setTokens(e.target.value)} /></label>}
      <label>Total USD limit <input type="number" required min={s.cost_budget} step="any" value={cost} onChange={e => setCost(e.target.value)} /></label>
      <button className="btn" disabled={busy || ((tokens === null || +tokens === s.token_budget) && +cost === s.cost_budget)}>Save limits</button>
    </form></details>;
}

function GenerateDialog({ repo, sha, s, close, submit, busy, error }) {
  const [consent, allow] = useState(false);
  const exceeds =
    s.estimated_cost + s.usage_cost + s.reserved_cost > s.cost_budget ||
    (s.token_budget != null && s.estimated_input + s.estimated_output + s.used_tokens + s.reserved_tokens > s.token_budget);
  return (
    <Dialog name="Review summary generation" compact close={close}>
      <div className="kb-modal-body">
        <Sparkles className="kb-accent" size={24} />
        <h2>{s.summaries ? "Resume summary generation?" : "Generate summaries?"}</h2>
        <p>
          Send {number(s.planned_chunks)} chunks to OpenAI using {s.model}.
          {s.summaries > 0 && `Your ${number(s.summaries)} saved summaries will be skipped. `}The estimate covers {number(s.estimated_requests)} requests before retries.
        </p>
        <dl className="kb-estimate">
          {Object.entries({
            "Estimated remaining cost": money(s.estimated_cost),
            "Available now": money(s.available_cost) + " / " + tokenLimit(s.available_tokens),
            "Repository limits":
              money(s.cost_budget) + " / " + tokenLimit(s.token_budget),
            "Estimated input": number(s.estimated_input) + " tokens",
            "Maximum output": number(s.estimated_output) + " tokens",
          }).map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
        {s.budget_block_reason && <p className="kb-warning" role="status">{s.budget_block_reason}</p>}
        {exceeds && !s.budget_block_reason && (
          <p className="kb-warning">
            <Wallet size={17} />
            The estimate exceeds your remaining budget. Tortoise will generate
            what fits and defer the rest.
          </p>
        )}
        {!s.budget_block_reason && <label className="kb-consent">
          <input
            type="checkbox"
            checked={consent}
            onChange={(e) => allow(e.target.checked)}
          />
          <span>
            I authorize sending original code, comments, and {s.context_mode === "additional" ? "repository metadata and referenced declarations" : "basic file and symbol context"}{" "}
            from <strong>{repo.name}</strong> at <code>{sha.slice(0, 7)}</code>{" "}
            to OpenAI for this paid run.
          </span>
        </label>}
        {error && (
          <p className="kb-warning" role="alert">
            {error}
          </p>
        )}
      </div>
      <footer>
        <button className="btn" disabled={busy} onClick={close}>
          Cancel
        </button>
        <button
          className="kb-primary"
          disabled={!consent || busy || Boolean(s.budget_block_reason)}
          onClick={submit}
        >
          <Sparkles size={15} />
          {busy ? "Starting…" : s.summaries ? "Resume generation" : "Generate summaries"}
        </button>
      </footer>
    </Dialog>
  );
}

function Summary({ chunk, s }) {
  const d = chunk.description;
  if (!d) {
    const status = chunk.summary_status,
      last = chunk.attempts?.[0]?.status;
    const titles = {
      failed: "Summary failed",
      budget: "Deferred by budget",
      running: "Generating this summary",
    };
    const message =
      status === "failed"
        ? failureReasons[last] ||
          "This request failed. Review your OpenAI configuration before retrying."
        : status === "budget"
          ? "This chunk exceeded the available repository allowance."
          : s.status === "enriching"
            ? "This view updates as generation progresses."
            : s.provider_configured
              ? "Use Review generation above to create summaries for this revision."
              : "Configure the server’s OpenAI key to enable generation.";
    return (
      <div className="kb-empty">
        <Sparkles size={23} />
        <h3>
          {titles[status] ||
            (s.status === "enriching"
              ? "Waiting for this chunk"
              : "No summary for this chunk")}
        </h3>
        <p>{message}</p>
      </div>
    );
  }
  return (
    <article className="kb-summary-text">
      <span className="kb-kicker">
        <Sparkles size={13} /> AI-generated summary
      </span>
      <p className="kb-lead">{d.description}</p>
      {!!d.keywords?.length && (
        <div className="kb-tags">
          {d.keywords.map((v, i) => (
            <span key={i}>{v}</span>
          ))}
        </div>
      )}
    </article>
  );
}

function Reader({ chunk, tab, selectTab, stats, loading }) {
  const source = chunk && (tab === "Cleaned" ? chunk.cleaned : chunk.original);
  return (
    <section className="kb-reader" aria-label="Selected chunk">
      {chunk ? (
        <>
          <div className="kb-reader-title">
            <div>
              <span className="kb-kind">
                <Braces size={13} />
                {chunk.kind} {chunk.part > 1 && "· part " + chunk.part}
              </span>
              <h3>{symbolName(chunk)}</h3>
              <p>{chunk.path}</p>
            </div>
            <code>
              L{chunk.start_line}–{chunk.end_line}
            </code>
          </div>
          <nav className="kb-views" aria-label="Chunk views">
            {tabs.map((t) => (
              <button
                key={t}
                aria-pressed={tab === t}
                onClick={() => selectTab(t)}
              >
                {t === "Summary" && <Sparkles size={13} />}
                {t}
              </button>
            ))}
          </nav>
          {tab === "Summary" ? (
            <Summary chunk={chunk} s={stats} />
          ) : tab === "Structure" ? (
            <div className="kb-structure">
              <h4>Syntax facts</h4>
              {chunk.facts?.length ? (
                <ul>
                  {chunk.facts.map((f, i) => (
                    <li key={i}>
                      <span>{f.kind}</span>
                      <code>{f.name || f.owner || "—"}</code>
                      <small>L{f.start_line}</small>
                    </li>
                  ))}
                </ul>
              ) : (
                <p>No syntax facts in this range.</p>
              )}
              <details>
                <summary>Chunk metadata</summary>
                <pre>
                  {JSON.stringify(
                    Object.fromEntries(
                      Object.entries(chunk).filter(
                        ([k]) =>
                          ![
                            "original",
                            "cleaned",
                            "facts",
                            "description",
                          ].includes(k),
                      ),
                    ),
                    null,
                    2,
                  )}
                </pre>
              </details>
            </div>
          ) : (
            <div className="kb-code">
              <div>
                <Code2 size={14} />
                {chunk.language}
                <span>
                  {tab === "Cleaned"
                    ? "Comment-free source"
                    : "Original source"}
                </span>
              </div>
              <pre aria-label={tab + " code"}>
                {source
                  .replace(/\r?\n$/, "")
                  .split("\n")
                  .map((line, i) => (
                    <span className="kb-code-row" key={i}>
                      <i aria-hidden="true">{chunk.start_line + i}</i>
                      <code>{line || " "}</code>
                    </span>
                  ))}
              </pre>
            </div>
          )}
        </>
      ) : (
        <div className="kb-empty">
          <FileCode2 size={25} />
          <h3>{loading ? "Opening chunk…" : "No chunk selected"}</h3>
        </div>
      )}
    </section>
  );
}

async function api(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || "Request failed. Try again.");
    error.code = data.code;
    throw error;
  }
  return data;
}

function Workspace({ repo, sha, branch, close }) {
  const [experiment, setExperiment] = useState(null);
  const params = new URLSearchParams({sha, ...(experiment || {})});
  const url = "/api/repositories/" + repo.id + "/knowledge?" + params;
  const [s, setStats] = useState(null),
    [offset, page] = useState(0),
    [query, search] = useState(""),
    [term, setTerm] = useState(""),
    [only, setOnly] = useState(false);
  const [id, select] = useState(""),
    [chunk, setChunk] = useState(null),
    [tab, selectTab] = useState("Source");
  const [review, setReview] = useState(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [actionError, setActionError] = useState(""),
    [detailError, setDetailError] = useState("");
  const [version, refresh] = useState(0);
  useEffect(() => {
    const t = setTimeout(() => {
      setTerm(query.trim());
      page(0);
    }, 180);
    return () => clearTimeout(t);
  }, [query]);
  useEffect(() => {
    const ctl = new AbortController();
    let timer;
    async function load() {
      try {
        const data = await api(
          url +
            "&" +
            new URLSearchParams({
              offset,
              q: term,
              summarized: only ? "1" : "0",
            }),
          { signal: ctl.signal },
        );
        if (ctl.signal.aborted) return;
        setStats(data);
        setError("");
        select((current) =>
          data.items.some((row) => row.id === current)
            ? current
            : data.items[0]?.id || "",
        );
        if (working(data.status)) timer = setTimeout(load, 1500);
      } catch (e) {
        if (!ctl.signal.aborted) setError(e.message);
      }
    }
    load();
    return () => {
      ctl.abort();
      clearTimeout(timer);
    };
  }, [url, sha, offset, term, only, version]);
  const selected = s?.items.find((row) => row.id === id);
  useEffect(() => {
    if (!id) {
      setChunk(null);
      return;
    }
    const ctl = new AbortController();
    setDetailError("");
    api(url + "&" + new URLSearchParams({ chunk: id }), {
      signal: ctl.signal,
    })
      .then((data) => {
        if (!ctl.signal.aborted) setChunk(data);
      })
      .catch((e) => {
        if (!ctl.signal.aborted) setDetailError(e.message);
      });
    return () => ctl.abort();
  }, [url, sha, id, selected?.summary_status, s?.status, version]);
  async function openReview(message = "") {
    setBusy(true);
    setActionError("");
    setReview(null);
    try {
      const data = await api(url + "&" + new URLSearchParams({
        offset, q: term, summarized: only ? "1" : "0",
      }), { cache: "no-store" });
      setStats(data);
      if (working(data.status) || !data.planned_chunks) {
        refresh(v => v + 1);
        return;
      }
      setReview(data);
      setActionError(message);
    } catch (e) {
      setActionError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function start(action, values = {}) {
    setBusy(true);
    setActionError("");
    try {
      await api(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Tortoise": "1" },
        body: JSON.stringify({
          sha,
          action,
          ...values,
          plan: action === "enrich" ? review?.plan : s.plan,
          authorize_openai_source: action === "enrich" && Boolean(review),
        }),
      });
      setReview(null);
      if (action !== "increase_budget") setStats((current) => ({
        ...current,
        status: action === "enrich" ? "enriching" : "indexing",
      }));
      refresh((v) => v + 1);
    } catch (e) {
      if (action === "enrich" && e.code === "stale_estimate") {
        await openReview("The estimate changed. Review the updated totals and confirm to resume.");
      } else {
        setActionError(e.message);
      }
    } finally {
      setBusy(false);
    }
  }
  function summarized(value) {
    setOnly(value);
    page(0);
    if (value) selectTab("Summary");
  }
  const [title, desc] = s ? coverageMessage(s) : ["", ""];
  const running = s && working(s.status),
    indexComplete = s && s.files === s.parsed + s.skipped + s.parse_failures;
  const canEnrich =
    s?.provider_configured && indexComplete && s.estimated_requests > 0;
  return (
    <Dialog name="Repository knowledge base" close={close}>
      <header className="kb-top">
        <div className="kb-emblem">
          <BookOpen size={24} />
        </div>
        <div>
          <h2>Knowledge base</h2>
          <p>
            {repo.name}
            <span>/</span>
            <GitBranch size={13} />
            {branch}
            <span>·</span>
            <GitCommitHorizontal size={14} />
            <code>{sha.slice(0, 7)}</code>
          </p>
        </div>
        <button
          className="kb-icon kb-close"
          aria-label="Close knowledge base"
          onClick={close}
        >
          <X size={19} />
        </button>
      </header>
      <div className="kb-body">
        {error && (
          <div className="kb-warning" role="alert">
            <CircleAlert size={16} />
            {error}
            <button className="btn" onClick={() => refresh((v) => v + 1)}>
              Retry
            </button>
          </div>
        )}
        {!s && !error && <p role="status">Loading knowledge base…</p>}
        {s && (
          <>
            <section className="kb-coverage">
              <div className="kb-cover-icon">
                <Sparkles size={23} />
              </div>
              <div className="kb-cover-content" role="status">
                <div className="kb-kicker">AI summaries</div>
                <h3>{title}</h3>
                <p>{desc}</p>
                {s.chunks > 0 && (
                  <div className="kb-progress">
                    <progress
                      aria-label="Summary coverage"
                      value={s.summaries}
                      max={s.chunks}
                    />
                    <span>
                      {number(s.summaries)} / {number(s.chunks)}
                    </span>
                  </div>
                )}
              </div>
              <div className="kb-actions">
                {running ? (
                  <span className="kb-running">
                    <LoaderCircle size={15} className="kb-spin" /> In progress
                  </span>
                ) : s.status === "new" || !indexComplete || !s.chunks ? (
                  <button
                    className="kb-primary"
                    disabled={busy}
                    onClick={() => start("preview")}
                  >
                    <Layers size={15} />
                    Build local index
                  </button>
                ) : (
                  s.chunks > s.summaries && (
                    <button
                      className="kb-primary"
                      disabled={busy || !canEnrich}
                      onClick={() => openReview()}
                    >
                      <Sparkles size={15} />
                      {s.summaries || s.summary_failures ? "Review remaining chunks" : "Review generation"}
                    </button>
                  )
                )}
                {s.summaries > 0 && (
                  <button
                    className="kb-link"
                    onClick={() => {
                      search("");
                      setTerm("");
                      summarized(true);
                    }}
                  >
                    View summaries <ArrowRight size={14} />
                  </button>
                )}
              </div>
            </section>
            {actionError && !review && (
              <p className="kb-warning" role="alert">
                {actionError}
              </p>
            )}
            <div className="kb-settings">
              <label>Enrichment experiment <select value={s.enrichment_mode + "/" + s.context_mode}
                disabled={running || busy} onChange={e => {
                  const [mode, context] = e.target.value.split("/");
                  setReview(null); setStats(null); setChunk(null); select(""); page(0);
                  setExperiment({mode, context});
                }}>
                {["individual", "grouped"].flatMap(mode => ["minimal", "additional"].map(context =>
                  <option key={mode + context} value={mode + "/" + context}>{mode} · {context} context</option>))}
              </select></label>
            </div>
            <Evaluation key={url + version + s.summaries} url={url} />
            {s.can_increase_budget && <BudgetForm key={s.token_budget + "/" + s.cost_budget} s={s} save={start} busy={busy || running} />}
            <div className="kb-tools">
              <RunDetails s={s} />
              {s.status !== "new" && (
                <button
                  className="kb-link"
                  disabled={running || busy}
                  onClick={() => start("preview")}
                >
                  <RefreshCw size={13} />
                  Refresh index
                </button>
              )}
            </div>
            {s.chunks > 0 && (
              <div className="kb-workbench">
                <aside className="kb-explorer">
                  <div className="kb-explorer-head">
                    <h3>
                      <ListTree size={17} />
                      Chunk explorer
                    </h3>
                    <span>{number(s.chunks)}</span>
                  </div>
                  <label className="kb-search">
                    <Search size={15} />
                    <input
                      value={query}
                      onChange={(e) => search(e.target.value)}
                      maxLength={200}
                      placeholder="Find a file or symbol"
                      aria-label="Find a file or symbol"
                    />
                  </label>
                  <div className="kb-filters">
                    <button
                      aria-pressed={!only}
                      onClick={() => summarized(false)}
                    >
                      All chunks
                    </button>
                    <button
                      aria-pressed={only}
                      onClick={() => summarized(true)}
                    >
                      Summarized
                    </button>
                  </div>
                  <div className="kb-symbols">
                    {s.items.map((c, i) => (
                      <React.Fragment key={c.id}>
                        {c.path !== s.items[i - 1]?.path && (
                          <div title={c.path} className="kb-file">
                            <FileCode2 size={14} />
                            <span>{c.path}</span>
                          </div>
                        )}
                        <button
                          aria-pressed={id === c.id}
                          onClick={() => select(c.id)}
                          title={
                            symbolName(c) +
                            " · lines " +
                            c.start_line +
                            "–" +
                            c.end_line
                          }
                        >
                          <Braces size={13} />
                          <span>
                            {symbolName(c)}
                            {c.part > 1 && " · " + c.part}
                          </span>
                          {c.summary_status === "failed" ? (
                            <CircleAlert
                              size={13}
                              aria-label="Summary failed"
                            />
                          ) : c.summary_status === "success" ? (
                            <Check aria-label="Summarized" size={13} />
                          ) : (
                            <small>{c.start_line}</small>
                          )}
                        </button>
                      </React.Fragment>
                    ))}
                    {!s.items.length && (
                      <p className="kb-no-results">
                        {query
                          ? "No matching chunks."
                          : only
                            ? "No completed summaries yet."
                            : "No chunks on this page."}
                      </p>
                    )}
                  </div>
                  <footer className="kb-paging">
                    <small>
                      {s.matching_chunks
                        ? `${number(offset + 1)}–${number(offset + s.items.length)} of ${number(s.matching_chunks)}`
                        : "0 results"}
                    </small>
                    <button
                      className="kb-icon"
                      aria-label="Previous chunks"
                      disabled={!offset}
                      onClick={() => page(offset - 25)}
                    >
                      <ChevronLeft size={15} />
                    </button>
                    <button
                      className="kb-icon"
                      aria-label="Next chunks"
                      disabled={offset + 25 >= s.matching_chunks}
                      onClick={() => page(offset + 25)}
                    >
                      <ChevronRight size={15} />
                    </button>
                  </footer>
                </aside>
                {detailError ? (
                  <div role="alert" className="kb-warning">
                    {detailError}
                    <button onClick={() => refresh((v) => v + 1)}>Retry</button>
                  </div>
                ) : (
                  <Reader
                    chunk={id && chunk?.id === id ? chunk : null}
                    tab={tab}
                    selectTab={selectTab}
                    stats={s}
                    loading={!!id}
                  />
                )}
              </div>
            )}
          </>
        )}
      </div>
      {review && (
        <GenerateDialog
          key={review.plan}
          repo={repo}
          sha={sha}
          s={review}
          busy={busy}
          error={actionError}
          close={() => {
            if (!busy) setReview(null);
          }}
          submit={() => start("enrich")}
        />
      )}
    </Dialog>
  );
}

export default function KnowledgeInspector(props) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button className="kb-primary kb-launch" onClick={() => setOpen(true)}>
        Inspect knowledge base
        <ArrowRight size={15} />
      </button>
      {open && <Workspace {...props} close={() => setOpen(false)} />}
    </>
  );
}
