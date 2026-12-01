import React, { useEffect, useRef, useState } from "react";

import { BookOpen, RefreshCw } from "lucide-react";
import LexicalPlayground from "./LexicalPlayground";
import KnowledgeInspector from "./KnowledgeInspector";

const stages = {
  queued: "Waiting to start",
  cloning: "Cloning repository",
  fetching: "Fetching the default branch",
  checking_out: "Checking out source files",
  discovering: "Discovering tracked files",
  saving: "Saving file metadata",
};

export default function RepositoryIngestion({ repo, demo, connect }) {
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const mutation = useRef(null);
  const endpoint = "/api/repositories/" + repo.id + "/ingestion";
  useEffect(() => () => mutation.current?.abort(), []);
  useEffect(() => {
    if (demo || !repo.id) return;
    const ctl = new AbortController();
    let timer;
    async function poll() {
      try {
        const response = await fetch(endpoint, { signal: ctl.signal });
        const state = await response.json();
        if (!response.ok) throw Error(state.error || "Could not load repository status.");
        if (!ctl.signal.aborted) {
          setResult(state);
          setError("");
          if (stages[state.status]) timer = setTimeout(poll, 1200);
        }
      } catch (e) {
        if (!ctl.signal.aborted) setError(e.message);
      }
    }
    poll();
    return () => {
      ctl.abort();
      clearTimeout(timer);
    };
  }, [repo.id, demo, endpoint, refresh]);

  async function enable() {
    if (demo) return connect();
    if (mutation.current) return;
    const ctl = new AbortController();
    mutation.current = ctl;
    setBusy(true);
    setError("");
    try {
      const response = await fetch(endpoint, {
        method: "POST", headers: { "X-Tortoise": "1" }, signal: ctl.signal,
      });
      const state = await response.json();
      if (!response.ok) throw Error(state.error || "Could not start repository sync.");
      if (!ctl.signal.aborted) {
        setResult(state);
        setRefresh(n => n + 1);
      }
    } catch (e) {
      if (!ctl.signal.aborted) setError(e.message);
    } finally {
      mutation.current = null;
      if (!ctl.signal.aborted) setBusy(false);
    }
  }

  const state = result?.status;
  const active = Boolean(stages[state]);
  const ready = state === "ready" || state === "empty";
  let label = "Enable Tortoise";
  if (busy || active) label = "Sync in progress";
  else if (ready) label = "Sync repository";
  else if (state === "failed") label = "Retry sync";
  let details = stages[state] || "";
  const percent = state === "cloning" || state === "fetching" ? result.received_percent : null;
  if (percent != null) details += ` · Receiving objects ${percent}%`;
  if (state === "ready") details = `Ready · ${result.file_count} tracked files · ${result.default_branch} @ ${result.commit_sha.slice(0, 7)}`;
  if (state === "empty") details = "Synced · No commits yet";
  if (state === "failed") details = result.error;
  return (
    <>
    <section className="ingestion" aria-label="Repository knowledge base">
      <span className="kb-launch-icon"><BookOpen size={21} /></span>
      <div>
        <strong>Repository knowledge base</strong>
        <div role="status">{error || details || (demo ? "Connect GitHub to enable a repository." : result ? "Enable to clone and index the tracked file metadata." : "Loading status…")}</div>
        {active && !error && <progress aria-label={stages[state]} max={100} value={percent ?? undefined} />}
        {result?.last_synced_at && <small>
          Last synced {new Date(result.last_synced_at).toLocaleString()}
          {state === "failed" && result.commit_sha && ` · Saved revision ${result.commit_sha.slice(0, 7)}`}
        </small>}
      </div>
      {error && <button className="btn" onClick={() => setRefresh(n => n + 1)}>Refresh status</button>}
      <button className={ready ? "btn" : "btn primary"} onClick={enable} disabled={busy || active || (!demo && !result && !error)}>{ready && <RefreshCw size={14} />}{label}</button>
    {result?.commit_sha && !demo && <KnowledgeInspector key={result.commit_sha} repo={repo} sha={result.commit_sha} branch={result.default_branch} />}
    {result?.commit_sha && !demo && <LexicalPlayground key={repo.id + result.commit_sha} repo={repo} sha={result.commit_sha} />}
    </section>
    </>
  );
}
