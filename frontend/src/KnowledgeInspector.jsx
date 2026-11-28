import React, { useEffect, useState } from "react";

const dollars = (value) => "$" + Number(value).toFixed(4);
const active = (status) => ["indexing", "enriching"].includes(status);

function chunkView(chunk, tab) {
  if (tab === "Original") return chunk.original;
  if (tab === "Comment-free") return chunk.cleaned;
  if (tab === "Inferred summary") {
    return chunk.description
      ? JSON.stringify(chunk.description, null, 2)
      : "Summary status: " + (chunk.summary_status || "pending");
  }
  const { original, cleaned, description, ...structure } = chunk;
  return JSON.stringify(
    { ...structure, context: JSON.parse(structure.context) },
    null,
    2,
  );
}

export default function KnowledgeInspector({ repo, sha }) {
  const [open, setOpen] = useState(false);
  const [stats, setStats] = useState(null);
  const [offset, setOffset] = useState(0);
  const [id, setId] = useState("");
  const [chunk, setChunk] = useState(null);
  const [tab, setTab] = useState("Original");
  const [version, reload] = useState(0);
  const [consent, consentTo] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const url = "/api/repositories/" + repo.id + "/knowledge";
  useEffect(() => {
    if (!open) return;
    const ctl = new AbortController();
    let timer;
    async function read() {
      try {
        const res = await fetch(
          url + "?" + new URLSearchParams({ sha, offset }),
          { signal: ctl.signal },
        );
        const data = await res.json();
        if (!res.ok) throw Error(data.error);
        if (!ctl.signal.aborted) {
          setStats(data);
          if (active(data.status)) timer = setTimeout(read, 1800);
        }
      } catch (e) {
        if (!ctl.signal.aborted) setError(e.message);
      }
    }
    read();
    return () => {
      ctl.abort();
      clearTimeout(timer);
    };
  }, [open, offset, url, sha, version]);
  useEffect(() => {
    setChunk(null);
    if (!id || !open) return;
    const ctl = new AbortController();
    (async () => {
      const res = await fetch(
        url + "?" + new URLSearchParams({ sha, chunk: id }),
        { signal: ctl.signal },
      );
      const data = await res.json();
      if (!res.ok) throw Error(data.error);
      if (!ctl.signal.aborted) setChunk(data);
    })().catch((e) => {
      if (!ctl.signal.aborted) setError(e.message);
    });
    return () => ctl.abort();
  }, [id, url, sha, open, stats?.status]);
  async function start(action) {
    setBusy(true);
    setError("");
    try {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Tortoise": "1" },
        body: JSON.stringify({
          action,
          sha,
          plan: stats.plan,
          authorize_openai_source: action === "enrich" && consent,
        }),
      });
      if (!res.ok) throw Error((await res.json()).error);
      consentTo(false);
      setStats((s) => ({
        ...s,
        status: action === "preview" ? "indexing" : "enriching",
      }));
      reload((v) => v + 1);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const disabled = busy || active(stats?.status);
  return (
    <section className="knowledge">
      <button
        className="btn"
        aria-expanded={open}
        onClick={() => {
          setOpen(!open);
          setError("");
          consentTo(false);
        }}
      >
        Inspect knowledge base
      </button>
      {open && (
        <>
          {error && (
            <div role="alert">
              {error}{" "}
              <button
                className="btn"
                onClick={() => {
                  setError("");
                  reload((v) => v + 1);
                }}
              >
                Reload
              </button>
            </div>
          )}
          {!stats && !error && <p role="status">Loading revision…</p>}
          {stats && (
            <>
              <p role="status">
                <strong>{stats.status}</strong> · {sha.slice(0, 7)} ·{" "}
                {stats.parsed} of {stats.files} files parsed · {stats.skipped}{" "}
                skipped · {stats.parse_failures} parse failures
              </p>
              <button
                className="btn"
                disabled={disabled}
                onClick={() => start("preview")}
              >
                Build local index &amp; preview cost
              </button>
              {stats.status !== "new" && (
                <>
                  <p>
                    {stats.chunks} chunks · {stats.summaries} summaries ·{" "}
                    {stats.summary_failures} summary failures ·{" "}
                    {stats.budget_deferred} deferred by budget
                  </p>
                  <p>
                    Remaining estimate for {stats.model}:{" "}
                    {stats.estimated_input.toLocaleString()} input tokens and up
                    to {stats.estimated_output.toLocaleString()} output tokens ·{" "}
                    {dollars(stats.estimated_cost)}
                  </p>
                  <p>
                    Repository usage: {stats.used_tokens.toLocaleString()} /{" "}
                    {stats.token_budget.toLocaleString()} tokens ·{" "}
                    {dollars(stats.usage_cost)} / {dollars(stats.cost_budget)}{" "}
                    at configured rates.
                    {!!stats.reserved_tokens && (
                      <>
                        {" "}
                        Reserved for pending or unconfirmed calls:{" "}
                        {stats.reserved_tokens} tokens ·{" "}
                        {dollars(stats.reserved_cost)}.
                      </>
                    )}
                  </p>
                  {stats.chunks > stats.summaries && (
                    <div className="kb-consent">
                      <label>
                        <input
                          type="checkbox"
                          checked={consent}
                          disabled={disabled}
                          onChange={(e) => consentTo(e.target.checked)}
                        />{" "}
                        Allow Tortoise to send original code, comments, and
                        structural context from {repo.name} at {sha.slice(0, 7)}{" "}
                        to OpenAI for paid summaries.
                      </label>
                      <button
                        className="btn"
                        disabled={disabled || !consent}
                        onClick={() => start("enrich")}
                      >
                        Generate summaries
                      </button>
                    </div>
                  )}
                  {stats.items.length > 0 && (
                    <div className="kb-layout">
                      <div className="kb-list">
                        {stats.items.map((c) => (
                          <button
                            key={c.id}
                            aria-pressed={id === c.id}
                            onClick={() => {
                              setId(c.id);
                              setTab("Original");
                            }}
                          >
                            <strong>{c.symbol}</strong>
                            <small>
                              {c.path} · lines {c.start_line}–{c.end_line}
                            </small>
                          </button>
                        ))}
                        <nav>
                          <button
                            disabled={!offset}
                            onClick={() => setOffset(offset - 25)}
                          >
                            Previous
                          </button>{" "}
                          {offset + 1}–{offset + stats.items.length}{" "}
                          <button
                            disabled={offset + 25 >= stats.chunks}
                            onClick={() => setOffset(offset + 25)}
                          >
                            Next
                          </button>
                        </nav>
                      </div>
                      <div className="kb-detail">
                        {!chunk ? (
                          <p>
                            {id
                              ? "Loading chunk…"
                              : "Select a chunk to inspect its source."}
                          </p>
                        ) : (
                          <>
                            <strong>{chunk.symbol}</strong>
                            <p>
                              {chunk.language} · {chunk.path} · lines{" "}
                              {chunk.start_line}–{chunk.end_line}
                            </p>
                            <nav>
                              {[
                                "Original",
                                "Comment-free",
                                "Structure",
                                "Inferred summary",
                              ].map((t) => (
                                <button
                                  key={t}
                                  aria-pressed={tab === t}
                                  onClick={() => setTab(t)}
                                >
                                  {t}
                                </button>
                              ))}
                            </nav>
                            <pre>{chunkView(chunk, tab)}</pre>
                          </>
                        )}
                      </div>
                    </div>
                  )}
                </>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
