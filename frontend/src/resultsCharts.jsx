import React, { createContext, useCallback, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { CheckCircle2, Equal, FlaskConical, Split, Table2, ChartScatter } from "lucide-react";
import { EVIDENCE } from "./resultsModel";
import { TERMS } from "./resultsGlossary";

/* -- Sizing --------------------------------------------------------------------------------- */

export function useWidth(initial = 640) {
  const ref = useRef(null);
  const [width, setWidth] = useState(initial);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    setWidth(el.clientWidth || initial);
    const ro = new ResizeObserver(([e]) => setWidth(Math.round(e.contentRect.width) || initial));
    ro.observe(el);
    return () => ro.disconnect();
  }, [initial]);
  return [ref, width];
}

export const linear = (d0, d1, r0, r1) => (v) => r0 + ((v - d0) / (d1 - d0 || 1)) * (r1 - r0);
export const logScale = (d0, d1, r0, r1) => {
  const a = Math.log10(d0),
    b = Math.log10(d1);
  return (v) => r0 + ((Math.log10(Math.max(v, d0)) - a) / (b - a)) * (r1 - r0);
};

/* -- One tooltip for the whole page --------------------------------------------------------- */

const TipContext = createContext(null);

export function TipProvider({ children }) {
  const [tip, setTip] = useState(null);
  const box = useRef(null);
  const [pos, setPos] = useState({ left: 0, top: 0 });

  useLayoutEffect(() => {
    if (!tip || !box.current) return;
    const w = box.current.offsetWidth,
      h = box.current.offsetHeight;
    let left = tip.x + 14,
      top = tip.y + 14;
    if (left + w > innerWidth - 8) left = Math.max(8, tip.x - w - 14);
    if (top + h > innerHeight - 8) top = Math.max(8, tip.y - h - 14);
    setPos({ left, top });
  }, [tip]);

  useEffect(() => {
    const hide = () => setTip(null);
    const key = (e) => e.key === "Escape" && hide();
    addEventListener("scroll", hide, { passive: true });
    addEventListener("keydown", key);
    return () => {
      removeEventListener("scroll", hide);
      removeEventListener("keydown", key);
    };
  }, []);

  const api = useRef({
    at: (x, y, content) => setTip({ x, y, content }),
    from: (el, content) => {
      const r = el.getBoundingClientRect();
      setTip({ x: r.left + Math.min(r.width, 40), y: r.bottom, content });
    },
    hide: () => setTip(null),
  }).current;

  return (
    <TipContext.Provider value={api}>
      {children}
      {tip && (
        <div ref={box} className="cr-tip" style={pos} role="tooltip">
          <TipBody content={tip.content} />
        </div>
      )}
    </TipContext.Provider>
  );
}

function TipBody({ content }) {
  if (typeof content === "string") return <p>{content}</p>;
  const { title, rows = [], note } = content;
  return (
    <>
      {title && <div className="cr-tip-title">{title}</div>}
      {rows.map((r, i) => (
        <div key={i} className="cr-tip-row">
          {r.tone && <i className={`cr-key cr-key-${r.shape || "line"} cr-fill-${r.tone}`} aria-hidden="true" />}
          <b>{r.value}</b>
          <span>{r.label}</span>
        </div>
      ))}
      {note && <p className="cr-tip-note">{note}</p>}
    </>
  );
}

export const useTip = () => useContext(TipContext);

/* Spread onto any focusable mark: hover and keyboard focus show the same content. */
export function useTipProps() {
  const tip = useTip();
  return useCallback(
    (content, label) => ({
      tabIndex: 0,
      "aria-label": label,
      onPointerMove: (e) => tip.at(e.clientX, e.clientY, content),
      onPointerLeave: tip.hide,
      onFocus: (e) => tip.from(e.currentTarget, content),
      onBlur: tip.hide,
    }),
    [tip],
  );
}

/* -- Glossary terms ------------------------------------------------------------------------- */

export function Term({ k, children, def }) {
  const tip = useTip();
  const id = useId();
  const t = def || TERMS[k];
  if (!t) return children;
  const content = { title: t.term, note: t.text };
  return (
    <>
      <button
        type="button"
        className="cr-term"
        aria-describedby={id}
        onPointerEnter={(e) => tip.from(e.currentTarget, content)}
        onPointerLeave={tip.hide}
        onFocus={(e) => tip.from(e.currentTarget, content)}
        onBlur={tip.hide}
        onClick={(e) => tip.from(e.currentTarget, content)}
      >
        {children || t.term}
      </button>
      <span id={id} className="cr-sr">
        {t.text}
      </span>
    </>
  );
}

/* -- Evidence badge ------------------------------------------------------------------------- */

const BADGE_ICON = { confirmed: CheckCircle2, tie: Equal, mixed: Split, exploratory: FlaskConical };

export function Evidence({ kind, n, children }) {
  const Icon = BADGE_ICON[kind];
  const e = EVIDENCE[kind];
  return (
    <span className={`cr-badge cr-badge-${kind}`} title={e.text}>
      <Icon aria-hidden="true" />
      {e.label}
      {n != null && <span className="cr-badge-n">n = {n.toLocaleString("en-US")}</span>}
      {children}
    </span>
  );
}

/* -- Controls ------------------------------------------------------------------------------- */

export function Seg({ label, value, onChange, options, hideLabel }) {
  return (
    <div className="cr-seg" role="group" aria-label={label}>
      {!hideLabel && <span className="cr-seg-label">{label}</span>}
      <div>
        {options.map(([k, text, title]) => (
          <button
            key={k}
            type="button"
            aria-pressed={k === value}
            title={title}
            aria-label={typeof text === "string" ? undefined : title}
            onClick={() => onChange(k)}
          >
            {text}
          </button>
        ))}
      </div>
    </div>
  );
}

/* -- Panel with a chart / table toggle ------------------------------------------------------ */

export function Panel({ id, title, question, lede, badge, controls, table, foot, children, tight }) {
  const [view, setView] = useState("chart");
  return (
    <section className="cr-panel" id={id} aria-labelledby={id + "-h"}>
      <header className="cr-panel-head">
        <div className="cr-panel-titles">
          {question && <p className="cr-q">{question}</p>}
          <h2 id={id + "-h"}>{title}</h2>
          {lede && <div className="cr-lede">{lede}</div>}
        </div>
        <div className="cr-panel-side">
          {badge}
          {table && (
            <div className="cr-viewtoggle" role="group" aria-label={`${title}: view as`}>
              <button type="button" aria-pressed={view === "chart"} onClick={() => setView("chart")}>
                <ChartScatter aria-hidden="true" /> Chart
              </button>
              <button type="button" aria-pressed={view === "table"} onClick={() => setView("table")}>
                <Table2 aria-hidden="true" /> Table
              </button>
            </div>
          )}
        </div>
      </header>
      {controls && <div className="cr-panel-controls">{controls}</div>}
      <div className={"cr-panel-body" + (tight ? " cr-tight" : "")}>{view === "table" && table ? <div className="cr-tablewrap">{table}</div> : children}</div>
      {foot && <footer className="cr-panel-foot">{foot}</footer>}
    </section>
  );
}

/* A key for the legend: swatch for bars and areas, short line for lines, dot for dots. */
export function Key({ tone, shape = "rect", children }) {
  return (
    <span className="cr-legend-item">
      <i className={`cr-key cr-key-${shape} cr-fill-${tone}`} aria-hidden="true" />
      {children}
    </span>
  );
}

/* Sortable table head. */
export function SortTable({ columns, rows, initial, rowKey, rowClass, caption }) {
  const [sort, setSort] = useState(initial || { key: columns.find((c) => c.value)?.key, desc: true });
  const col = columns.find((c) => c.key === sort.key);
  const shown = col?.value
    ? [...rows].sort((a, b) => {
        const x = col.value(a),
          y = col.value(b);
        if (x == null && y == null) return 0;
        if (x == null) return 1;
        if (y == null) return -1;
        return (x < y ? -1 : x > y ? 1 : 0) * (sort.desc ? -1 : 1);
      })
    : rows;
  return (
    <table className="cr-table">
      {caption && <caption className="cr-sr">{caption}</caption>}
      <thead>
        <tr>
          {columns.map((c) => (
            <th
              key={c.key}
              scope="col"
              className={c.left ? "cr-left" : undefined}
              aria-sort={sort.key === c.key ? (sort.desc ? "descending" : "ascending") : undefined}
            >
              {c.value ? (
                <button type="button" onClick={() => setSort({ key: c.key, desc: sort.key === c.key ? !sort.desc : !c.ascending })}>
                  {c.label}
                  <span aria-hidden="true" className="cr-sortmark">
                    {sort.key === c.key ? (sort.desc ? "↓" : "↑") : ""}
                  </span>
                </button>
              ) : (
                c.label
              )}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {shown.map((r, i) => (
          <tr key={rowKey ? rowKey(r) : i} className={rowClass?.(r)}>
            {columns.map((c, j) =>
              j === 0 ? (
                <th key={c.key} scope="row" className="cr-left">
                  {c.render ? c.render(r) : c.value?.(r)}
                </th>
              ) : (
                <td key={c.key} className={c.left ? "cr-left" : undefined}>
                  {c.render ? c.render(r) : c.value?.(r)}
                </td>
              ),
            )}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
