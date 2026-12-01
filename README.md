# Tortoise

A small React and Flask dashboard for browsing a GitHub repository’s pull requests. Choose a repository, filter its PRs by state, and open a PR on GitHub. The Closed filter includes merged PRs, and each merged row has its own badge.

[Manual PR review](#manual-pr-review) · [Single-agent review loop](#single-agent-review-loop) · [Tool reference](#review-tools) · [Python integration example](#python-integration-example)

## Project layout

| Folder | Contents |
| --- | --- |
| [frontend/](frontend/) | React dashboard, styles, and Vite build configuration |
| [backend/](backend/) | Flask API, GitHub sign-in, webhook receiver, queue worker, and Python requirements |
| [observability/](observability/) | Reusable Langfuse tracing, export filters, and privacy tests |

The Python processes share the repository’s root `.env` and resolve relative queue paths from that same directory.

## Run locally

Use Python 3.10+ and Node.js 22.12+ or 24+. Run these commands from the root of the cloned repository.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
python -m backend.app
```

Open [the local dashboard](http://127.0.0.1:4173). The sample workspace includes two repositories for trying the filters, sorting, and pagination before connecting GitHub.

## Enable GitHub sign-in

1. Register a GitHub OAuth app. Use `http://127.0.0.1:4173` for the homepage and `http://127.0.0.1:4173/auth/callback` for the authorization callback. [GitHub registration instructions](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app)
2. Copy `.env.example` to `.env`. Enter the app’s client ID in `GITHUB_CLIENT_ID` and its client secret in `GITHUB_CLIENT_SECRET`.
3. Restart the Python server, open the dashboard, and choose **Connect GitHub**. Authorize the app, then choose **Switch repository**.

The default configuration requests `read:user` and supports public repositories. For private repositories, set `GITHUB_SCOPE=repo`, restart, and reconnect. GitHub’s `repo` scope grants broad read/write access even though this dashboard only reads repository data. Organization policies can require an administrator to approve the OAuth app. [GitHub OAuth scopes](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps)

## How it works

Flask handles OAuth state validation, PKCE, token exchange, repository discovery, and paginated PR queries using GitHub’s REST API. The browser receives an opaque HTTP-only session cookie. Sign-in survives dashboard restarts for the original eight-hour session. The backend stores encrypted sessions in `instance/auth/sessions.sqlite3`. Each browser cookie holds a random per-session key. The database stores its hash and the encrypted GitHub credentials. Disconnecting signs out of this instance. GitHub grants can be revoked in your GitHub account settings.

The local server serves the built React app and API on the same origin. Rebuild with `npm --prefix frontend run build` after changing the frontend. For frontend-only development, run `npm --prefix frontend run dev` alongside Flask. Complete the OAuth flow on the configured application origin.

For hosting, serve `backend.app:app` from the repository root using a Python WSGI host with HTTPS, configure `APP_ORIGIN` and the GitHub callback for that host, and build the frontend during deployment. Dashboard processes on the same host share the session database. Keep the `instance/auth/` directory on persistent local storage across restarts.

## Enable Tortoise for a repository

Connect GitHub, select a repository, and click **Enable Tortoise**. The dashboard shows each stage as the server clones the default branch, checks out its source, inventories tracked files, and saves the results. During transfer it also shows the percentage of Git objects received when Git reports it. **Ready** shows the branch, commit, file count, and last sync time. Click **Sync repository** to fetch the latest default branch into the existing clone. The dashboard and PR list stay usable during ingestion.

Git must be installed on the backend host. Private repositories require Git read access for the signed-in account. When signing in with a GitHub App, grant its installation **Contents → Read-only** on the selected repository. Tokens are supplied to Git in memory through a GitHub-scoped HTTP header. Clone URLs, the ingestion catalog, and logs contain no credentials. [GitHub App permissions for Git access](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app#choosing-permissions-for-git-access)

The default storage directory is `instance/knowledge/`. Set `TORTOISE_INGESTION_DIR` to use another persistent directory on the backend host.

| Location inside the storage directory | Contents |
| --- | --- |
| `<github-id>/repository.git` | The Git object store shared by syncs for that repository. |
| `<github-id>/checkouts/<commit-sha>/` | The checked-out source for the published revision. Tortoise manages and replaces these directories. |
| `catalog.sqlite3` | The `repositories` table holds identity, branch, checkout path, commit, sync status and time. The `repository_files` table holds path, kind, detected language, byte size, and Git blob hash per repository and commit. |

File sizes and hashes come from the Git tree. Unknown file types are labeled `Unknown`. Symlink entries describe the link itself. Submodules record their referenced commit, and Git LFS files record the tracked pointer blob. Empty repositories can be synced again after their first commit.

Ingestion runs in background threads in the dashboard process. A per-repository lock coalesces concurrent requests. Successful publication updates the repository and file metadata together. A failed sync preserves the previous successful revision. After an interruption, reconnect and choose **Retry sync**. In Langfuse, open `repository.ingestion` to inspect timed child spans for cloning or fetching, checkout, discovery, and persistence. Repository and user references follow the existing privacy filters.

Run `LANGFUSE_TRACING_ENABLED=false python -m unittest discover -v` for the local Git, API, webhook, and in-memory trace tests.

## GitHub App webhook gateway

One endpoint, `POST /webhooks/github`, receives deliveries for every repository on which the GitHub App is installed. The dashboard continues to use the user's OAuth session for repository access.

1. Set `GITHUB_WEBHOOK_SECRET` in the backend environment or local `.env` to a random secret. Use the same value in the GitHub App's **Webhook secret** field. This value is independent of the OAuth client secret.
2. Start Flask with `python -m backend.app` and start the background worker in a second terminal with `python -m backend.worker`. For a single batch, run `python -m backend.worker --once`. Both processes use `instance/webhooks.sqlite3` by default. For deployment, set `TORTOISE_QUEUE_DB` to the same persistent local file on both processes.
3. Route a public HTTPS endpoint to Flask. In the GitHub App settings, set **Webhook URL** to `https://YOUR-HOST/webhooks/github`, turn **Active** on, grant **Pull requests** read access, and subscribe to the **Pull request** event. Install the app on the repositories to monitor. For local development, start the webhook-only listener with `python -m backend.webhook_server`, then run `cloudflared tunnel --no-autoupdate --url http://127.0.0.1:4182` in another terminal. Append `/webhooks/github` to the printed HTTPS origin for the GitHub field. Keep the listener, tunnel, and worker running. A new Quick Tunnel gets a new hostname. [GitHub webhook setup](https://docs.github.com/en/apps/creating-github-apps/writing-code-for-a-github-app/building-a-github-app-that-responds-to-webhook-events)
4. Open or reopen a PR, or push a commit to its branch. In the GitHub App's **Recent deliveries**, a signed ping returns 200 and a queued PR delivery returns 202. Refresh the PR list in Tortoise to see **Ready for review** beside the matching revision.

The receiver verifies the signature over the raw request body and commits the delivery before acknowledging it. Each delivery ID is accepted once. The worker atomically writes one review target per installation, repository, PR, base SHA, and head SHA. Interrupted transactions roll back and can be picked up when the worker restarts. The queue retains revision identifiers and delivery metadata. Code analysis and publishing a pass/fail check are future consumers of the review targets.

If the endpoint was unavailable, use GitHub's redelivery control after it recovers. GitHub requires an explicit redelivery for a failed request. [GitHub delivery recovery](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries)

Run `python -m unittest -v backend.tests.test_gateway` to exercise signature validation, event routing, concurrent redelivery, crash recovery, and the dashboard's revision lookup with isolated test data.

## Optional Langfuse tracing

The Flask backend uses Langfuse's OpenTelemetry-based Python SDK v4, compatible with Tortoise's Python 3.10 runtime. Install the updated requirements, then set these values in the backend environment and restart Flask to enable tracing.

| Variable | Value |
| --- | --- |
| `LANGFUSE_TRACING_ENABLED` | `true` to enable. Defaults to `false`. |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | The key pair from the same Langfuse project. |
| `LANGFUSE_BASE_URL` | The base URL for that project's cloud region or self-hosted instance. |
| `LANGFUSE_OBSERVE_DECORATOR_IO_CAPTURE_ENABLED` | Set to `false` for SDK decorators. Tortoise's manual observations omit inputs and outputs. |

OAuth start and callback share a trace through IDs kept in the pending server-side session. The callback times token exchange and identity lookup separately. Repository and PR list traces include GitHub API calls. The PR list also times the open and closed counts. Durations come from the span timestamps. Each span records an outcome and, where available, an HTTP status, demo flag, and result count. The SDK batches exports in the background.

[`observability/tracing.py`](observability/tracing.py) owns the operation names, metadata schema, OTel provider, and export filter. Error spans carry fixed outcome labels. Request arguments, response bodies, exception text, repository names, source, and credentials are excluded. The current worker records base/head commits for later review. Diff instrumentation belongs around the code that eventually fetches or processes those diffs.

Run `python -m unittest discover -v` for the gateway and tracing tests. Tracing tests use the real SDK with a local in-memory exporter. [Langfuse instrumentation](https://langfuse.com/docs/observability/sdk/instrumentation) · [SDK compatibility](https://langfuse.com/docs/observability/sdk/overview)

### Filter dashboard activity in Langfuse

Open **Traces**, select `github.pull_requests.list`, and combine these filters. Open a trace to copy its pseudonymous values.

| Filter | Meaning |
| --- | --- |
| Metadata `trigger` | `initial_load`, `repo_switch`, or `manual_refresh`. Filter changes, sorting, pagination, and retries also have their own labels. Older clients and unrecognized labels appear as `unknown`. |
| Metadata `repo_ref` | A keyed reference derived from the lowercased repository owner and name. It matches across users and sessions. A repository rename or transfer changes the reference. Demo repositories have a separate namespace. |
| **User ID** | A keyed reference derived from the authenticated GitHub account’s numeric ID. Anonymous requests omit it. A sign-in trace gains this field once GitHub confirms the identity. |

The filters apply to new traces. For example, filter by `trigger = manual_refresh`, then add a `repo_ref` and **User ID** to see one user’s refreshes of one repository. Child observations inherit the available dimensions.

Set `TORTOISE_TRACE_REF_KEY` to a persistent, random server-side secret shared across instances. If omitted, the backend uses the Langfuse project secret as the HMAC key. Changing the effective key changes the pseudonyms on future traces. Keep it in the ignored `.env` or deployment secret store. [Langfuse metadata filters](https://langfuse.com/docs/observability/features/metadata)

## Inspect and enrich a synced revision

1. Select a synced repository, choose **Inspect knowledge base**, then **Build local index & preview cost**. This background job reads immutable blobs for the published default-branch commit. Local inspection and estimates work without an OpenAI key.
2. The explorer opens the first chunk automatically. Search for a file or symbol, then use **Source**, **Cleaned**, **Structure**, or **Summary** to inspect it. **View summaries** filters the explorer to completed results. The preview reports parsed and skipped files, parse failures, chunks, existing summaries, and estimated remaining tokens and cost. It includes pending work that may exceed the repository budget.
3. To enable paid enrichment, configure `OPENAI_API_KEY` on the server and restart the dashboard. Choose **Review generation**, check the estimate and budget, authorize the displayed repository and commit, then choose **Generate summaries**. This sends original excerpts (including comments) and limited structural context to OpenAI. All repositories use this opt-in flow. Inspection and job submission verify GitHub contents access.
4. After a restart, repeat the local preview or authorize another enrichment run. The file checkpoints and completed summaries survive interruption. The inspector shows recent provider attempts for the selected chunk under **Structure**. A failed response with reported usage still counts toward the budget.

### Structure and storage

`backend/knowledge/structure.py` defines the language registry, syntax extraction, comment spans and chunking strategy. Python, JavaScript, JSX, TypeScript and TSX use the official Tree-sitter grammar wheels. Structured declarations, nested symbols and module-level statements have byte-addressable spans. A class and its methods can overlap. Oversized constructs split preferentially at statement ends, then lines, with a UTF-8-safe hard limit. A split part can be a fragment. Lines are one-based and inclusive. Byte ranges start at zero and exclude the end offset.

The Git blob is the source for both views. The cleaned view masks ordinary syntax comments in place and preserves strings, line breaks and byte positions. Python docstrings remain and have separate syntax facts. The catalog stores locations and syntax facts. Unknown extensions, binary files, common generated/vendor/build paths, lock files, datasets and files above the size limit skip summarization. Syntax or encoding failures are counted per file and can be retried.

The ingestion catalog also contains `kb_jobs`, `kb_files`, `kb_chunks`, `kb_summaries` and `kb_attempts`. Each provider request has one usage entry, linked to its chunks through `kb_attempt_chunks`. File identity uses repository ID and path. Chunk identity includes the revision, strategy, file and span. A strategy/version and its size settings select an independent set of chunks. Chunk content, context, model, prompt version, output schema and output limit determine reuse of inferred summaries within a repository, including across commits.

### Enrichment controls

The independent provider in `backend/knowledge/enrichment.py` uses the official OpenAI Python SDK, a strict JSON response schema and `store=False`. The v3 summary contains a description and retrieval keywords. Simple operations get one short sentence. More complex chunks can use two or three sentences when a decision, constraint or side effect helps distinguish them in search. To re-enrich existing chunks under the new prompt, choose **Review generation** on the indexed revision. The original chunks are reused. Repository text is supplied as untrusted user data. [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)

The optional settings in `.env.example` use the prefix `TORTOISE_KB_`. Set `MODEL`, `PROMPT_VERSION`, `OUTPUT_LIMIT`, `CHUNK_BYTES` and `FILE_BYTES` to tune the pipeline. `CONCURRENCY` sets parallel calls per repository, `RPM` spaces request starts across jobs in a dashboard process, and `RETRIES` caps retries per chunk with exponential backoff. A file lock permits one knowledge job per repository across local processes.

Grouped mode sends adjacent chunks from one file with a shared prompt, schema and file context. `GROUP_SIZE` defaults to 8. Smaller files and the request limits (`GROUP_INPUT_TOKENS=32000`, `GROUP_OUTPUT_TOKENS=2800`) can produce smaller groups. Each chunk receives `OUTPUT_LIMIT` tokens of output allowance. A chunk that cannot fit on its own appears in **Index details & usage**. The dry run counts planned requests before retries or repository-budget deferrals. Each returned ID is validated independently. Missing, duplicate and invalid results can retry while valid siblings are cached immediately. Choose an **Enrichment experiment** in the inspector to compare individual or grouped requests with minimal or additional context. The server defaults are `TORTOISE_KB_MODE=grouped` and `TORTOISE_KB_CONTEXT_MODE=additional`. Switching experiments previews that combination locally. All four experiments share the cumulative repository budget.

**Minimal context** reproduces the previous v3 request and reuses its summaries. The file header contains path, language and the first 12 imports (up to 240 characters each). Each item includes its ID, kind, symbol, enclosing symbol, part number and original source with comments.

**Additional context** includes the GitHub repository name and available About description. It selects enclosing headers, imports used by the chunk and referenced same-file declarations from existing syntax facts. Each group sends file metadata and the distinct evidence excerpts once. Each chunk identifies its own evidence. `TORTOISE_KB_CONTEXT_BYTES` defaults to 1200 bytes for selected excerpts per chunk and separately caps the project description. Individual excerpts are limited to 384 bytes. The shared request still obeys its input-token limit. SQLite stores byte ranges and fingerprints for excerpts. The worker reads the excerpts from Git. Cache keys incorporate the supplied metadata, selected excerpts and referenced declaration hashes. Moving a declaration or changing an unrelated part of the file can therefore reuse a summary without reparsing existing chunks.

**Evaluation for this experiment** reports the union of covered byte ranges relative to all bytes in parsed files, plus the tracked-file byte total. Overlap counts repeated coverage within each file. Duplicate chunks count repeated content hashes across the revision. Size and description-length distributions report minimum, median, nearest-rank p95 and maximum. The summary-to-source ratio compares local lexical tokens (words and punctuation) in descriptions and keywords to the same units in their successful chunks. Per-chunk cost and latency divide measured request totals by participating chunk attempts, counting retries and charging each request once. Unknown costs and historical requests without experiment measurements are omitted from those averages.

`TOKEN_BUDGET` and `COST_BUDGET` are cumulative limits per repository across revisions. For a specific repository, set e.g. `TORTOISE_KB_REPO_BUDGETS={"123":{"token_budget":50000,"cost_budget":0.50}}`. Each attempt reserves a conservative input allowance based on UTF-8 byte length plus prompt/schema overhead and the configured output limit. Concurrent reservations are atomic. Known usage replaces the reservation. A lost response or interrupted call with unknown usage keeps its reservation so a retry cannot silently spend it again.

Available tokens equal the repository limit minus recorded input and output tokens and outstanding reservations, with a floor of zero. The USD balance uses the same rule. To delegate budget increases, set `TORTOISE_KB_BUDGET_ADMIN_IDS` to a comma-separated list of immutable GitHub account IDs in the server environment and restart. Listed users with current repository access can choose **Increase repository budget** in the inspector. The new total limits persist in SQLite. Saving them preserves usage and results, and a paid run still requires explicit consent. A running job keeps the limits authorized when it started.

Dry-run input tokens are approximate (one token per three UTF-8 bytes including one prompt, schema and file header per planned request). Output estimates use the configured cap. After a response, usage costs use the provider's token counts and the configured `INPUT_PRICE` and `OUTPUT_PRICE` in USD per million tokens. These estimates use standard input rates and can differ from the invoice, including prompt-cache discounts. Override both rates when changing models. [Default model pricing](https://developers.openai.com/api/docs/models/gpt-6.2-sol)

Langfuse's `knowledge.index` trace covers parsing, extraction, chunking, preprocessing, cache decisions, summaries and cost estimates. Each `knowledge.summarize` span measures one provider attempt, including its group size, request count, latency, failed chunk count and fraction, and available token usage and cost. Source, paths, prompts, response bodies and credentials stay outside the trace.

## Search a repository snapshot

Select a synced repository, open **Retrieval playground**, and choose **Build index**. The structural knowledge base must already contain a completed indexing pass for the selected revision. Summaries are optional. **Refresh index** picks up added, changed or deleted chunks and newly available descriptions. Open **Index settings** for maintenance, coverage, disk usage and duration. Its **Snapshot and enrichment** form selects a different commit or enrichment experiment.

**Search** opens with examples from the selected snapshot. Choose a symbol or enter your own query. **Compare** runs that query against four independent BM25 corpora. Each uses its own document counts, lengths and term frequencies.

| Corpus | Searchable fields |
| --- | --- |
| A | Original code, including comments |
| B | Comment-free code |
| C | Existing AI descriptions and keywords, for chunks with metadata |
| D | Comment-free code, identifiers, qualified symbols, descriptions and keywords |
| All fields | All seven fields, including file paths and original code |

Code-aware search preserves qualified identifiers and expands camelCase and snake_case terms. Standard tokenization uses SQLite's default Unicode tokenizer. Queries treat words as literal alternatives. **Exact identifier** also accepts punctuation-bearing literals such as event names. It verifies the original field text after candidate selection. Set a field's weight to zero to exclude matches there. Scores increase with relevance within the selected corpus. Select any result to inspect its Git source, location, matching terms and metadata. **Use in benchmark** copies the query and location into a draft for you to label.

**Benchmarks** stores your queries and file, symbol or inclusive line-range judgments for a repository and commit. These judgments are shared across chunking strategies and survive deleting an index. Assign relevance from 0 to 3. Evaluation treats positive labels as relevant. Each target earns credit once, and overlapping hits on an already credited source range receive no additional credit. Precision divides credited hits by K, recall divides by the number of positive targets, and reciprocal rank uses the first credited position. The table averages over queries, excluding undefined recall. Latency includes BM25 ranking and reading source for the results. With an empty dataset, add a judgment before running evaluation.

The Flask service lives in `backend/retrieval/lexical/`. It uses Python's SQLite library with FTS5 and SQLite 3.43+ for contentless-delete tables. Under the ingestion directory, `lexical/catalog.sqlite3` holds jobs and benchmarks. Each repository, commit, strategy and enrichment selection has a separate index database containing chunk metadata, Git references and FTS postings. Source previews come from the local Git store. Builds and refreshes publish transactionally while reads continue against the previous publication. A stopped worker can be retried with **Refresh index** or **Build index**. Indexing, querying and evaluation run locally without model calls.

The dashboard uses the repository-authorized `/api/repositories/<repo_id>/lexical` endpoint. GET returns status, statistics and scope. POST accepts `build`, `refresh`, `rebuild`, `delete`, `search`, `save_benchmark` or `evaluate`. Service callers can use `LexicalService` directly. A local operator with access to the repository store can also run the CLI from the project root.

```sh
python -m backend.retrieval.lexical build "$REPO_ID"
python -m backend.retrieval.lexical search "$REPO_ID" --sha "$COMMIT_SHA" --query "session token" --corpus compare
python -m backend.retrieval.lexical --help
```

When tracing is enabled, `retrieval.lexical.*` spans record timing, counts, configuration, evaluation scores and outcomes. Queries, file paths, source text, descriptions and judgment details stay local.

## Semantic search

Open **Retrieval playground → Semantic search → Estimate index build**. The estimate shows token count, cached inputs, requests, estimated cost, retry allowance and the remaining repository budget. Review the transfer details and choose **Index snapshot** to start. **Review refresh** picks up changed metadata, added chunks and deletions. A failed or interrupted build can resume through the same control. Existing complete snapshots remain published until the replacement is ready.

New semantic indexes default to `voyage-code-4` with 1,024 dimensions. Set `VOYAGE_API_KEY` in the local `.env`. Index storage, ranking and previews run on your computer. An approved build sends uncached cleaned chunks and metadata to Voyage AI as documents. An approved search sends uncached search text as a query. The review approval names Voyage when a pinned revision uses its embeddings. Voyage previews conservatively reserve one token per UTF-8 byte plus a prefix allowance. Usage is settled from the API token count at $0.12 per million tokens before account credits. [Voyage model documentation](https://docs.voyageai.com/docs/embeddings) · [Voyage pricing](https://docs.voyageai.com/docs/pricing)

Model and dimension changes select a separate index. Existing OpenAI publications still use their original embedding model and `OPENAI_API_KEY`. To view one in the playground, open its model and dimensions under **Embedding configuration**. Publishing Voyage vectors uses the existing chunks and requires a fresh build approval. Batch size, concurrency and rate limits are configured in [.env.example](.env.example).

Choose **Review search** for a query estimate. Uncached queries require transfer authorization. Choosing **Lexical and semantic** shows the enriched BM25 ranking and cosine ranking side by side. **Review benchmark comparison** evaluates both using the same saved judgments, commit, chunking strategy, enrichment selection and result limit. The evaluation reports macro precision, recall, MRR, mean retrieval latency, embedding costs and storage. Query latency includes cache lookup or provider time, local vector ranking and source hydration. The semantic storage figure measures snapshot payload, including referenced Float32 vectors. The lexical figure includes its complete experiment database. Shared upstream ingestion and summary costs are outside these figures.

The service lives under `backend/retrieval/semantic/`. It hashes a versioned JSON representation containing the cleaned chunk, summary, keywords, qualified symbol, path and language. Each repository has its own SQLite database. Identical chunk inputs can reuse embeddings across commits within that repository. Query cache entries are isolated to the selected snapshot and embedding configuration. Results read their original source from Git. Deleting an index removes its membership, query cache and unshared vectors. Charges and outstanding reservations stay in the knowledge catalog.

Budget reservations cover each attempt and retry in the same transaction domain as summary requests. Actual cost is calculated from provider-reported input tokens at the model rate. If the provider might have processed a request and usage is unavailable, its reservation remains outstanding. The worker checkpoints valid response indexes independently. Langfuse receives numeric timings, costs, batch sizes, cache counts, failures and retry counts.

The local CLI defaults to a local operator's synced commit. Use the plan identifier from a fresh preview when authorizing execution.

```sh
python -m backend.retrieval.semantic preview "$REPO_ID"
python -m backend.retrieval.semantic build "$REPO_ID" --plan "$PLAN" --authorize-voyage
python -m backend.retrieval.semantic preview "$REPO_ID" --kind query --query "session expiration"
python -m backend.retrieval.semantic --help
```

## Relational search

Open **Retrieval playground → Relational search**. Choose **Build graph** on a snapshot with a structural index. Once ready, the explorer opens on a symbol with connected calls when one is available. Search by symbol or file path, choose **Calls made**, **Called by** or **Nested symbols**, and follow a node. Click a connection line or expand a **List** row to inspect the exact use site. **Source** shows the definition and its structural chunks. Choose **1 hop** for direct connections or **Up to 2–5 hops** for indirect connections. Select the hop count beneath a graph node to read its shortest path from the starting symbol. **Filters** controls resolution and the node and edge limits (25 nodes and 50 edges initially). Nodes include the starting symbol and each unresolved use site. Repeated calls between the same symbols share a map line and keep their individual sites in **List**. **Index details** contains statistics, refresh and deletion.

Graphs cover parsed Python and JavaScript files, including CommonJS and ES modules. The service reuses stored Tree-sitter facts, chunks and available enrichment. A local syntax pass over changed files supplies lexical bindings, import aliases and exports. Source previews read immutable Git blobs. No model credentials are required. JSX, TypeScript and TSX fall outside the current resolver.

Each symbol has a snapshot, file, qualified name, lexical environment, location and links to available chunks. Edges include their type, direction, source site and resolution status. **Resolved** means a unique target under the supported static binding rules. **Inferred** means the target depends on a receiver inference, such as a method on a locally constructed instance. **Ambiguous** means multiple bindings are possible. **External** covers recognized builtins and imports outside the indexed repository. **Unresolved** covers missing local imports, dynamic dispatch and other expressions without a supported binding. These last three statuses preserve the use site without linking to a guessed symbol. Runtime mutation, package-specific import maps and general data flow are outside the resolver.

The service in `backend/retrieval/relational/` uses a SQLite database per repository. It publishes each commit, chunk strategy and enrichment selection atomically. Symbols and edges have separate incoming and outgoing lookup indexes. Refresh reuses extraction by path, Git blob and extractor version. The index records which files each consumer consulted, including re-exports and missing import candidates. Adding, modifying or deleting a dependency relinks its affected consumers. Index statistics show the estimated snapshot payload and the physical size allocated to the entire repository graph database separately.

**Evaluation** accepts manually labeled definition sets, caller/callee/dependency sets and individual reference sites. Definition labels cover one file and symbol type. Relationship cases cover the unique direct neighbors of a source symbol. Precision and recall aggregate matched, returned and expected symbols across the labeled cases. Resolution accuracy checks the status and, where applicable, the exact target. Coverage is the fraction of non-structural reference edges with a resolved or inferred target across the snapshot. Latency measures local lookup time. A missing denominator displays as unavailable. Judgments are commit-specific and survive deleting and rebuilding an index.

The repository-authorized `/api/repositories/<repo_id>/relational` endpoint accepts GET for status and POST with `action` set to `build`, `refresh`, `delete`, `query`, `judgments`, `save_judgment` or `evaluate`. Query operations include `find_symbol`, `get_definition`, `find_references`, `get_callers`, `get_callees`, `get_imports`, `get_importers`, `get_dependencies`, `get_dependents` and `get_related_context`. Traversals accept optional `direction`, `types`, `statuses`, `depth` (1–5, default 1), `max_nodes` (1–101 including the starting symbol), `max_edges` (1–100) and `include_source`. The existing `limit` supplies the edge limit when `max_edges` is omitted (API default 20). The API node limit defaults to the edge limit plus one. Each symbol includes its shortest hop distance and an ordered path of edge IDs. Each match retains the path to that individual evidence edge, including cycle-closing edges. The `traversal` object reports actual counts and which limits omitted results. Use `get_evidence` with an edge ID or `get_chunk` with a chunk ID for an individual source preview.

A local operator can also run the service directly. Pass `--sha` to select a previously indexed knowledge snapshot.

```sh
python -m backend.retrieval.relational build "$REPO_ID"
python -m backend.retrieval.relational query "$REPO_ID" --body '{"operation":"find_symbol","query":"createAccountApi"}'
python -m backend.retrieval.relational query "$REPO_ID" --body '{"operation":"get_callees","symbol_id":"<id from find_symbol>","depth":2}'
```

When Langfuse tracing is enabled, `retrieval.relational.*` spans record extraction, resolution, publication and traversal timing, counts and outcomes. Paths, symbol names, queries, source and judgments stay local in the default tracing mode.

## Review tools

The six functions in `backend.review_tools` are available to trusted Python callers. Bind a short-lived tool set after the caller selects a PR. The Flask integration uses the current GitHub session to verify the PR, both repository IDs, and contents access to each exact commit. A fork head gets its own repository scope. Workers with their own authenticated GitHub client can use `bind_pull_request` directly.

| Tool | Returned evidence |
| --- | --- |
| `lexical_search` | Ranked identifier or keyword matches with scores, chunk IDs, file paths, line spans and excerpts from the chosen snapshot. |
| `semantic_search` | Semantic matches with the same evidence fields. Cached query vectors work locally. On a cache miss, the host receives `approval_required`, the plan ID and the maximum estimated cost. After user approval of that plan, the host can bind with `approved_embedding_plans={plan_id}`. Existing budget and plan checks run again at execution. |
| `relational_search` | Use `find_symbol` first. Then pass its symbol ID at the same revision to get a definition or traverse callers, callees, imports, dependencies, or references. Each traversal match includes hop distance and an ordered path of typed, directed edges with resolution status and use-site evidence. |
| `list_files` | Lists one directory of a pinned Git tree with a continuation offset. |
| `read_file` | One-based line numbers, source text and overlapping chunk IDs. Cataloged files come from local Git blobs. Other paths are resolved through the authorized commit’s immutable Git tree. Reads accept regular UTF-8 files up to 2 MB. |
| `get_pr_diff` | A file and a page of patch lines with old/new line numbers, rename paths and a continuation cursor. Old coordinates refer to the merge base and new coordinates to the head. Old-side chunk IDs are included when the merge base equals the bound base revision. |

Every response is JSON. Success includes `ok: true`, `items` and `truncated`. Search and file results identify their repository and revision. Diffs identify both revisions and the merge base. Failures return `ok: false` and a stable `error.code`. By default, source paths, queries, snippets, diff text and validation details stay out of tool spans. Langfuse receives the tool name, elapsed time, item count and outcome through the existing export filter.

Responses are capped at 16 KiB of serialized JSON. Search accepts up to 10 results. File reads return up to 80 lines per call and diffs up to 30 patch lines. Long individual lines and excerpts carry a truncation flag. Follow `next_start_line` or `next` to continue paging. A missing index returns `index_unavailable` for that snapshot. GitHub's immutable comparison can supply up to 300 changed files. The tool flags a potentially incomplete file list and identifies files for which GitHub supplied no text patch. [GitHub comparison API](https://docs.github.com/en/rest/commits/commits#compare-two-commits)

### Python integration example

Run this inside a signed-in Flask request. The host supplies the numeric GitHub repository ID and PR number. Bind once per review so every tool call sees the same base and head commits. For this lexical search, the head snapshot needs a published lexical index.

```python
import json

from backend.app import review_tools_for_pr
from backend.review_tools import definitions


FUNCTION_SPECS = definitions()  # Pass these as the model request's tools parameter.


def review_example(repo_id, pr_number):
    tools = review_tools_for_pr(repo_id, pr_number)

    # Example function call as received from a model adapter.
    call = {
        "name": "lexical_search",
        "arguments": '{"revision":"head","query":"createAccountApi","limit":3}',
    }
    result = tools.invoke(call["name"], json.loads(call["arguments"]))
    return result
```

On success, `result["items"]` contains the matches. Each includes `chunk_id`, `path`, `start_line`, `end_line`, `score` and a source excerpt in `text`. An empty list means the search ran and found no matches. If `result["ok"]` is false, inspect `result["error"]["code"]`. For example, `index_unavailable` means the selected revision needs an index.

Run the tool invocation tests from the project root after installing the backend dependencies.

```sh
python -m unittest backend.tests.test_review_tools -q
```

The tests use local fixtures for GitHub and embeddings.

## Manual PR review

In a connected repository, select **Review PR** beside a pull request. The preview checks GitHub access to both commits and shows the spending allowance. Select the authorization checkbox and **Start paid review** to allow OpenAI to receive the description, diffs, search queries and retrieved source for this run. A changed PR requires a fresh preview. Closing the dialog lets the review continue. Reopen it in the same browser tab to see progress and evidence.

The review opens with the PR description excerpt and file coverage. Select a changed file to see its findings, affected lines, highlighted diff and suggested fixes. Expand **Supporting source evidence** to inspect the cited source at its pinned revision. An incomplete review keeps verified findings and marks files with incomplete coverage. A completed review with zero findings has its own result. Findings stay in Tortoise.

When tracing is available, **View execution trace in Langfuse** opens the private trace for that review. Langfuse project access is required. Tool spans show the operation, success or failure, result count and reuse. Model spans show token usage, timing, context size, cost and budget reservations. By default, the trace excludes prompts, tool arguments, raw results, file paths and source code.

### Inspect an investigation in Langfuse

Open **View execution trace in Langfuse** on the review. In **Tree**, expand the agent and select a generation to see its model, tool menu, usage and cost. **Timeline** shows where it spent time. **Graph → Expanded** follows the sequence of model calls, retrievals, tools and routing events. In content-enabled reviews, the generation’s message view shows the input for that turn and the returned assistant message or tool selection. The assembly chain records included and omitted evidence IDs. Follow the same IDs through tool results and source-anchor evaluations. An accepted anchor establishes that the citation matches inspected changed lines. Bug correctness still requires human review or independent testing.

To offer content capture for the public `ypatodkar/find-jobs` test repository, set these local server variables and restart Flask.

```dotenv
TORTOISE_TRACE_DEV_CONTENT=true
TORTOISE_TRACE_CONTENT_REPO_IDS=1316605821
```

Each submitted file assessment has a `review.agent.validate_file_assessment` evaluator. Its metadata identifies the file, model turn, expected diff pages, supporting sources and rejected citations. Follow `review.agent.validate_report` and `review.agent.repair_outcome` to see whether a correction ran and which files remained reviewed. A correction uses the existing review allowance. Operational diagnostics include application stack locations and safe error codes. Free-form exception text follows the same per-review content policy as source excerpts.

The repository list accepts comma-separated GitHub IDs. The server checks both pinned repositories against that list after normal GitHub access checks. Each review starts with content capture unchecked. Selecting the separate Langfuse checkbox allows project members to inspect redacted source excerpts, queries, findings and messages. Credentials, recognized secret patterns, sensitive file payloads, opaque reasoning items and embedding vectors are filtered before export. Free-form source can contain unidentifiable sensitive business data, so restrict this option to repositories approved for transfer. To disable the option, set `TORTOISE_TRACE_DEV_CONTENT=false` and restart. Previously exported traces follow the Langfuse project's access and retention settings. [Langfuse graph view](https://langfuse.com/docs/observability/features/agent-graphs)

### Single-agent review loop

After the user approves a review, Flask rechecks the pinned PR and starts one worker. The same model investigates the changes and writes the findings. The LangGraph loop has two nodes, `llm` and `tools`. [Worker implementation](backend/review_agent/worker.py)

1. **Start with the change.** Before the first model turn, the worker follows pinned diff cursors up to the input allowance and at most half its tool calls (at least one page). The model receives compact changed lines, file indexes, evidence IDs and both commit SHAs. Larger comparisons remain pageable. PR text, source and tool output are treated as untrusted data.
2. **Choose what to inspect.** At the `llm` node, the model can request another diff page, read a file, search by name or meaning, or follow relationships between symbols. For example, after seeing a change to a function’s return value, it might use `relational_search` to find callers and `read_file` to check how one caller handles that value. The review preview checks both revisions against actual publications. Searches default to the base and file reads to the head. Older enrichment profiles can be reused at the same repo and SHA. The agent can browse directories with `list_files`. [Tool reference](#review-tools)
3. **Return the evidence and repeat.** A tool request routes execution to the `tools` node. The dispatcher validates the arguments, runs the tool against the bound PR, and returns a bounded result with a call ID such as `C2`. Changed lines have reserved space in each input. The model can recall a saved result by evidence ID and source row offset. Cache hits refocus the evidence without rerunning retrieval. If an index is unavailable, the model sees the error and can try another tool.
4. **Finish and check the report.** When the model returns a structured report, the worker checks each finding’s cited call IDs, file and line range against the observed diff. Added lines use head coordinates and deleted lines use merge-base coordinates. The worker also checks that it read every diff page, that each file’s added and deleted line totals match, and that the file count matches the PR. A file becomes reviewed when the model records what it checked and cites presented diff pages covering that file. It can checkpoint this with `assess_change` or include assessments in the final report. A fully assessed PR can finish with zero findings. Missing evidence, an unread patch or an exhausted limit produces an **incomplete** result. [Evidence checks](backend/review_agent/evidence.py)

The reusable entry point is `run_review(tools, model, limits, deadline, publish)`. The worker keeps the conversation, changed files, file coverage, tool calls and results, usage, and findings for the run. The `publish` callback sends progress to the dashboard while the conversation stays in worker memory.

### Review limits and observability

The default allowance is 10 model turns, 16 tool calls (including the initial diff), 100,000 total tokens, $0.15 and 180 seconds. Set `TORTOISE_REVIEW_ITERATIONS`, `TORTOISE_REVIEW_TOOL_CALLS`, `TORTOISE_REVIEW_TOKENS`, `TORTOISE_REVIEW_COST_USD` and `TORTOISE_REVIEW_SECONDS` before starting Flask. The host reserves an upper bound before each paid request, then settles reported usage. An interrupted request can leave an outstanding reservation. Uncached semantic queries share this allowance and also pass the semantic service’s existing repository budget checks. PR review and chunk enrichment use GPT-6.2 Sol through the Responses API. Set `TORTOISE_REVIEW_EVIDENCE_TOKENS` to an integer from 1 to 50,000 (default 50,000) to limit evidence per invocation. Tortoise counts the serialized, deduplicated evidence with tiktoken, using the model encoding when available and `o200k_base` otherwise. Instructions, schemas and generated output also consume the overall review allowance. When a conservative request-size bound could reject a fitting request, Tortoise checks the full input count with OpenAI before generation. While the evidence fits, every result stays visible. Overlapping reads of the same path at the same repository and commit share numbered source lines through evidence IDs. The final request can shrink further to fit the remaining authorized budget. The dashboard reports static review coverage and test execution separately. This worker does not run the repository’s tests. The host retains full tool results and reuses identical calls. The agent can recall earlier evidence by ID and checkpoint a line-verified finding before continuing. A tool-free report turn has its own token and dollar allowance within the approved limits. Verified findings survive an incomplete run. Langfuse records provider-reported usage separately from outstanding reservations. Per-component token estimates allocate measured input tokens by serialized size. [OpenAI model and pricing](https://developers.openai.com/api/docs/models/gpt-6.2-sol)

This first deployment supports one Flask instance and one active review. Tickets and authorized results live in memory, expire after an hour, and clear on restart. The webhook queue runs independently. Langfuse groups the job, graph, model and tool spans and exports counts, latency, costs and outcomes through the existing content filter. The authorized dashboard displays the underlying source evidence.

Run the deterministic workflow tests with `LANGFUSE_TRACING_ENABLED=false python -m unittest backend.tests.test_review_agent`. The tests use mocked models and tools.
