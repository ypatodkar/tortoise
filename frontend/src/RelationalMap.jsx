import React, { useEffect, useId, useRef, useState } from "react";
import { Braces, CircleHelp, CornerDownRight } from "lucide-react";

export const verbs = {
  CALLS: "calls",
  IMPORTS: "imports",
  EXPORTS: "exports",
  DEFINES: "defines",
  CONTAINS: "contains",
  REFERENCES: "references",
  INHERITS: "inherits from",
};

const inverseVerbs = {
  CALLS: "is called by",
  IMPORTS: "is imported by",
  EXPORTS: "is exported by",
  DEFINES: "is defined by",
  CONTAINS: "is contained in",
  REFERENCES: "is referenced by",
  INHERITS: "is a base of",
};

export function RelationshipPath({ data, steps }) {
  const symbols = new Map(
    [data.selected, ...data.nodes].map((n) => [n.id, n.qualified]),
  );
  const edges = new Map(data.matches.map((m) => [m.edge.id, m.edge]));
  let current = data.selected.id;
  return (
    <div className="rg-path" aria-label="Relationship path">
      <strong>{data.selected.qualified}</strong>
      {steps.map((id) => {
        const e = edges.get(id);
        const forward = e.src === current;
        current = forward ? e.dst : e.src;
        return (
          <React.Fragment key={id}>
            <span>{(forward ? verbs : inverseVerbs)[e.type]}</span>
            <strong>{symbols.get(current) || e.evidence}</strong>
          </React.Fragment>
        );
      })}
    </div>
  );
}

export default function RelationalMap({ data, select, inspect }) {
  const viewport = useRef(null);
  const [pathNode, setPathNode] = useState(null);
  const marker = useId().replace(/:/g, "");
  const [width, setWidth] = useState(700);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) =>
      setWidth(entry.contentRect.width),
    );
    observer.observe(viewport.current);
    return () => observer.disconnect();
  }, []);
  const { selected, matches, nodes } = data;
  const byId = new Map([selected, ...nodes].map((n) => [n.id, n]));
  const positions = new Map([[selected.id, { level: 0, row: 0 }]]);
  const layers = [1],
    links = [],
    seen = new Set();
  // Place each symbol once at its shortest distance. Multiple call sites share a line;
  // the list keeps the individual evidence edges. Dangling sites keep distinct nodes.
  for (const m of matches) {
    const e = m.edge,
      end = e.dst || e.id,
      other = m.node_id || e.id;
    if (!positions.has(other)) {
      const level = byId.get(other)?.distance ?? m.distance;
      const row = layers[level] || 0;
      positions.set(other, {
        level,
        row,
        edge: e,
        steps: byId.get(other)?.relationship_path || m.relationship_path,
      });
      layers[level] = row + 1;
    }
    const signature = JSON.stringify([e.src, end, e.type, e.status]);
    if (!seen.has(signature)) {
      seen.add(signature);
      links.push({ ...e, end });
    }
  }
  const inspected = positions.get(pathNode);
  const compact = width < 480,
    cardW = compact
      ? Math.max(104, Math.floor((width - 62) / 2))
      : Math.min(222, Math.floor(width * 0.34));
  const margin = compact ? 10 : 26,
    gap = compact
      ? 32
      : Math.max(62, Math.min(150, width - 2 * margin - 2 * cardW));
  const canvasW = Math.max(
    width,
    2 * margin + layers.length * cardW + (layers.length - 1) * gap,
  );
  const x0 = (canvasW - layers.length * cardW - (layers.length - 1) * gap) / 2;
  const pitch = 84;
  const height = Math.max(190, Math.max(...layers) * pitch + 24);
  function at(id) {
    const p = positions.get(id);
    return {
      x: x0 + p.level * (cardW + gap),
      y:
        Math.min(120, (height - layers[p.level] * pitch) / 2) +
        p.row * pitch +
        12,
    };
  }
  function path(e) {
    const a = at(e.src),
      b = at(e.end),
      forward = b.x > a.x;
    if (e.src === e.end)
      return `M${a.x + cardW - 30} ${a.y} c0 -26 -54 -26 -54 0`;
    if (a.x === b.x)
      return `M${a.x} ${a.y + 25} C${a.x - 20} ${a.y + 25},${a.x - 20} ${b.y + 25},${b.x} ${b.y + 25}`;
    const x1 = a.x + (forward ? cardW : 0),
      x2 = b.x + (forward ? 0 : cardW),
      mid = (x1 + x2) / 2;
    return `M${x1} ${a.y + 25} C${mid} ${a.y + 25},${mid} ${b.y + 25},${x2} ${b.y + 25}`;
  }
  return (
    <>
      <div
        className="rg-map-scroll"
        ref={viewport}
        aria-label="Directed symbol graph"
      >
        <div className="rg-map-canvas" style={{ width: canvasW, height }}>
          <svg width={canvasW} height={height} aria-hidden="true">
            <defs>
              <marker
                id={marker}
                markerWidth="8"
                markerHeight="8"
                refX="7"
                refY="4"
                orient="auto"
              >
                <path d="M0 0 L8 4 L0 8 Z" fill="#8974ab" />
              </marker>
            </defs>
            {links.map((e) => (
              <g key={e.id}>
                <path
                  className="rg-hit-path"
                  d={path(e)}
                  onClick={() => inspect(e)}
                >
                  <title>Inspect connection · {e.evidence}</title>
                </path>
                <path
                  pointerEvents="none"
                  d={path(e)}
                  fill="none"
                  stroke="#9986b3"
                  strokeWidth="1.5"
                  strokeDasharray={e.status === "resolved" ? undefined : "4 4"}
                  markerEnd={"url(#" + marker + ")"}
                >
                  <title>
                    {verbs[e.type]} · {e.status}
                  </title>
                </path>
                {!compact && at(e.src).x !== at(e.end).x && (
                  <text
                    className="rg-line-label"
                    textAnchor="middle"
                    x={(at(e.src).x + at(e.end).x + cardW) / 2}
                    y={(at(e.src).y + at(e.end).y) / 2 + 20}
                  >
                    {verbs[e.type]}
                  </text>
                )}
              </g>
            ))}
          </svg>
          {[...positions].map(([id, p]) => {
            const n = byId.get(id),
              seed = id === selected.id,
              e = p.edge,
              { x, y } = at(id);
            const name = n?.name || e.evidence,
              sub = n ? n.path.split("/").pop() + ":" + n.start_line : e.status;
            return (
              <div
                key={id}
                className="rg-map-position"
                style={{ left: x, top: y, width: cardW }}
              >
                <button
                  className={
                    "rg-map-node " + (seed ? "focus" : n ? "target" : "unknown")
                  }
                  title={
                    n
                      ? n.qualified +
                        " · " +
                        n.path +
                        " · " +
                        (seed ? "View source" : "Explore symbol")
                      : "Inspect " + e.evidence
                  }
                  aria-label={
                    n
                      ? seed
                        ? "View source for " + n.qualified
                        : "Explore " + n.qualified
                      : "Inspect " + e.evidence
                  }
                  onClick={() => (n ? select(n) : inspect(e))}
                >
                  {seed ? <Braces /> : n ? <CornerDownRight /> : <CircleHelp />}
                  <span>
                    <strong>{name}</strong>
                    <small>{sub}</small>
                  </span>
                </button>
                {seed ? (
                  <span className="rg-hop-root">Starting symbol</span>
                ) : (
                  <button
                    className="rg-hop"
                    aria-label={"Show path to " + (n?.qualified || name)}
                    aria-pressed={pathNode === id}
                    onClick={() => setPathNode(pathNode === id ? null : id)}
                  >
                    {p.level === 1
                      ? "Direct · 1 hop"
                      : "Indirect · " + p.level + " hops"}{" "}
                    <span aria-hidden="true">›</span>
                  </button>
                )}
              </div>
            );
          })}
        </div>
      </div>
      {inspected?.steps && (
        <section className="rg-path-panel" aria-label="Symbol path">
          <h4>
            Path from the starting symbol · {inspected.level}{" "}
            {inspected.level === 1 ? "hop" : "hops"}
          </h4>
          <RelationshipPath data={data} steps={inspected.steps} />
        </section>
      )}
    </>
  );
}
