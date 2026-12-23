# Tortoise

Tortoise is an AI code reviewer for GitHub pull requests. It indexes a repository, lets an agent investigate a PR, and shows the bugs it finds next to the lines that cause them. Findings stay in the Tortoise dashboard.

Built with React, Flask, SQLite, Tree-sitter and LangGraph.

## Run locally

You need Python 3.10+, Node.js 22.12+ (or 24+) and Git.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
cp .env.example .env
python -m backend.app
```

Open http://127.0.0.1:4173. Sample repositories are available before you connect GitHub.

To review your own PRs:

1. Create a [GitHub OAuth app](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app) with the callback URL `http://127.0.0.1:4173/auth/callback`.
2. In `.env`, set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` and `OPENAI_API_KEY`. Add `VOYAGE_API_KEY` if you want semantic search.
3. Restart the server, connect GitHub, select a repository and click **Enable Tortoise**.
4. Optionally, build the search indexes so the agent can search the whole repository.
5. Click **Review PR** and approve the spending limit. The filtered PR title and description, diffs, retrieved source and queries can be sent to OpenAI. Tortoise strips marked CodeRabbit summaries and excludes GitHub review threads and conversation comments from the review.

## The agent harness

The harness is the code around the model. It chooses what the model sees, runs its tools, limits its spending and checks its answers. One agent handles the whole review:

1. **Load the diff.** The review is pinned to the PR's exact base and head commits.
2. **Investigate.** The model asks for a tool, the harness runs it and returns the result as numbered evidence. This repeats until the model is ready to report.
3. **Verify.** Each finding must cite evidence and point to lines the PR changed. The model gets one chance to fix an invalid report.
4. **Report.** If any file was not fully reviewed, the result is marked **incomplete**.

| Tool | What it does |
| --- | --- |
| `get_pr_diff` | Reads the changed lines |
| `read_file`, `list_files` | Browse the code at a pinned commit |
| `lexical_search` | Finds names and keywords |
| `semantic_search` | Finds code by meaning |
| `relational_search` | Follows callers, callees and imports |

By default, a review stops at 10 model turns, 16 tool calls, 100,000 tokens, $0.15 or 180 seconds, whichever comes first. Change these with the `TORTOISE_REVIEW_*` settings in [.env.example](.env.example).

The agent reads code but does not run it, so check its findings before acting on them.

## Project layout

| Folder | Contents |
| --- | --- |
| [backend/review_agent/](backend/review_agent/) | Agent loop, budget and evidence checks |
| [backend/review_tools/](backend/review_tools/) | Tools the agent can call |
| [backend/retrieval/](backend/retrieval/) | Lexical, semantic and relational search |
| [backend/knowledge/](backend/knowledge/) | Code parsing, chunking and summaries |
| [backend/ingestion/](backend/ingestion/) | Repository cloning and syncing |
| [frontend/](frontend/) | Dashboard |
| [observability/](observability/) | Optional Langfuse tracing |

## Tests

```sh
LANGFUSE_TRACING_ENABLED=false python -m unittest discover
```
