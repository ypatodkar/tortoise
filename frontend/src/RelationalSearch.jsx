import React, { useEffect, useId, useRef, useState } from "react";
import { Braces, Search, X } from "lucide-react";
import { lexicalRequest as api } from "./lexicalApi";

export default function RelationalSearch({ endpoint, starts, select }) {
  const [q, setQ] = useState(""),
    [open, setOpen] = useState(false),
    [index, setIndex] = useState(-1);
  const [response, setResponse] = useState(null);
  const term = q.trim(),
    id = useId(),
    input = useRef(null);
  const options = term
    ? response?.term === term
      ? response.nodes
      : []
    : starts;
  const error = term && response?.term === term && response.error;
  useEffect(() => {
    if (!open || !term) return;
    const c = new AbortController();
    const timer = setTimeout(
      () =>
        api(
          endpoint,
          { action: "query", operation: "find_symbol", query: term, limit: 18 },
          c.signal,
        )
          .then((d) => {
            if (!c.signal.aborted) setResponse({ term, nodes: d.nodes });
          })
          .catch((e) => {
            if (!c.signal.aborted)
              setResponse({ term, nodes: [], error: e.message });
          }),
      130,
    );
    return () => {
      clearTimeout(timer);
      c.abort();
    };
  }, [endpoint, term, open]);
  useEffect(() => {
    if (index >= 0)
      document.getElementById(id + index)?.scrollIntoView({ block: "nearest" });
  }, [id, index]);
  function pick(n) {
    select(n);
    setQ("");
    setOpen(false);
    setIndex(-1);
    input.current.focus();
  }
  return (
    <div
      className="rg-search"
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false);
      }}
    >
      <div className="rg-search-field">
        <Search size={18} />
        <input
          ref={input}
          role="combobox"
          aria-autocomplete="list"
          aria-controls={id}
          aria-expanded={open}
          aria-activedescendant={open && index >= 0 ? id + index : undefined}
          aria-label="Find a symbol or file"
          placeholder="Find a function, class, or file…"
          maxLength={512}
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setIndex(-1);
            setOpen(true);
          }}
          onClick={() => setOpen(true)}
          onFocus={() => setOpen(true)}
          onKeyDown={(e) => {
            if (e.key === "Escape" && open) {
              e.preventDefault();
              e.stopPropagation();
              setOpen(false);
            }
            if (["ArrowDown", "ArrowUp"].includes(e.key)) {
              e.preventDefault();
              setOpen(true);
              setIndex((i) =>
                options.length
                  ? (i + (e.key === "ArrowDown" ? 1 : -1) + options.length) %
                    options.length
                  : -1,
              );
            }
            if (e.key === "Enter" && open && options.length) {
              e.preventDefault();
              pick(options[Math.max(0, index)] || options[0]);
            }
          }}
        />
        {q && (
          <button
            aria-label="Clear search"
            onClick={() => {
              setQ("");
              setIndex(-1);
              input.current.focus();
            }}
          >
            <X size={14} />
          </button>
        )}
      </div>
      {open && (
        <div className="rg-popup">
          <div className="rg-popup-label">
            {term ? "Matching symbols" : "Suggested starting points"}
          </div>
          <div role="listbox" aria-label="Symbols" id={id}>
            {options.map((n, i) => (
              <div
                id={id + i}
                key={n.id}
                role="option"
                aria-selected={index === i}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => pick(n)}
              >
                <Braces size={15} />
                <span>
                  <strong>{n.qualified}</strong>
                  <small>
                    {n.path} · line {n.start_line}
                  </small>
                </span>
                <em>{n.kind}</em>
              </div>
            ))}
          </div>
          {!options.length && (
            <p role="status">
              {error ||
                (term && response?.term !== term
                  ? "Searching…"
                  : term
                    ? "No symbols found. Try a file name or a shorter symbol name."
                    : "No starting symbols available.")}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
