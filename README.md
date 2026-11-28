# Tortoise

A small React and Flask dashboard for browsing a GitHub repository’s pull requests. Choose a repository, filter its PRs by state, and open a PR on GitHub. The Closed filter includes merged PRs, and each merged row has its own badge.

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
2. Select a symbol to see its original text, comment-free text, syntax facts or inferred summary. The preview reports parsed and skipped files, parse failures, chunks, existing summaries, and estimated remaining tokens and cost. It includes pending work that may exceed the repository budget.
3. To enable paid enrichment, configure `OPENAI_API_KEY` on the server and restart the dashboard. Review the estimate, check the authorization box for the displayed repository and commit, and choose **Generate summaries**. This sends original excerpts (including comments) and limited structural context to OpenAI. All repositories use this opt-in flow. Inspection and job submission verify GitHub contents access.
4. After a restart, repeat the local preview or authorize another enrichment run. The file checkpoints and completed summaries survive interruption. The inspector shows recent provider attempts for the selected chunk under **Structure**. A failed response with reported usage still counts toward the budget.

### Structure and storage

`backend/knowledge/structure.py` defines the language registry, syntax extraction, comment spans and chunking strategy. Python, JavaScript, JSX, TypeScript and TSX use the official Tree-sitter grammar wheels. Structured declarations, nested symbols and module-level statements have byte-addressable spans. A class and its methods can overlap. Oversized constructs split preferentially at statement ends, then lines, with a UTF-8-safe hard limit. A split part can be a fragment. Lines are one-based and inclusive. Byte ranges start at zero and exclude the end offset.

The Git blob is the source for both views. The cleaned view masks ordinary syntax comments in place and preserves strings, line breaks and byte positions. Python docstrings remain and have separate syntax facts. The catalog stores locations and syntax facts. Unknown extensions, binary files, common generated/vendor/build paths, lock files, datasets and files above the size limit skip summarization. Syntax or encoding failures are counted per file and can be retried.

The ingestion catalog also contains `kb_jobs`, `kb_files`, `kb_chunks`, `kb_summaries` and `kb_attempts`. File identity uses repository ID and path. Chunk identity includes the revision, strategy, file and span. A strategy/version and its size settings select an independent set of chunks. Chunk content, context, model, prompt version, output schema and output limit determine reuse of inferred summaries within a repository, including across commits.

### Enrichment controls

The independent provider in `backend/knowledge/enrichment.py` uses the official OpenAI Python SDK, a strict JSON response schema and `store=False`. Inferences cover behavior, purpose, inputs, outputs, side effects and keywords. Repository text is supplied as untrusted user data. [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)

The optional settings in `.env.example` use the prefix `TORTOISE_KB_`. Set `MODEL`, `PROMPT_VERSION`, `OUTPUT_LIMIT`, `CHUNK_BYTES` and `FILE_BYTES` to tune the pipeline. `CONCURRENCY` sets parallel calls per repository, `RPM` spaces request starts across jobs in a dashboard process, and `RETRIES` caps transient retries with exponential backoff. A file lock permits one knowledge job per repository across local processes.

`TOKEN_BUDGET` and `COST_BUDGET` are cumulative limits per repository across revisions. For a specific repository, set e.g. `TORTOISE_KB_REPO_BUDGETS={"123":{"token_budget":50000,"cost_budget":0.50}}`. Each attempt reserves a conservative input allowance based on UTF-8 byte length plus prompt/schema overhead and the configured output limit. Concurrent reservations are atomic. Known usage replaces the reservation. A lost response or interrupted call with unknown usage keeps its reservation so a retry cannot silently spend it again.

Dry-run input tokens are approximate (one token per three UTF-8 bytes including prompt overhead). Output estimates use the configured cap. After a response, usage costs use the provider's token counts and the configured `INPUT_PRICE` and `OUTPUT_PRICE` in USD per million tokens. These estimates use standard input rates and can differ from the invoice, including prompt-cache discounts. Override both rates when changing models. [Default model pricing](https://developers.openai.com/api/docs/models/gpt-4.1-mini)

Langfuse's `knowledge.index` trace covers parsing, extraction, chunking, preprocessing, cache decisions, summaries and cost estimates. Telemetry uses durations, outcomes and numeric measurements. Source, paths, prompts, response bodies and credentials stay outside the trace.
