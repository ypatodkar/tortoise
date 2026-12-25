import React, { useEffect, useState } from "react";
import {
  AlertCircle,
  Check,
  CheckCheck,
  ChevronRight,
  Clock3,
  ExternalLink,
  FileCode2,
  Files,
  GitPullRequest,
  LoaderCircle,
  MessageSquare,
  ShieldCheck,
} from "lucide-react";
import { reviewResult } from "./reviewResult";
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
  return reviewResult(data);
}

const statusLabels = {
  prepared: "Ready to review",
  running: "Review in progress",
  completed: "Review complete",
  incomplete: "Incomplete review",
};

function lines(start, end) {
  if (start == null) return "";
  return end && end !== start ? `L${start}–${end}` : `L${start}`;
}

function SuggestedFix({ text }) {
  if (!text) return null;
  // Render fenced examples as inert code. Preserve the reviewer's original wording.
  const parts = text.split(/(?:`{3}[^\n]*\n)([\s\S]*?)(?:\n?`{3})/);
  return (
    <div className="rv-fix">
      <strong>Suggested fix</strong>
      {parts.map(
        (part, i) =>
          part.trim() &&
          (i % 2 ? <pre key={i}>{part}</pre> : <p key={i}>{part.trim()}</p>),
      )}
    </div>
  );
}

function Finding({ finding: f }) {
  return (
    <article className="rv-finding">
      <div className="rv-location">
        <span className={"rv-severity " + f.severity}>
          {f.severity} severity
        </span>
        <code>{lines(f.start_line, f.end_line)}</code>
        <span>
          {f.revision === "head" ? "Head" : "Merge base"} · {f.sha?.slice(0, 7)}
        </span>
      </div>
      <h4>{f.issue}</h4>
      <p className="rv-impact">
        <strong>Impact</strong> {f.impact}
      </p>
      {f.diff?.length > 0 && (
        <div
          className="rv-diff"
          tabIndex="0"
          aria-label={`Diff for ${f.path} at ${lines(f.start_line, f.end_line)}`}
        >
          <div className="rv-diff-cap">
            <GitPullRequest size={13} /> {f.path}
          </div>
          <table aria-label="Diff lines">
            <thead className="rv-sr">
              <tr>
                <th>Old line</th>
                <th>New line</th>
                <th>Code</th>
              </tr>
            </thead>
            <tbody>
              {f.diff.map((row, i) => (
                <tr
                  key={i}
                  className={
                    (row.text.startsWith("+")
                      ? "added"
                      : row.text.startsWith("-")
                        ? "removed"
                        : "") + (row.affected ? " affected" : "")
                  }
                >
                  <td>{row.old_line}</td>
                  <td>{row.new_line}</td>
                  <td>
                    <pre>
                      {row.text}
                      {row.text_truncated ? "…" : ""}
                    </pre>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <SuggestedFix text={f.suggested_fix} />
      {f.evidence?.length > 0 && (
        <details className="rv-evidence">
          <summary>
            <ChevronRight size={14} />
            Supporting source evidence
          </summary>
          {f.evidence.map((e, i) => (
            <section key={i}>
              <div>
                <code>
                  {e.path} {lines(e.start, e.end)}
                </code>
                <small>
                  {e.revision} · {e.sha?.slice(0, 7)}
                </small>
              </div>
              {e.text && <pre>{e.text}</pre>}
            </section>
          ))}
        </details>
      )}
    </article>
  );
}

function ReviewFiles({ run }) {
  const [selection, select] = useState(null);
  const files = run.files;
  const selected =
    files.find((f) => f.path === selection) ||
    files.find((f) => f.findings.length) ||
    files[0];
  const count = files.reduce((n, f) => n + f.findings.length, 0);
  const total = run.changed_files ?? files.length;
  return (
    <>
      <div className="rv-overview">
        <div>
          <MessageSquare size={17} />
          <strong>{count}</strong> {count === 1 ? "finding" : "findings"}
        </div>
        <div>
          <CheckCheck size={17} />
          <strong>
            {run.inspected_count ?? 0}
            {run.changed_files != null && ` / ${total}`}
          </strong>{" "}
          files statically reviewed
        </div>
        {run.test_execution_status === "not_run" && <div>Tests not run</div>}
      </div>
      {run.status === "incomplete" && (
        <div className="rv-banner" role="status">
          <AlertCircle size={18} />
          <div>
            <strong>Review ended early</strong>
            <p>{run.reason || "The review stopped before it could finish."}</p>
          </div>
        </div>
      )}
      {run.status === "completed" && !count && (
        <div className="rv-clear">
          <ShieldCheck size={18} />
          <strong>Review complete with no findings.</strong>
        </div>
      )}
      {files.length > 0 ? (
        <div className="rv-workspace">
          <nav className="rv-file-list" aria-label="Changed files">
            <h4>
              <Files size={15} />
              Changed files
            </h4>
            {files.map((f) => (
              <button
                type="button"
                key={f.path}
                onClick={() => select(f.path)}
                aria-current={f === selected ? "true" : undefined}
              >
                <FileCode2 size={15} />
                <span>
                  <b>{f.path.split("/").pop()}</b>
                  {f.path.includes("/") && (
                    <small>{f.path.slice(0, f.path.lastIndexOf("/"))}/</small>
                  )}
                  <small>
                    {{ pending: "Pending", investigating: "Investigating", reviewed: "Reviewed", incomplete: "Incomplete" }[f.investigation]}{f.diff_fetched && !f.inspected ? " · Diff fetched" : ""}
                  </small>
                </span>
                {f.findings.length > 0 && (
                  <em aria-label={`${f.findings.length} findings`}>
                    {f.findings.length}
                  </em>
                )}
              </button>
            ))}
            {run.changed_files > files.length && (
              <p>{run.changed_files - files.length} more files unavailable.</p>
            )}
          </nav>
          <section className="rv-file-detail" aria-label="Selected file review">
            <header>
              <FileCode2 size={16} />
              <strong>{selected.path}</strong>
              <span>{selected.status}</span>
            </header>
            {selected.assessment && <p>{selected.assessment}</p>}
            {selected.findings.map((f, i) => (
              <Finding key={selected.path + ":" + i} finding={f} />
            ))}
            {!selected.findings.length && (
              <p className="rv-file-empty">
                {selected.inspected
                  ? "No findings recorded for this file."
                  : run.status === "running"
                    ? "Reviewing changes. Findings will appear here."
                    : "This file was not fully inspected."}
              </p>
            )}
          </section>
        </div>
      ) : (
        <p className="rv-file-empty">
          {run.status === "running"
            ? "Loading changed files…"
            : total
              ? "The changed-file list is unavailable for this review."
              : "No changed files available."}
        </p>
      )}
    </>
  );
}

export default function PullReview({ repo, pr }) {
  const base =
    "/api/repositories/" + repo.id + "/pulls/" + pr.number + "/reviews";
  const key = "tortoise:review:" + base;
  const [run, setRun] = useState(null),
    [error, setError] = useState("");
  const [traceConsent, setTraceConsent] = useState(false);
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
        if (data.status === "running" || data.trace_pending)
          timer = setTimeout(load, 1500);
      } catch (e) {
        if (!ctl.signal.aborted) {
          setRun(null);
          setError(e.message);
        }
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
          ...(traceConsent &&
            run.content_capture_available && { authorize_trace_content: true }),
          ...(run.embedding_providers?.includes("voyage") && {
            authorize_voyage: consent,
          }),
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
    setTraceConsent(false);
    setReload((v) => v + 1);
  }
  const prepared = run?.status === "prepared",
    active = run?.status === "running";
  const StatusIcon = active
    ? LoaderCircle
    : run?.status === "incomplete"
      ? AlertCircle
      : prepared
        ? Clock3
        : Check;
  return (
    <section className="review-panel">
      <header className="rv-head">
        <div className="rv-byline">
          <span>
            <GitPullRequest size={16} />
            {repo.name} <b>#{pr.number}</b>
          </span>
          {run && (
            <span role="status" className={"rv-status " + run.status}>
              <StatusIcon size={14} />
              {statusLabels[run.status]}
            </span>
          )}
        </div>
        <h3>{run?.title || pr.title}</h3>
        {run?.summary && <p className="rv-summary">{run.summary}</p>}
        {run && (
          <div className="rv-revisions">
            <code>
              {run.base.commit_sha.slice(0, 7)} →{" "}
              {run.head.commit_sha.slice(0, 7)}
            </code>
            {run.changed_files != null && (
              <span>
                · {run.changed_files} changed{" "}
                {run.changed_files === 1 ? "file" : "files"}
              </span>
            )}
          </div>
        )}
      </header>
      {error && (
        <div role="alert" className="rv-banner">
          <AlertCircle size={16} />
          <span>{error}</span>
          <button
            className="rv-link"
            disabled={busy}
            onClick={() => setReload((v) => v + 1)}
          >
            Retry
          </button>
        </div>
      )}
      {!run && !error && (
        <p role="status">Checking access to this pull request…</p>
      )}
      {prepared && (
        <div className="rv-approval">
          <h4>Review these changes</h4>
          <p>
            Maximum cost for this run{" "}
            <strong>
              $
              {run.limits.cost_usd.toLocaleString("en-US", {
                minimumFractionDigits: 2,
                maximumFractionDigits: 15,
              })}
            </strong>
          </p>
          <details>
            <summary>Execution limits</summary>
            <p>
              {run.limits.seconds} seconds · {run.limits.iterations} model turns
              · {run.limits.tool_calls} tool calls ·{" "}
              {run.limits.tokens.toLocaleString()} tokens
            </p>
          </details>
          <label className="review-consent">
            <input
              type="checkbox"
              checked={consent}
              onChange={(e) => setConsent(e.target.checked)}
            />
            <span>
              I authorize sending this PR’s filtered title and description,
              diffs, retrieved source and queries to OpenAI within this allowance.
              {run.embedding_providers?.includes("voyage") &&
                " I also authorize sending uncached semantic queries to Voyage AI."}
            </span>
          </label>
          {run.content_capture_available && (
            <label className="review-consent">
              <input
                type="checkbox"
                checked={traceConsent}
                onChange={(e) => setTraceConsent(e.target.checked)}
              />
              Send redacted prompts, model answers, source excerpts, tool
              queries and results for this review to the configured Langfuse
              project.
            </label>
          )}
          <button
            className="btn primary"
            disabled={!consent || busy}
            onClick={start}
          >
            {busy ? "Starting…" : "Start paid review"}
          </button>
          {error && (
            <button className="rv-link" onClick={prepareAgain} disabled={busy}>
              Prepare current revision
            </button>
          )}
        </div>
      )}
      {run && !prepared && <ReviewFiles key={run.id} run={run} />}
      {run && !prepared && (
        <footer className="rv-footer">
          {!active && (
            <button className="btn" onClick={prepareAgain}>
              Review again
            </button>
          )}
          {run.trace_url && (
            <a href={run.trace_url} target="_blank" rel="noopener noreferrer">
              View execution trace in Langfuse <ExternalLink size={12} />
            </a>
          )}
        </footer>
      )}
    </section>
  );
}
