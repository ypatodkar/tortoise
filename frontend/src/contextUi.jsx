import React from "react";

export const score = (v) => (v == null ? "—" : v.toFixed(2));
export const percent = (v) => (v == null ? "—" : Math.round(v * 100) + "%");
export const count = (v) => (v == null ? "—" : Math.round(v).toLocaleString());
export const money = (v) => (v == null ? "—" : v === 0 ? "Free" : "$" + v.toFixed(v < 0.01 ? 4 : 3));
export const duration = (ms) => (ms == null ? "—" : ms >= 1000 ? (ms / 1000).toFixed(1) + " s" : Math.round(ms) + " ms");
export const shortId = (id) => id.slice(-8);
export const interval = (ci) => (ci ? `[${ci[0].toFixed(2)}, ${ci[1].toFixed(2)}]` : "");
export const budgetName = (b, long) => (b === "auto" ? "Automatic" : `${+b / 1000}K${long ? " tokens" : ""}`);

export const scopes = {
  all: ["All files", ""],
  inside: ["Changed files", "inside_"],
  outside: ["Other files", "outside_"],
};

export const views = {
  context: {
    label: "Unchanged code",
    help: "The reviewer already has the changed functions, so only the other code they need counts.",
  },
  diff: {
    label: "Beyond the diff",
    help: "Only the diff lines are free. The rest of each changed function must be retrieved and uses budget.",
  },
  full: {
    label: "All relevant code",
    help: "Every relevant line counts and uses budget, including changed functions. This is how diffctx measures itself.",
  },
};

export const outcomes = [
  ["found", "Found"],
  ["missed_ranking", "Missed by ranking"],
  ["missed_discovery", "Missed by discovery"],
];

export function about(key) {
  if (key.startsWith("hybrid@")) return `Jev reranks the top ${key.split("@")[1]} RRF candidates`;
  return {
    ego: "Graph neighbours of the changed code",
    ppr: "Personalized PageRank over the code graph",
    bm25: "Keyword match between the diff and the code",
    diffctx: "diffctx as shipped: EGO over graph and BM25 discovery, its own packing",
    union: "EGO and BM25 rankings interleaved",
    semantic: "Local embedding similarity",
    bm25_semantic: "BM25 and semantic combined with RRF",
    aider: "Aider's repo-map ranking",
    rrf: "EGO, PPR and BM25 combined, no API",
    jev: "Jev scores every candidate",
  }[key];
}

export function Segments({ label, value, onChange, options }) {
  return (
    <div className="cx-control" role="group" aria-label={label}>
      <span>{label}</span>
      <div className="cx-segments">
        {options.map(([key, text, disabled, title]) => (
          <button key={key} type="button" aria-pressed={key === value} disabled={disabled} title={title} onClick={() => onChange(key)}>
            {text}
          </button>
        ))}
      </div>
    </div>
  );
}

export function BudgetControl({ report, value, onChange }) {
  return (
    <Segments
      label="Context budget"
      value={value}
      onChange={onChange}
      options={report.budgets.map((b) => [b, budgetName(b), false, budgetName(b, true)])}
    />
  );
}

/* A value bar with its 95% interval drawn as a thin band. */
export function Meter({ value, max = 1, format = score, ci }) {
  const at = (v) => (v == null || !max ? 0 : Math.max(0, Math.min(100, (v / max) * 100)));
  return (
    <div className="cx-meter" title={ci ? `95% interval ${interval(ci)}` : undefined}>
      <div aria-hidden="true">
        <i style={{ width: at(value) + "%" }} />
        {ci && <u style={{ left: at(ci[0]) + "%", width: Math.max(0.6, at(ci[1]) - at(ci[0])) + "%" }} />}
      </div>
      <b>{format(value)}</b>
    </div>
  );
}

export function Stack({ value, label, items = outcomes }) {
  if (!value) return <span className="cx-muted">—</span>;
  return (
    <div className="cx-stack" role="img" aria-label={items.map(([k, n]) => `${n} ${percent(value[k])}`).join(", ")}>
      {items.map(
        ([key, name]) =>
          value[key] > 0.0005 && (
            <i
              key={key}
              className={"cx-" + key}
              style={{ flexGrow: value[key] }}
              data-tip={`${label ? label + ": " : ""}${name.toLowerCase()} ${percent(value[key])}`}
            />
          ),
      )}
    </div>
  );
}

export function Legend({ items = outcomes }) {
  return (
    <div className="cx-legend">
      {items.map(([key, name]) => (
        <span key={key}>
          <i className={"cx-" + key} />
          {name}
        </span>
      ))}
    </div>
  );
}

/* Shade a cell by a 0–1 value. Text stays in the text color, so contrast holds. */
export const heat = (v) => (v == null ? {} : { "--a": (0.05 + 0.3 * v).toFixed(3) });
