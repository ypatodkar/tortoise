import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowDownWideNarrow,
  BookMarked,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  FlaskConical,
  FolderGit2,
  GitBranch,
  GitMerge,
  GitPullRequest,
  GitPullRequestClosed,
  Globe2,
  Layers,
  LayoutDashboard,
  LockKeyhole,
  LogOut,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import "./style.css";
import PullReview from "./PullReview";
import RepositoryIngestion from "./RepositoryIngestion";
import ContextRetrieval from "./ContextRetrieval";

const pageSize = 6;
const benchmarkPage = location.pathname === "/context-retrieval" || location.pathname.startsWith("/context-retrieval/");
const statuses = {
  open: ["Open", GitPullRequest],
  closed: ["Closed", GitPullRequestClosed],
  merged: ["Merged", GitMerge],
};
const notices = {
  setup: "Add your GitHub OAuth credentials to enable account connections.",
  invalid: "Your sign-in link expired. Please connect again.",
  cancelled: "GitHub sign-in was cancelled.",
  failed: "GitHub sign-in failed. Please try connecting again.",
};

function Github({ size = 17 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      aria-hidden="true"
      fill="currentColor"
    >
      <path d="M12 .8a11.2 11.2 0 0 0-3.54 21.83c.56.1.77-.24.77-.54v-2.08c-3.13.68-3.79-1.33-3.79-1.33-.51-1.3-1.25-1.64-1.25-1.64-1.02-.7.08-.69.08-.69 1.13.08 1.73 1.16 1.73 1.16 1 1.72 2.63 1.22 3.27.93.1-.73.4-1.22.72-1.5-2.5-.29-5.13-1.25-5.13-5.56 0-1.23.44-2.23 1.16-3.02-.12-.29-.5-1.43.11-2.98 0 0 .94-.3 3.08 1.15a10.7 10.7 0 0 1 5.6 0c2.14-1.45 3.08-1.15 3.08-1.15.61 1.55.23 2.69.11 2.98.72.79 1.16 1.8 1.16 3.02 0 4.32-2.63 5.27-5.14 5.55.4.35.76 1.03.76 2.08v3.08c0 .3.2.65.77.54A11.2 11.2 0 0 0 12 .8Z" />
    </svg>
  );
}

async function get(path, signal) {
  const r = await fetch(path, { signal });
  if (!r.headers.get("content-type")?.includes("application/json"))
    throw Error("The Python backend is unavailable. Start it and try again.");
  const body = await r.json();
  if (!r.ok) throw Error(body.error || "Could not load the dashboard.");
  return body;
}

function BranchArt() {
  const paths = [
    "M-30 161h116q13 0 23-10l49-49q10-10 24-10h107q10 0 20-10l84-84",
    "M5 210l74-74q9-9 23-9h65q12 0 23-11l59-59q9-9 22-9h59q12 0 23-11l48-48",
    "M58 195l40-40q10-10 23-10h97q12 0 22-10l48-48q9-9 22-9h98q10 0 20-10l36-36",
    "M-35 139h66q12 0 21-9l56-56q10-10 23-10h68q12 0 22-10l67-67",
    "M120 200l23-23q10-10 23-10h105q10 0 20-10l45-45q9-9 22-9h98",
  ];
  return (
    <svg
      className="branch-art"
      viewBox="0 0 440 180"
      preserveAspectRatio="xMidYMid slice"
      aria-hidden="true"
    >
      <defs>
        <pattern id="dots" width="13" height="13" patternUnits="userSpaceOnUse">
          <circle cx="3" cy="3" r=".85" fill="#b59cec" opacity=".35" />
        </pattern>
        <linearGradient id="line">
          <stop stopColor="#7759ae" />
          <stop offset=".65" stopColor="#c8adff" />
          <stop offset="1" stopColor="#8566ba" />
        </linearGradient>
      </defs>
      <rect width="100%" height="100%" fill="url(#dots)" />
      {paths.map((d, i) => (
        <path
          key={d}
          d={d}
          fill="none"
          stroke={i === 1 || i === 2 ? "url(#line)" : "#745d9a"}
          strokeWidth={i === 1 ? 3 : 1.8}
        />
      ))}
      {[
        [130, 64],
        [142, 127],
        [205, 92],
        [279, 48],
        [324, 78],
        [190, 145],
        [369, 103],
      ].map(([x, y], i) => (
        <g key={x}>
          <circle cx={x} cy={y} r="9" fill="#ac83ff" opacity=".13" />
          <circle
            cx={x}
            cy={y}
            r="4.2"
            fill="#392951"
            stroke={i % 2 ? "#e1d1ff" : "#ad8dda"}
            strokeWidth="2.4"
          />
        </g>
      ))}
    </svg>
  );
}

function Modal({ title, close, children }) {
  const ref = useRef(null);
  useEffect(() => {
    const d = ref.current;
    d.showModal();
    return () => d.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      onCancel={close}
      onClick={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <div className="modal-body">
        <div className="modal-title">
          <h2>{title}</h2>
          <button className="icon-btn" onClick={close} aria-label="Close">
            <X size={18} />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  );
}

function RepoPicker({
  repos,
  selected,
  choose,
  close,
  more,
  loadMore,
  busy,
  error,
}) {
  const [q, setQ] = useState("");
  const results = repos.filter((r) =>
    r.name.toLowerCase().includes(q.toLowerCase()),
  );
  return (
    <Modal title="Select repository" close={close}>
      <label className="search">
        <Search size={17} />
        <input
          autoFocus
          placeholder="Find a repository…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          aria-label="Find a repository"
        />
      </label>
      <div className="repo-list">
        {results.map((r) => (
          <button
            key={r.name}
            className={r.name === selected ? "chosen" : ""}
            onClick={() => choose(r)}
          >
            <BookMarked size={18} />
            <span>{r.name}</span>
            {r.name === selected && <Check size={16} />}
          </button>
        ))}
        {!results.length && <p>No matching repositories.</p>}
      </div>
      {error && <p role="alert">{error}</p>}
      {more && (
        <button className="btn" disabled={busy} onClick={loadMore}>
          {busy ? "Loading…" : "Load more repositories"}
        </button>
      )}
    </Modal>
  );
}

function Metric({ type, Icon, title, value, caption }) {
  return (
    <div className={"metric " + type}>
      <span className="metric-icon">
        <Icon size={20} />
      </span>
      <div className="metric-text">
        <div className="metric-label">{title}</div>
        <div className="metric-bottom">
          <b>{value == null ? "—" : value.toLocaleString()}</b>
          <span>{caption}</span>
        </div>
      </div>
    </div>
  );
}

function age(value) {
  const mins = Math.max(0, Math.floor((Date.now() - new Date(value)) / 60000));
  if (mins < 1) return "Just now";
  if (mins < 60) return mins + "m ago";
  if (mins < 1440) return Math.floor(mins / 60) + "h ago";
  if (mins < 43200) return Math.floor(mins / 1440) + "d ago";
  return new Date(value).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

function PullRow({ pr, onReview }) {
  const [text, Icon] = statuses[pr.state];
  const color = [...pr.author].reduce((n, c) => n + c.charCodeAt(0), 0) % 6;
  return (
    <tr>
      <td className="pr-cell">
        <span className={"row-glyph " + pr.state}>
          <Icon size={18} />
        </span>
        <div>
          <div className="pr-title">
            {pr.url ? (
              <a href={pr.url} target="_blank" rel="noreferrer">
                {pr.title}
              </a>
            ) : (
              pr.title
            )}
          </div>
          <div className="pr-meta">
            <span>#{pr.number}</span>
            {onReview && <button className="btn" onClick={() => onReview(pr)}>Review PR</button>}
            {pr.review_status && (
              <>
                <i />
                <span>{pr.review_status === "ready" ? "Ready for review" : "Webhook queued"}</span>
              </>
            )}
            {pr.label && (
              <>
                <i /> <span className="pr-label">{pr.label}</span>
              </>
            )}
          </div>
        </div>
      </td>
      <td>
        <span className={"status " + pr.state}>
          <i />
          {text}
        </span>
      </td>
      <td>
        <div className="author">
          {pr.avatar ? (
            <img src={pr.avatar} alt="" width="24" height="24" />
          ) : (
            <span className={"avatar tone" + color}>
              {pr.author.slice(0, 2).toUpperCase()}
            </span>
          )}
          {pr.author}
        </div>
      </td>
      <td className="updated">
        <time
          dateTime={pr.updated}
          title={new Date(pr.updated).toLocaleString()}
        >
          {age(pr.updated)}
        </time>
      </td>
    </tr>
  );
}

function App() {
  const [session, setSession] = useState(null),
    [repos, setRepos] = useState([]),
    [repo, setRepo] = useState(null);
  const [data, setData] = useState(null),
    [filter, setFilter] = useState("all"),
    [sort, setSort] = useState("updated"),
    [cursors, setCursors] = useState([""]);
  const [version, setVersion] = useState(0),
    [reload, setReload] = useState(0),
    [error, setError] = useState(""),
    [listError, setListError] = useState("");
  const [busy, setBusy] = useState(true),
    [modal, setModal] = useState(""),
    [repoPage, setRepoPage] = useState(1),
    [more, setMore] = useState(false),
    [loadingMore, setLoadingMore] = useState(false),
    [moreError, setMoreError] = useState("");
  const [notice, setNotice] = useState(
    () => notices[new URLSearchParams(location.search).get("connect")] || "",
  );
  const [reviewPR, setReviewPR] = useState(null);
  const demo = session && !session.user;
  const cursor = cursors.at(-1);
  const nextTrigger = useRef("initial_load");
  useEffect(() => {
    if (location.search.includes("connect="))
      history.replaceState(null, "", location.pathname);
  }, []);
  useEffect(() => {
    const ctl = new AbortController();
    setListError("");
    setBusy(true);
    (async () => {
      const s = await get("/api/session", ctl.signal);
      const trigger = reload ? "retry" : "initial_load";
      const result = await get(
        "/api/repos?" + new URLSearchParams({ mode: s.user ? "live" : "demo", trigger }),
        ctl.signal,
      );
      nextTrigger.current = trigger;
      setSession(s);
      setRepos(result.items);
      setRepo(result.items[0] || null);
      setMore(result.more);
      setRepoPage(1);
      setCursors([""]);
      if (!result.items.length) setBusy(false);
    })().catch((e) => {
      if (!ctl.signal.aborted) {
        setListError(e.message);
        setBusy(false);
      }
    });
    return () => ctl.abort();
  }, [reload]);
  useEffect(() => {
    if (!repo || !session) return;
    const ctl = new AbortController();
    setBusy(true);
    setError("");
    const query = new URLSearchParams({
      state: filter,
      sort,
      cursor,
      mode: session.user ? "live" : "demo",
      trigger: nextTrigger.current,
    });
    get(
      "/api/repos/" +
        repo.name.split("/").map(encodeURIComponent).join("/") +
        "/pulls?" +
        query,
      ctl.signal,
    )
      .then((result) => {
        setData(result);
        setBusy(false);
      })
      .catch((e) => {
        if (!ctl.signal.aborted) {
          setError(e.message);
          setBusy(false);
        }
      });
    return () => ctl.abort();
  }, [repo, session, filter, sort, cursor, version]);
  async function loadMore() {
    setLoadingMore(true);
    setMoreError("");
    try {
      const r = await get("/api/repos?mode=live&trigger=pagination&page=" + (repoPage + 1));
      setRepos((old) => [
        ...new Map(
          [...old, ...r.items].map((item) => [item.name, item]),
        ).values(),
      ]);
      setMore(r.more);
      setRepoPage(repoPage + 1);
    } catch (e) {
      setMoreError(e.message);
    } finally {
      setLoadingMore(false);
    }
  }
  function choose(r) {
    if (r.name !== repo?.name) {
      setData(null);
      setBusy(true);
      nextTrigger.current = "repo_switch";
      setRepo(r);
      setFilter("all");
      setCursors([""]);
    }
    setModal("");
  }
  function connect() {
    if (session?.configured) location.assign("/auth/login");
    else setModal("setup");
  }
  function refresh(trigger) {
    nextTrigger.current = trigger;
    if (listError || !repo) setReload((n) => n + 1);
    else setVersion((n) => n + 1);
  }
  async function logout() {
    try {
      const r = await fetch("/auth/logout", {
        method: "POST",
        headers: { "X-Tortoise": "1" },
      });
      if (!r.ok) throw Error();
      location.replace("/");
    } catch {
      setNotice("Could not disconnect. Try again.");
    }
  }
  const count = data?.counts;
  const total = count ? count.open + count.closed : null;
  const [owner, name] = (repo?.name || "").split("/");
  const err = listError || error;
  return (
    <>
      <header className="top">
        <div className="top-inner">
          <div className="branding">
            <span className="brand-mark">
              <GitBranch size={20} strokeWidth={2.6} />
            </span>
            Tortoise
          </div>
          <span className="nav-line" />
          <nav className="nav" aria-label="Main">
            <a href="/" aria-label="Dashboard" aria-current={benchmarkPage ? undefined : "page"}>
              <LayoutDashboard size={15} />
              <span>Dashboard</span>
            </a>
            <a href="/context-retrieval" aria-label="Context retrieval" aria-current={benchmarkPage ? "page" : undefined}>
              <FlaskConical size={15} />
              <span>Context retrieval</span>
            </a>
          </nav>
          <div className="top-right">
            {demo && (
              <span className="demo">
                <i />
                Demo workspace
              </span>
            )}
            {session?.user ? (
              <button
                className="btn primary"
                onClick={() => setModal("account")}
              >
                <Github />
                {session.user}
              </button>
            ) : (
              <button className="btn primary" onClick={connect}>
                <Github />
                Connect GitHub
              </button>
            )}
          </div>
        </div>
      </header>
      {benchmarkPage ? (
        <main>
          <ContextRetrieval />
        </main>
      ) : (
      <main>
        {notice && (
          <div className="notice" role="status">
            {notice}
            <button
              className="icon-btn"
              aria-label="Dismiss message"
              onClick={() => setNotice("")}
            >
              <X size={16} />
            </button>
          </div>
        )}
        <section className="page-head">
          <div>
            <h1>Repository overview</h1>
            <p>Monitor pull requests for your GitHub repository.</p>
          </div>
          <button
            className="btn switch"
            onClick={() => setModal("repos")}
            disabled={!repos.length}
          >
            <FolderGit2 size={16} />
            Switch repository
            <ChevronDown size={14} />
          </button>
        </section>
        <section className="banner" aria-label="Selected repository">
          <BranchArt />
          <div className="banner-content">
            <div className="eyebrow">
              <BookMarked size={14} />
              Selected repository
              {demo && <span className="mobile-demo"> · Demo</span>}
            </div>
            <div className="repo-title">
              <h2>
                {repo ? (
                  <>
                    <span>{owner}</span>
                    <em>/</em>
                    {name}
                  </>
                ) : busy ? (
                  "Loading repository…"
                ) : (
                  "No repository selected"
                )}
              </h2>
              {repo && (
                <span className="visibility">
                  {repo.private ? (
                    <LockKeyhole size={11} />
                  ) : (
                    <Globe2 size={11} />
                  )}{" "}
                  {repo.private ? "Private" : "Public"}
                </span>
              )}
            </div>
            {repo?.description && <p>{repo.description}</p>}
          </div>
        </section>
        {repo && <RepositoryIngestion key={repo.name} repo={repo} demo={demo} connect={connect} />}
        <section className="metrics" aria-label="Pull request summary">
          <Metric
            type="total"
            Icon={Layers}
            title="Total pull requests"
            value={total}
            caption="All states"
          />
          <Metric
            type="open"
            Icon={GitPullRequest}
            title="Open requests"
            value={count?.open}
            caption="Currently open"
          />
          <Metric
            type="closed"
            Icon={GitPullRequestClosed}
            title="Closed requests"
            value={count?.closed}
            caption="Includes merged"
          />
        </section>
        <section className="panel">
          <div className="panel-heading">
            <h2>Pull requests</h2>
            <button
              aria-label="Refresh pull requests"
              title="Refresh pull requests"
              className="icon-btn"
              disabled={busy}
              onClick={() => refresh("manual_refresh")}
            >
              <RefreshCw size={16} className={busy ? "spin" : ""} />
            </button>
          </div>
          <div className="filters">
            <div className="tabs" aria-label="Filter pull requests">
              {["all", "open", "closed"].map((s) => (
                <button
                  aria-pressed={s === filter}
                  key={s}
                  onClick={() => {
                    nextTrigger.current = "filter_change";
                    setFilter(s);
                    setCursors([""]);
                  }}
                >
                  {s[0].toUpperCase() + s.slice(1)}
                  <span>{(s === "all" ? total : count?.[s]) ?? "–"}</span>
                </button>
              ))}
            </div>
            <label className="sort">
              <ArrowDownWideNarrow size={15} />
              <select
                aria-label="Sort pull requests"
                value={sort}
                onChange={(e) => {
                  nextTrigger.current = "sort_change";
                  setSort(e.target.value);
                  setCursors([""]);
                }}
              >
                <option value="updated">Last updated</option>
                <option value="newest">Newest first</option>
                <option value="oldest">Oldest first</option>
              </select>
              <ChevronDown size={13} />
            </label>
          </div>
          <div className="table-wrap" aria-busy={busy}>
            <table>
              <thead>
                <tr>
                  <th>Pull request</th>
                  <th>Status</th>
                  <th>Author</th>
                  <th>Updated</th>
                </tr>
              </thead>
              <tbody>
                {!busy &&
                  !err &&
                  data?.items.map((pr) => <PullRow key={pr.number} pr={pr} onReview={!demo && repo ? p => setReviewPR({ repo, pr: p }) : null} />)}
              </tbody>
            </table>
            {(busy || err || !data?.items.length) && (
              <div className="empty" role="status">
                {busy
                  ? "Loading pull requests…"
                  : err ||
                    (!repo
                      ? "No accessible repositories found."
                      : "No pull requests in this view.")}
                {err && (
                  <div>
                    <button className="btn" onClick={() => refresh("retry")}>
                      Retry
                    </button>
                    {session?.user && (
                      <button className="btn" onClick={connect}>
                        Reconnect GitHub
                      </button>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
          <div className="pagination">
            <span>
              {!busy && !err && data?.total
                ? "Showing " +
                  ((cursors.length - 1) * pageSize + 1) +
                  "–" +
                  ((cursors.length - 1) * pageSize + data.items.length) +
                  " of " +
                  data.total +
                  " pull requests"
                : !busy && !err
                  ? "0 pull requests"
                  : "Pull requests"}
            </span>
            <div>
              <button
                className="pager"
                aria-label="Previous page"
                disabled={busy || cursors.length < 2}
                onClick={() => {
                  nextTrigger.current = "pagination";
                  setCursors((c) => c.slice(0, -1));
                }}
              >
                <ChevronLeft size={16} />
              </button>
              <span className="page-num">{cursors.length}</span>
              <button
                className="pager"
                aria-label="Next page"
                disabled={busy || !data?.next || !!err}
                onClick={() => {
                  nextTrigger.current = "pagination";
                  setCursors((c) => [...c, data.next]);
                }}
              >
                <ChevronRight size={16} />
              </button>
            </div>
          </div>
        </section>
      </main>
      )}
      {reviewPR && <Modal title="Pull request review" close={() => setReviewPR(null)}>
        <PullReview repo={reviewPR.repo} pr={reviewPR.pr}/>
      </Modal>}
      {modal === "repos" && (
        <RepoPicker
          repos={repos}
          selected={repo?.name}
          choose={choose}
          close={() => setModal("")}
          more={more}
          loadMore={loadMore}
          busy={loadingMore}
          error={moreError}
        />
      )}
      {modal === "setup" && (
        <Modal title="Connect GitHub" close={() => setModal("")}>
          <p>
            This instance is running in demo mode. To enable GitHub sign-in,
            register an OAuth app and add its credentials to the backend’s{" "}
            <code>.env</code> file.
          </p>
          <p>
            Set <code>GITHUB_CLIENT_ID</code> and{" "}
            <code>GITHUB_CLIENT_SECRET</code>, then restart the Python server.
            The project README includes the callback URL and setup steps.
          </p>
          <button className="btn primary" onClick={() => setModal("")}>
            Return to dashboard
          </button>
        </Modal>
      )}
      {modal === "account" && (
        <Modal title="GitHub account" close={() => setModal("")}>
          <p>
            Connected as <strong>{session.user}</strong>.
          </p>
          <button className="btn" onClick={logout}>
            <LogOut size={16} />
            Disconnect account
          </button>
        </Modal>
      )}
    </>
  );
}
createRoot(document.getElementById("root")).render(<App />);
