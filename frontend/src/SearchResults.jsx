import React, { useState } from "react";
import {
  FileCode2,
  X,
  CodeXml,
  BookmarkPlus,
  ChevronRight,
} from "lucide-react";
import { Dialog } from "./KnowledgeInspector";
import { corpora } from "./lexicalApi";
const resultNames = { ...corpora, Semantic: "Semantic search" };
export function SourceReader({ hit, close, label }) {
  return (
    <Dialog name="Source preview" close={close}>
      <div className="lx-reader lx">
        <header className="lx-row">
          <span className="lx-context">
            <FileCode2 />
            Source preview
          </span>
          <button
            className="lx-icon"
            onClick={close}
            aria-label="Close source preview"
          >
            <X />
          </button>
        </header>
        <h2>{hit.symbol || hit.path}</h2>
        <p className="lx-path">
          {hit.path} · Lines {hit.start_line}–{hit.end_line}
        </p>
        {hit.description && <p>{hit.description}</p>}
        <div className="lx-code">
          <div className="lx-row">
            <span>
              <CodeXml /> {hit.language}
            </span>
            <span>Original source</span>
          </div>
          <pre tabIndex={0}>{hit.original}</pre>
        </div>
        <dl className="lx-facts">
          {[
            ["Matched terms", hit.matching_terms],
            ["Keywords", hit.keywords],
            ["Identifiers", hit.identifiers],
          ]
            .filter(([, v]) => v?.length)
            .map(([k, v]) => (
              <React.Fragment key={k}>
                <dt>{k}</dt>
                <dd>{v.join(", ")}</dd>
              </React.Fragment>
            ))}
          <dt>{hit.semantic ? "Cosine similarity" : "BM25 score"}</dt>
          <dd>{hit.score.toPrecision(4)}</dd>
        </dl>
        <button className="lx-secondary" onClick={label}>
          <BookmarkPlus />
          Use in benchmark
        </button>
      </div>
    </Dialog>
  );
}
export function Results({ response, open }) {
  const compare = response.runs.length > 1;
  const [expanded, setExpanded] = useState({});
  return (
    <div className="lx-resultset">
      <header className="lx-row">
        <h3>Results for “{response.query}”</h3>
      </header>
      <div className={compare ? "lx-comparison" : "lx-single"}>
        {response.runs.map((run) => (
          <section
            className="lx-resultgroup"
            key={run.configuration}
            aria-label={resultNames[run.configuration]}
          >
            <header>
              <div>
                {compare && run.configuration !== "Semantic" && (
                  <b className={"lx-letter lx-" + run.configuration}>
                    {run.configuration}
                  </b>
                )}
                <strong>{resultNames[run.configuration]}</strong>
              </div>
              <small>
                {run.results.length}{" "}
                {run.results.length === 1 ? "match" : "matches"} ·{" "}
                {run.latency_ms.toFixed(1)} ms
              </small>
            </header>
            {run.results.length ? (
              <ol>
                {(compare && !expanded[run.configuration]
                  ? run.results.slice(0, 3)
                  : run.results
                ).map((hit, i) => (
                  <li key={hit.chunk_id}>
                    <button
                      className="lx-hit"
                      onClick={() =>
                        open({
                          ...hit,
                          semantic: run.configuration === "Semantic",
                          searchQuery: response.query,
                        })
                      }
                    >
                      <span className="lx-rank">{i + 1}</span>
                      <span>
                        <strong>{hit.symbol || hit.path}</strong>
                        <small>
                          {hit.path} · L{hit.start_line}–{hit.end_line}
                        </small>
                        {run.configuration === "Semantic" && (
                          <small>Cosine {hit.score.toFixed(4)}</small>
                        )}
                        {hit.description && (
                          <span className="lx-excerpt">{hit.description}</span>
                        )}
                      </span>
                      <ChevronRight className="lx-tail" />
                    </button>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="lx-nohits">
                No matches. Try a shorter phrase or a different search method.
              </p>
            )}
            {compare && run.results.length > 3 && (
              <button
                className="lx-more"
                aria-expanded={Boolean(expanded[run.configuration])}
                onClick={() =>
                  setExpanded((old) => ({
                    ...old,
                    [run.configuration]: !old[run.configuration],
                  }))
                }
              >
                {expanded[run.configuration]
                  ? "Show top 3"
                  : "Show all " + run.results.length + " matches"}
              </button>
            )}
          </section>
        ))}
      </div>
    </div>
  );
}
