import React, { useEffect, useState } from "react";
import { CheckCheck, Plus, Save } from "lucide-react";
import { lexicalRequest as api } from "./lexicalApi";
const target = () => ({ path: "", qualified: "", start_line: "" });
const location = (n) => ({
  path: n.path,
  qualified: n.qualified,
  start_line: n.start_line,
});
const modes = {
  definitions: "Definitions in a file",
  get_callers: "Callers",
  get_callees: "Callees",
  get_dependencies: "Dependencies",
  resolution: "Reference resolution",
};
const states = ["resolved", "inferred", "ambiguous", "external", "unresolved"];
function Location({ value, onChange }) {
  return (
    <div className="lx-formgrid">
      {[
        ["path", "File path"],
        ["qualified", "Qualified symbol"],
        ["start_line", "Line (optional)"],
      ].map(([key, label]) => (
        <label key={key}>
          {label}
          <input
            required={key !== "start_line"}
            type={key === "start_line" ? "number" : "text"}
            min={key === "start_line" ? 1 : undefined}
            value={value[key]}
            onChange={(e) => onChange({ ...value, [key]: e.target.value })}
          />
        </label>
      ))}
    </div>
  );
}
export default function RelationalJudgments({ url, selected, site }) {
  const [editing, setEditing] = useState(Boolean(site));
  const [cases, setCases] = useState(null),
    [mode, setMode] = useState(site ? "resolution" : "definitions"),
    [label, setLabel] = useState(""),
    [kind, setKind] = useState("function"),
    [path, setPath] = useState(selected?.path || ""),
    [expected, setExpected] = useState([
      { ...target(), path: selected?.path || "" },
    ]),
    [status, setStatus] = useState(""),
    [metrics, setMetrics] = useState(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  useEffect(() => {
    const c = new AbortController();
    api(url, { action: "judgments" }, c.signal)
      .then((d) => setCases(d.cases))
      .catch((e) => {
        if (!c.signal.aborted) setError(e.message);
      });
    return () => c.abort();
  }, [url]);
  const normalize = (t) => ({
    path: t.path,
    qualified: t.qualified,
    ...(t.start_line ? { start_line: Number(t.start_line) } : {}),
  });
  async function save(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const data = { label, mode };
      if (mode === "resolution") {
        data.site = site;
        data.status = status;
        if (["resolved", "inferred"].includes(status))
          data.target = normalize(expected[0] || target());
      } else {
        if (mode === "definitions") Object.assign(data, { kind, path });
        else data.anchor = location(selected);
        data.expected = expected.map(normalize);
      }
      await api(url, { action: "save_judgment", case: data });
      setCases((await api(url, { action: "judgments" })).cases);
      setMetrics(null);
      setNotice("Case saved.");
      setEditing(false);
      setLabel("");
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function evaluate() {
    setBusy(true);
    setError("");
    try {
      setMetrics(await api(url, { action: "evaluate" }));
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const pct = (v) => (v == null ? "—" : (v * 100).toFixed(1) + "%");
  return (
    <div className="rg-evaluation">
      {!editing && (
        <div className="rg-section-title">
          <div>
            <h3>Evaluation cases</h3>
            <p>
              Check the graph against definitions and relationships you have
              verified.
            </p>
          </div>
          {cases?.length > 0 && (
            <button
              className="lx-secondary"
              onClick={() => {
                setEditing(true);
                setNotice("");
              }}
            >
              <Plus />
              New case
            </button>
          )}
        </div>
      )}
      {editing && (
        <form className="lx-editor" onSubmit={save}>
          <div className="rg-section-title">
            <h3>New evaluation case</h3>
            <button
              className="lx-link"
              type="button"
              onClick={() => setEditing(false)}
            >
              Cancel
            </button>
          </div>
          <div className="lx-formgrid">
            <label>
              Case name
              <input
                required
                value={label}
                maxLength={200}
                onChange={(e) => setLabel(e.target.value)}
              />
            </label>
            <label>
              Judgment type
              <select
                value={mode}
                onChange={(e) => {
                  setMode(e.target.value);
                  setNotice("");
                }}
              >
                {Object.entries(modes).map(([k, v]) => (
                  <option
                    key={k}
                    value={k}
                    disabled={
                      k === "resolution"
                        ? !site
                        : k !== "definitions" && !selected
                    }
                  >
                    {v}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {mode === "definitions" ? (
            <div className="lx-formgrid">
              <label>
                File to evaluate
                <input
                  required
                  value={path}
                  onChange={(e) => setPath(e.target.value)}
                />
              </label>
              <label>
                Definition type
                <select value={kind} onChange={(e) => setKind(e.target.value)}>
                  {[
                    "function",
                    "class",
                    "method",
                    "variable",
                    "import",
                    "parameter",
                    "module",
                    "component",
                  ].map((x) => (
                    <option key={x}>{x}</option>
                  ))}
                </select>
              </label>
            </div>
          ) : mode === "resolution" ? (
            <>
              <p>
                {site?.type} · {site?.evidence} · {site?.path} at byte{" "}
                {site?.start_byte}
              </p>
              <label>
                Expected status
                <select
                  required
                  value={status}
                  onChange={(e) => setStatus(e.target.value)}
                >
                  <option value="">Choose</option>
                  {states.map((x) => (
                    <option key={x}>{x}</option>
                  ))}
                </select>
              </label>
            </>
          ) : (
            <p>
              Selected symbol · {selected?.qualified} · {selected?.path}
            </p>
          )}
          {mode !== "resolution" ? (
            <>
              <small>
                List every expected symbol for this case. An empty list means
                you expect zero results.
              </small>
              {expected.map((t, i) => (
                <fieldset key={i}>
                  <legend>Expected symbol {i + 1}</legend>
                  <Location
                    value={t}
                    onChange={(v) =>
                      setExpected((a) => a.map((x, j) => (j === i ? v : x)))
                    }
                  />
                  <button
                    className="lx-link"
                    type="button"
                    onClick={() =>
                      setExpected((a) => a.filter((_, j) => i !== j))
                    }
                  >
                    Remove
                  </button>
                </fieldset>
              ))}
              <button
                className="lx-secondary"
                type="button"
                onClick={() =>
                  setExpected([
                    ...expected,
                    {
                      ...target(),
                      path:
                        mode === "definitions" ? path : selected?.path || "",
                    },
                  ])
                }
              >
                <Plus />
                Add expected symbol
              </button>
            </>
          ) : (
            ["resolved", "inferred"].includes(status) && (
              <fieldset>
                <legend>Expected target</legend>
                <Location
                  value={expected[0] || target()}
                  onChange={(v) => setExpected([v])}
                />
              </fieldset>
            )
          )}
          <button className="lx-primary" disabled={busy}>
            <Save />
            {(cases || []).some((c) => c.label === label)
              ? "Update case"
              : "Save case"}
          </button>
        </form>
      )}
      {notice && <p role="status">{notice}</p>}
      {error && (
        <p role="alert" className="lx-error">
          {error}
        </p>
      )}
      {!editing && cases?.length > 0 && (
        <div className="lx-row">
          <h3>
            {cases.length} saved {cases.length === 1 ? "case" : "cases"}
          </h3>
          <button
            className="lx-secondary"
            disabled={!cases.length || busy}
            onClick={evaluate}
          >
            Run evaluation
          </button>
        </div>
      )}
      {!editing && !cases && !error && <p role="status">Loading cases…</p>}
      {!editing && cases?.length === 0 && (
        <section className="rg-blank">
          <CheckCheck />
          <h4>No evaluation cases yet</h4>
          <p>
            Add a symbol or relationship with a known result to measure graph
            accuracy.
          </p>
          <button
            className="lx-primary"
            onClick={() => {
              setEditing(true);
              setNotice("");
            }}
          >
            <Plus />
            Create first case
          </button>
        </section>
      )}
      {!editing && cases?.length > 0 && (
        <div className="rg-case-list">
          {cases.map((c) => (
            <div key={c.label}>
              <CheckCheck size={16} />
              <strong>{c.label}</strong>
              <small>{modes[c.mode]}</small>
            </div>
          ))}
        </div>
      )}
      {!editing && metrics && (
        <div className="lx-admin-card">
          <dl className="lx-stats">
            {[
              ["Symbol precision", metrics.symbols.precision],
              ["Symbol recall", metrics.symbols.recall],
              ["Relationship precision", metrics.relationships.precision],
              ["Relationship recall", metrics.relationships.recall],
              ["Resolution accuracy", metrics.resolution_accuracy],
              ["Resolution coverage", metrics.resolution_coverage],
            ].map(([k, v]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd>{pct(v)}</dd>
              </div>
            ))}
          </dl>
          <p>Mean graph lookup · {metrics.latency_ms.toFixed(2)} ms</p>
        </div>
      )}
    </div>
  );
}
