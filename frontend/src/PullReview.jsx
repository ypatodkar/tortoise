import React, { useEffect, useState } from "react";
import "./review.css";

async function api(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: { "X-Tortoise": "1", "Content-Type": "application/json" },
  });
  const data = await response.json();
  if (!response.ok)
    throw Object.assign(new Error(data.error || "Could not load review."), {
      status: response.status,
    });
  return data;
}

const dollars = (value) => "$" + Number(value || 0).toFixed(4);
const toolLabels = {
  get_pr_diff: "Inspect changes",
  read_file: "Read source",
  relational_search: "Trace relationships",
  semantic_search: "Search by meaning",
  lexical_search: "Search by name",
};

function ToolCall({ call }) {
  const r = call.result;
  return (
    <details className="review-call" id={"evidence-" + call.id}>
      <summary>
        <code>{call.id}</code> {toolLabels[call.name] || "Unknown tool"}
        <small>
          {r
            ? r.ok
              ? r.items.length + " results"
              : "Unavailable"
            : "In progress"}
        </small>
      </summary>
      <pre>{JSON.stringify(call.arguments, null, 2)}</pre>
      {r?.ok && (
        <>
          <p>
            {r.new_path || r.old_path || r.path || r.revision}{" "}
            {r.commit_sha?.slice(0, 8)}
          </p>
          {r.items.length > 0 && (
            <pre>
              {r.items
                .map((row) =>
                  row.text !== undefined
                    ? [
                        row.path,
                        row.line ??
                          row.new_line ??
                          row.old_line ??
                          row.start_line,
                        row.text,
                      ]
                        .filter((x) => x !== undefined && x !== null)
                        .join("  ")
                    : JSON.stringify(row),
                )
                .join("\n")}
            </pre>
          )}
          <details>
            <summary>Full tool result</summary>
            <pre>{JSON.stringify(r, null, 2)}</pre>
          </details>
        </>
      )}
      {r && !r.ok && <p>{r.error.message}</p>}
    </details>
  );
}

export default function PullReview({ repo, pr }) {
  const base =
    "/api/repositories/" + repo.id + "/pulls/" + pr.number + "/reviews";
  const key = "tortoise:review:" + base;
  const [run, setRun] = useState(null),
    [error, setError] = useState("");
  const [consent, setConsent] = useState(false),
    [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const ctl = new AbortController();
    let timer;
    async function load() {
      try {
        let id = sessionStorage.getItem(key),
          data;
        if (id) {
          try {
            data = await api(base + "/" + id, { signal: ctl.signal });
          } catch (e) {
            if (e.status !== 404) throw e;
          }
        }
        if (!data) {
          data = await api(base, { method: "POST", signal: ctl.signal });
          sessionStorage.setItem(key, data.id);
        }
        setRun(data);
        setError("");
        if (data.status === "running") timer = setTimeout(load, 1500);
      } catch (e) {
        if (!ctl.signal.aborted) setError(e.message);
      }
    }
    load();
    return () => {
      ctl.abort();
      clearTimeout(timer);
    };
  }, [base, key, reload]);

  async function start() {
    setBusy(true);
    setError("");
    try {
      const data = await api(base + "/" + run.id, {
        method: "POST",
        body: JSON.stringify({
          authorize_openai: consent,
          limits: run.limits,
          base: run.base.commit_sha,
          head: run.head.commit_sha,
        }),
      });
      setRun(data);
      setReload((v) => v + 1);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  function prepareAgain() {
    sessionStorage.removeItem(key);
    setRun(null);
    setError("");
    setConsent(false);
    setReload((v) => v + 1);
  }
  const prepared = run?.status === "prepared",
    active = run?.status === "running";
  return (
    <section className="review-panel">
      <p>
        {repo.name} · #{pr.number}
      </p>
      <h3>{run?.title || pr.title}</h3>
      {error && (
        <p role="alert">
          {error}{" "}
          <button
            className="btn"
            disabled={busy}
            onClick={() => setReload((v) => v + 1)}
          >
            Retry
          </button>
        </p>
      )}
      {!run && !error && (
        <p role="status">Checking repository access and pinning commits…</p>
      )}
      {run && (
        <>
          <p>
            <code>
              {run.base.commit_sha.slice(0, 8)} →{" "}
              {run.head.commit_sha.slice(0, 8)}
            </code>{" "}
            · {run.changed_files ?? "Unknown number of"} changed files
          </p>
          {prepared ? (
            <>
              <h4>Review allowance</h4>
              <p>Model · {run.model}</p>
              <p>
                Up to <strong>{dollars(run.limits.cost_usd)}</strong> for model
                calls and query embeddings combined.
              </p>
              <p>
                {run.limits.iterations} model turns · {run.limits.tool_calls}{" "}
                tool calls · {run.limits.tokens.toLocaleString()} tokens ·{" "}
                {run.limits.seconds} seconds
              </p>
              <label className="review-consent">
                <input
                  type="checkbox"
                  checked={consent}
                  onChange={(e) => setConsent(e.target.checked)}
                />
                I authorize sending this PR’s description, diffs, retrieved
                source and search queries to OpenAI within this allowance.
              </label>
              <button
                className="btn primary"
                disabled={!consent || busy}
                onClick={start}
              >
                {busy ? "Starting…" : "Start paid review"}
              </button>
              {error && (
                <button className="btn" onClick={prepareAgain} disabled={busy}>
                  Prepare current revision
                </button>
              )}
            </>
          ) : (
            <>
              <h4 role="status">
                {active
                  ? run.reason
                  : run.status === "incomplete"
                    ? "Incomplete review"
                    : run.findings.length
                      ? "Review complete"
                      : "Review complete · No findings"}
              </h4>
              {!active && run.reason && <p>{run.reason}</p>}
              <div className="review-metrics">
                <span>
                  <b>
                    {run.inspected.length} / {run.changed_files ?? "?"}
                  </b>
                  files inspected
                </span>
                <span>
                  <b>
                    {(run.usage?.input_tokens || 0) +
                      (run.usage?.output_tokens || 0)}
                  </b>
                  tokens used
                </span>
                <span>
                  <b>{dollars(run.usage?.cost_usd)}</b>usage cost
                </span>
                <span>
                  <b>{Math.round(run.duration)} s</b>elapsed
                </span>
              </div>
              {!!run.usage?.reserved_tokens && (
                <p>
                  Pending or unconfirmed usage · up to{" "}
                  {run.usage.reserved_tokens} tokens /{" "}
                  {dollars(run.usage.reserved_usd)}
                </p>
              )}
              {run.findings.map((f, i) => (
                <article key={i} className="review-finding">
                  <small>
                    {f.severity.toUpperCase()} · {f.revision} · {f.path} · lines{" "}
                    {f.start_line}–{f.end_line}
                  </small>
                  <h4>{f.issue}</h4>
                  <p>{f.impact}</p>
                  <pre>{f.source.text}</pre>
                  <p>
                    <strong>Suggested fix</strong> {f.suggested_fix}
                  </p>
                  <p>
                    Evidence{" "}
                    {f.evidence_ids.map((id) => (
                      <button
                        key={id}
                        className="btn"
                        onClick={() => {
                          const el = document.getElementById("evidence-" + id);
                          if (el) {
                            el.open = true;
                            el.scrollIntoView({ block: "nearest" });
                          }
                        }}
                      >
                        {id}
                      </button>
                    ))}
                  </p>
                </article>
              ))}
              <h4>Investigation · {run.calls.length} tool calls</h4>
              {run.calls.map((call) => (
                <ToolCall key={call.id} call={call} />
              ))}
              {run.manifest?.length > 0 && (
                <details className="review-call">
                  <summary>Changed files</summary>
                  {run.manifest.map((f, i) => (
                    <p key={f.path}>
                      {run.inspected.includes(i)
                        ? "Inspected"
                        : "Partial or unread"}{" "}
                      · {f.path}
                    </p>
                  ))}
                </details>
              )}
              {!active && (
                <button className="btn" onClick={prepareAgain}>
                  Prepare another review
                </button>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
