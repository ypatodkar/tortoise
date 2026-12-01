import React from "react";
import { RefreshCw, Trash2 } from "lucide-react";

export default function RelationalIndex({ state, busy, maintain }) {
  const p = state.publication;
  return (
    <section className="rg-index">
      <div className="rg-section-title">
        <h3>Snapshot index</h3>
        <button
          className="lx-secondary"
          disabled={busy}
          onClick={() => maintain("refresh")}
        >
          <RefreshCw />
          Refresh graph
        </button>
      </div>
      <dl className="rg-metrics">
        {[
          ["Symbols", p.symbols.toLocaleString()],
          ["References", p.references.toLocaleString()],
          ["Indexed files", p.files],
          ["Last build or refresh", (p.duration_ms / 1000).toFixed(2) + " s"],
        ].map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      <div className="rg-breakdowns">
        {[
          ["Reference resolution", p.resolutions],
          ["Relationship types", p.relationships],
        ].map(([title, counts]) => (
          <section key={title}>
            <h4>{title}</h4>
            <dl>
              {Object.entries(counts).map(([key, n]) => (
                <div key={key}>
                  <dt>{key.toLowerCase()}</dt>
                  <span aria-hidden="true">
                    <i
                      style={{
                        width:
                          (100 * n) / Math.max(1, ...Object.values(counts)) +
                          "%",
                      }}
                    />
                  </span>
                  <dd>{n.toLocaleString()}</dd>
                </div>
              ))}
            </dl>
          </section>
        ))}
      </div>
      <p className="rg-muted">
        Snapshot data · {(p.payload_bytes / 1048576).toFixed(2)} MiB &nbsp; /
        &nbsp; Repository database ·{" "}
        {(state.repository_bytes / 1048576).toFixed(2)} MiB
      </p>
      <details className="rg-removal">
        <summary>Remove this index</summary>
        <p>
          Delete the graph for this snapshot. Your source and saved evaluation
          cases stay available.
        </p>
        <button
          className="lx-danger"
          disabled={busy}
          onClick={() => maintain("delete")}
        >
          <Trash2 />
          Delete graph
        </button>
      </details>
    </section>
  );
}
