# Branchline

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

Flask handles OAuth state validation, PKCE, token exchange, repository discovery, and paginated PR queries using GitHub’s REST API. The browser receives an opaque HTTP-only session cookie. Sessions expire after eight hours and are cleared when the Python process restarts. Disconnecting signs out of this instance. GitHub grants can be revoked in your GitHub account settings.

The local server serves the built React app and API on the same origin. Rebuild with `npm --prefix frontend run build` after changing the frontend. For frontend-only development, run `npm --prefix frontend run dev` alongside Flask. Complete the OAuth flow on the configured application origin.

For hosting, serve `backend.app:app` from the repository root using a Python WSGI host with HTTPS, configure `APP_ORIGIN` and the GitHub callback for that host, and build the frontend during deployment. This version stores sessions in one Python process. Multiple workers or instances need a shared server-side session store.

## GitHub App webhook gateway

One endpoint, `POST /webhooks/github`, receives deliveries for every repository on which the GitHub App is installed. The dashboard continues to use the user's OAuth session for repository access.

1. Set `GITHUB_WEBHOOK_SECRET` in the backend environment or local `.env` to a random secret. Use the same value in the GitHub App's **Webhook secret** field. This value is independent of the OAuth client secret.
2. Start Flask with `python -m backend.app` and start the background worker in a second terminal with `python -m backend.worker`. For a single batch, run `python -m backend.worker --once`. Both processes use `instance/webhooks.sqlite3` by default. For deployment, set `BRANCHLINE_QUEUE_DB` to the same persistent local file on both processes.
3. Route a public HTTPS endpoint to Flask. In the GitHub App settings, set **Webhook URL** to `https://YOUR-HOST/webhooks/github`, turn **Active** on, grant **Pull requests** read access, and subscribe to the **Pull request** event. Install the app on the repositories to monitor. For local development, start the webhook-only listener with `python -m backend.webhook_server`, then run `cloudflared tunnel --no-autoupdate --url http://127.0.0.1:4182` in another terminal. Append `/webhooks/github` to the printed HTTPS origin for the GitHub field. Keep the listener, tunnel, and worker running. A new Quick Tunnel gets a new hostname. [GitHub webhook setup](https://docs.github.com/en/apps/creating-github-apps/writing-code-for-a-github-app/building-a-github-app-that-responds-to-webhook-events)
4. Open or reopen a PR, or push a commit to its branch. In the GitHub App's **Recent deliveries**, a signed ping returns 200 and a queued PR delivery returns 202. Refresh the PR list in Branchline to see **Ready for review** beside the matching revision.

The receiver verifies the signature over the raw request body and commits the delivery before acknowledging it. Each delivery ID is accepted once. The worker atomically writes one review target per installation, repository, PR, base SHA, and head SHA. Interrupted transactions roll back and can be picked up when the worker restarts. The queue retains revision identifiers and delivery metadata. Code analysis and publishing a pass/fail check are future consumers of the review targets.

If the endpoint was unavailable, use GitHub's redelivery control after it recovers. GitHub requires an explicit redelivery for a failed request. [GitHub delivery recovery](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries)

Run `python -m unittest -v backend.tests.test_gateway` to exercise signature validation, event routing, concurrent redelivery, crash recovery, and the dashboard's revision lookup with isolated test data.

## Optional Langfuse tracing

The Flask backend uses Langfuse's OpenTelemetry-based Python SDK v4, compatible with Branchline's Python 3.10 runtime. Install the updated requirements, then set these values in the backend environment and restart Flask to enable tracing.

| Variable | Value |
| --- | --- |
| `LANGFUSE_TRACING_ENABLED` | `true` to enable. Defaults to `false`. |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | The key pair from the same Langfuse project. |
| `LANGFUSE_BASE_URL` | The base URL for that project's cloud region or self-hosted instance. |
| `LANGFUSE_OBSERVE_DECORATOR_IO_CAPTURE_ENABLED` | Set to `false` for SDK decorators. Branchline's manual observations omit inputs and outputs. |

OAuth start and callback share a trace through IDs kept in the pending server-side session. The callback times token exchange and identity lookup separately. Repository and PR list traces include GitHub API calls. The PR list also times the open and closed counts. Durations come from the span timestamps. Outcomes, HTTP status codes, demo mode, and result counts are the available metadata. The SDK batches exports in the background.

[`observability/tracing.py`](observability/tracing.py) owns the operation names, metadata schema, OTel provider, and export filter. Error spans carry fixed outcome labels. Request arguments, response bodies, exception text, repository names, source, and credentials are excluded. The current worker records base/head commits for later review. Diff instrumentation belongs around the code that eventually fetches or processes those diffs.

Run `python -m unittest discover -v` for the gateway and tracing tests. Tracing tests use the real SDK with a local in-memory exporter. [Langfuse instrumentation](https://langfuse.com/docs/observability/sdk/instrumentation) · [SDK compatibility](https://langfuse.com/docs/observability/sdk/overview)
