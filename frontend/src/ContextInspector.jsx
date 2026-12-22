import React, { useEffect, useMemo, useState } from "react";
import { ChevronRight, FileDiff, GitBranch, Layers } from "lucide-react";
import { BudgetControl, Legend, Stack, about, count, percent, shortId } from "./contextUi";

const place = (x) => `${x.path}:${x.start}–${x.end}`;
const where = (x) => (x.changed_file ? "Changed file" : "Other file");

function Item({ tone, title, note, side, source }) {
  return (
    <details className="cx-item">
      <summary>
        <i className={"cx-" + tone} aria-hidden="true" />
        <span>
          <code>{title}</code>
          <small>{note}</small>
        </span>
        <span>{side}</span>
      </summary>
      <pre>{source || "Source not available."}</pre>
    </details>
  );
}

function Group({ tone, label, items }) {
  if (!items.length) return null;
  return (
    <>
      <div className="cx-group">
        <i className={"cx-" + tone} aria-hidden="true" />
        {label} · {items.length}
      </div>
      {items}
    </>
  );
}

function Diff({ text, truncated, files }) {
  const lines = useMemo(() => text.split("\n"), [text]);
  return (
    <details className="cx-card cx-diff">
      <summary className="cx-column-head" style={{ cursor: "pointer", listStyle: "none", display: "flex", gap: 8, alignItems: "center" }}>
        <FileDiff size={16} />
        <h3>The change</h3>
        <span className="cx-muted" style={{ fontSize: 12.5 }}>
          {files.length} {files.length === 1 ? "file" : "files"}: {files.join(", ")}
        </span>
      </summary>
      <pre>
        {lines.map((l, i) => (
          <span
            key={i}
            className={
              l.startsWith("@@")
                ? "cx-hunk"
                : l.startsWith("+") && !l.startsWith("+++")
                  ? "cx-add"
                  : l.startsWith("-") && !l.startsWith("---")
                    ? "cx-del"
                    : undefined
            }
          >
            {l + "\n"}
          </span>
        ))}
        {truncated && "… truncated"}
      </pre>
    </details>
  );
}

/* Outcome of one strategy on this change at one budget. */
function outcome(data, key, budget) {
  const s = data.strategies[key],
    found = s?.selected[budget]?.found || [],
    needed = data.gold.map((g, i) => ({ g, i })).filter(({ g }) => !g.given),
    hit = needed.filter(({ i }) => found[i]).length,
    discovery = needed.filter(({ g, i }) => !found[i] && !g.discovered).length,
    n = needed.length || 1;
  return {
    needed: needed.length,
    hit,
    shares: { found: hit / n, missed_ranking: (needed.length - hit - discovery) / n, missed_discovery: discovery / n },
  };
}

export default function ContextInspector({ report, id, budget, strategy: wanted, set, home, back }) {
  const [data, setData] = useState(null),
    [error, setError] = useState(""),
    [all, setAll] = useState(false);
  useEffect(() => {
    const ctl = new AbortController();
    fetch(`/api/benchmarks/context-retrieval/${report.fingerprint}/${encodeURIComponent(id)}`, { signal: ctl.signal })
      .then(async (r) => {
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw Error(d.error || "This change could not be loaded.");
        setData(d.instance);
      })
      .catch((e) => !ctl.signal.aborted && setError(e.message));
    return () => ctl.abort();
  }, [report.fingerprint, id]);

  const info = report.instances.find((i) => i.id === id);
  const crumbs = (
    <nav className="cx-crumbs" aria-label="Breadcrumb">
      <a
        href={home}
        onClick={(e) => {
          e.preventDefault();
          back();
        }}
      >
        Context retrieval
      </a>
      <ChevronRight aria-hidden="true" />
      <span>
        {info?.repo ?? "Change"} · {shortId(id)}
      </span>
    </nav>
  );
  if (error)
    return (
      <>
        {crumbs}
        <p className="cx-error" role="alert">
          {error}
        </p>
      </>
    );
  if (!data)
    return (
      <>
        {crumbs}
        <p className="cx-muted" role="status">
          Loading change…
        </p>
      </>
    );

  const keys = report.order.filter((k) => data.strategies[k]);
  const strategy = wanted && data.strategies[wanted] ? wanted : keys.reduce((a, b) => (outcome(data, b, budget).hit > outcome(data, a, budget).hit ? b : a), keys[0]);
  const s = data.strategies[strategy],
    selected = s.selected[budget] || { ids: [], found: [] },
    label = report.labels[strategy] ?? strategy,
    gold = data.gold.map((g, i) => ({ ...g, found: selected.found[i], rank: s.ranks[i] })),
    needed = gold.filter((g) => !g.given),
    missed = needed.filter((g) => !g.found),
    undiscovered = missed.filter((g) => !g.discovered),
    unranked = missed.filter((g) => g.discovered),
    chosen = new Set(selected.ids),
    list = all ? s.top.map(([i]) => i) : selected.ids,
    used = selected.ids.reduce((n, i) => n + (data.fragments[i]?.tokens || 0), 0),
    limit = data.budgets[budget] ?? +budget,
    relevant = selected.ids.filter((i) => data.fragments[i]?.relevant).length;

  const goldItem = (g, tone) => (
    <Item
      key={place(g)}
      tone={tone}
      title={place(g)}
      note={
        tone === "missed_ranking"
          ? g.rank
            ? `Ranked ${count(g.rank)} of ${count(s.scored)} · ${where(g)}`
            : report.strategies[strategy]?.kind === "selection"
              ? `A candidate, but not in ${label}'s selection · ${where(g)}`
              : `A candidate, but ${label} did not score it · ${where(g)}`
          : tone === "missed_discovery"
            ? `Less than half of it was a candidate · ${where(g)}`
            : where(g)
      }
      side={g.rank && tone !== "given" ? `#${count(g.rank)}` : ""}
      source={g.source}
    />
  );

  return (
    <>
      {crumbs}
      <div className="cx-head" style={{ marginBottom: 0 }}>
        <div>
          <h1>{data.repo}</h1>
          <div className="cx-meta" style={{ marginTop: 10 }}>
            <span className="cx-chip">
              <GitBranch /> {data.language || info?.language}
            </span>
            <span className="cx-chip">
              <code style={{ fontSize: 11.5 }}>{data.id}</code>
            </span>
            {data.units.length > 0 && (
              <span className="cx-chip">
                <Layers /> Split into {data.units.length} review units
              </span>
            )}
          </div>
        </div>
      </div>

      <div className="cx-card cx-stats">
        <div>
          <span>Changed tokens</span>
          <b>{count(data.changed_tokens)}</b>
        </div>
        <div>
          <span>Diff tokens</span>
          <b>{count(data.diff_tokens)}</b>
        </div>
        <div>
          <span>Candidates</span>
          <b>{count(info?.candidates)}</b>
        </div>
        <div>
          <span>Relevant ranges needed</span>
          <b>{needed.length}</b>
        </div>
        <div>
          <span>Discovery reached</span>
          <b>{percent(info?.discovery_recall)}</b>
        </div>
      </div>

      <div className="cx-controls">
        <BudgetControl report={report} value={budget} onChange={(b) => set({ budget: b, strategy })} />
        <Legend />
      </div>

      <section className="cx-section" style={{ marginTop: 16 }}>
        <div className="cx-section-head">
          <div>
            <h2>Strategies on this change</h2>
            <p>Relevant ranges found within {limit.toLocaleString()} tokens. Choose one to see its selection.</p>
          </div>
        </div>
        <div className="cx-picker" role="tablist" aria-label="Strategy">
          {keys.map((k) => {
            const o = outcome(data, k, budget);
            return (
              <button
                key={k}
                type="button"
                role="tab"
                aria-selected={k === strategy}
                title={about(k)}
                onClick={() => set({ budget, strategy: k })}
              >
                <strong>{report.labels[k].replace("RRF + Jev, top ", "Hybrid, top ")}</strong>
                <span>{o.needed ? `${o.hit} of ${o.needed} found` : "Nothing needed"}</span>
                {o.needed > 0 && <Stack value={o.shares} label={report.labels[k]} />}
              </button>
            );
          })}
        </div>
      </section>

      <div className="cx-summary" role="status">
        {needed.length === 0 ? (
          <strong>This change needs no context beyond the changed code.</strong>
        ) : (
          <>
            <strong>
              {label} found {needed.length - missed.length} of {needed.length} relevant ranges.
            </strong>
            {missed.length ? (
              <span className="cx-muted">
                {unranked.length} missed by ranking, {undiscovered.length} missed by discovery.
              </span>
            ) : (
              <span className="cx-muted">Nothing missed.</span>
            )}
          </>
        )}
      </div>

      <div className="cx-columns">
        <section className="cx-card">
          <div className="cx-column-head">
            <h3>Relevant code</h3>
            <p>Code that annotators marked as needed for this change. Open a range to read it.</p>
          </div>
          <Group tone="missed_ranking" label="Missed by ranking" items={unranked.map((g) => goldItem(g, "missed_ranking"))} />
          <Group tone="missed_discovery" label="Missed by discovery" items={undiscovered.map((g) => goldItem(g, "missed_discovery"))} />
          <Group tone="found" label="Found" items={needed.filter((g) => g.found).map((g) => goldItem(g, "found"))} />
          <Group tone="given" label="Already in the change" items={gold.filter((g) => g.given).map((g) => goldItem(g, "given"))} />
          {data.dropped.length > 0 && (
            <div className="cx-card-foot">
              Not scored, because these lines no longer exist after the change:{" "}
              {data.dropped.map(([p, a, b]) => `${p}:${a}–${b}`).join(", ")}
            </div>
          )}
        </section>

        <section className="cx-card">
          <div className="cx-column-head">
            <h3>What {label} retrieved</h3>
            <p>
              {selected.ids.length} fragments, {relevant} of them relevant.
            </p>
            <div className="cx-budget">
              {used.toLocaleString()} of {limit.toLocaleString()} tokens used
              <div aria-hidden="true">
                <i style={{ width: limit ? Math.min(100, (used / limit) * 100) + "%" : 0 }} />
              </div>
            </div>
            {s.top.length > 0 ? (
              <label className="cx-toggle">
                <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
                Show the top {s.top.length} ranked, including those that did not fit
              </label>
            ) : (
              <p className="cx-toggle">diffctx returns a selection, not a ranking, so there is no list beyond it.</p>
            )}
          </div>
          {list.length === 0 && <p className="cx-empty-list">Nothing fits this budget.</p>}
          {list.map((i, n) => {
            const x = data.fragments[i];
            if (!x) return null;
            const out = all && !chosen.has(i);
            return (
              <Item
                key={i + n}
                tone={x.relevant ? "found" : "given"}
                title={place(x)}
                note={[x.relevant ? "Relevant" : "Not relevant", x.symbol, where(x), out && "Did not fit"].filter(Boolean).join(" · ")}
                side={`${all ? `#${n + 1} · ` : ""}${x.tokens.toLocaleString()} tok`}
                source={x.source}
              />
            );
          })}
        </section>
      </div>

      <Diff text={data.diff} truncated={data.diff_truncated} files={data.modified} />
    </>
  );
}
