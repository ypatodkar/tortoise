/* Where the context-retrieval results come from, and how their pages are addressed.

   In the Tortoise app the Flask backend serves them under /api and pages live under
   /context-retrieval/<change>. The standalone results site (vite.results.config.js, published to
   GitHub Pages) has no server: the reports are one static JSON file, each change is a gzipped JSON
   file read as is, and a change is addressed with ?change=<id> because a static host cannot route
   paths. */

export const STATIC = import.meta.env.VITE_RESULTS_STATIC === "1";
const ROOT = import.meta.env.BASE_URL || "/";

export const resultsUrl = STATIC ? `${ROOT}data/results.json` : "/api/benchmarks/context-retrieval";

/* One change's selections, from the given run. Resolves to the instance object. */
export async function loadChange(run, id, signal) {
  if (!STATIC) {
    const r = await fetch(`/api/benchmarks/context-retrieval/${run}/${encodeURIComponent(id)}`, { signal });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw Error(d.error || "This change could not be loaded.");
    return d.instance;
  }
  const r = await fetch(`${ROOT}data/inspect/${run}/${encodeURIComponent(id)}.json.gz`, { signal });
  if (!r.ok) throw Error("This change is not in the published results.");
  const bytes = new Uint8Array(await r.arrayBuffer());
  // A host may already have undone the gzip (Content-Encoding); gzip data starts with 1f 8b.
  const gz = bytes[0] === 0x1f && bytes[1] === 0x8b;
  const text = gz
    ? await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"))).text()
    : new TextDecoder().decode(bytes);
  return JSON.parse(text);
}

/* The page's own path, and the change it shows. */
export const BASE = STATIC ? ROOT : "/context-retrieval";

export function changeFromUrl() {
  if (STATIC) return new URLSearchParams(location.search).get("change") || null;
  return decodeURIComponent(location.pathname.slice(BASE.length + 1)) || null;
}

export function pageHref(id, query) {
  if (STATIC) {
    if (id) query.set("change", id);
    const s = query.toString();
    return BASE + (s ? "?" + s : "");
  }
  const s = query.toString();
  return (id ? `${BASE}/${encodeURIComponent(id)}` : BASE) + (s ? "?" + s : "");
}
