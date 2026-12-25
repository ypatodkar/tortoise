# Context retrieval benchmark

Measures which strategy best finds the code a reviewer needs to understand a Git diff. It is separate from Tortoise's production retrieval.

| Strategy | How it ranks |
| --- | --- |
| `ego` | Dependency graph expansion, two hops from the change |
| `ppr` | Personalized PageRank over the same graph |
| `bm25` | Shared identifiers with the changed code |
| `rrf` | Reciprocal rank fusion of the three above; a control showing what combining gives without an API |
| `union` | EGO and BM25 rankings interleaved (EGO 1, BM25 1, EGO 2, ...), duplicates dropped, no score fusion. Our construction: the diffctx paper defines no ranking-level union; its own pipeline unions graph and BM25 *discovery* before EGO scoring, which `diffctx` and `ego` already measure |
| `semantic` | Cosine similarity from a local embedding model, `ibm-granite/granite-embedding-small-english-r2` (47M parameters, Apache-2.0). The diff is the query, as for BM25 and Jev; each candidate's path, symbol and code (512 tokens) is the document. Chosen over `gte-modernbert-base` for throughput (297 against 84 fragments per second on an M3 Pro) before any result was seen |
| `bm25_semantic` | Reciprocal rank fusion of `bm25` and `semantic` |
| `aider` | Aider's repo-map (aider-chat 0.86.2) with diffctx's fair-input protocol: every repository file, plus the paths and identifiers visible in the diff. Its ranked definitions are mapped onto the shared candidates (the smallest candidate containing each), so it is packed and judged like the rest. Its own map is also scored, on file recall only, because it shows signatures rather than whole fragments |
| `diffctx` | diffctx as shipped: EGO scoring over the union of its graph, test-file and BM25 discovery, packed by its own selection and stopping rule. A selection, not a ranking |
| `hybrid` | Jev reranks the top N from `rrf`; one strategy per size in `hybrid_shortlists` (25, 50, 100, 200), reported as `hybrid@N` |
| `jev` | Jev scores every candidate from 0 to 4. Runs only on the instances in `jev_ids`, if set |
| `ppr_jev` | PPR decides the slots: its picks in the files the change edits stay, and every slot it would give to another file goes to the best remaining pick of RRF + Jev (largest shortlist), from any file. Uses that hybrid's Jev answers and is charged their cost. Runs only on `hybrid_ids` |

## Run it

You need Python 3.11+, Rust, Git, [uv](https://docs.astral.sh/uv/) for Aider, and about 10 GB of disk (6 GB kept after the full run: candidates, embeddings, the model and Aider's environment).

```sh
cd benchmarks/context-retrieval
./setup.sh
.venv/bin/python -m context_retrieval run --config configs/smoke.toml
```

The report is written to `work/report.md`. It also appears in Tortoise at `/context-retrieval`, under **Context retrieval** in the top bar.

To include Jev, create `benchmarks/context-retrieval/.env` with one line and run the same command again:

```sh
TYPESAFE_API_KEY=your-key
```

Git ignores this file. An exported `TYPESAFE_API_KEY` takes precedence, and the repository's root `.env` is the fallback. Finished local work is reused. Diffs and code fragments from the public benchmark repositories are sent to TypeSafe.

| Command | Purpose |
| --- | --- |
| `select` | List the instances a configuration picks |
| `pick --count 10` | Choose a representative subset for full Jev: every language, spread across patch sizes, no gold used |
| `cohort --count 200` | Choose the unseen RRF + Jev cohort by stratified systematic sampling (language share; within a language by repository, patch size and a seeded hash). No gold or result is used |
| `prepare` | Clone and run discovery and Aider for every instance, without scoring. Spends nothing. Never rewrites an existing candidate file: a new budget's diffctx selection or a missing Aider ranking goes to `work/extra/` |
| `embed` | Embed every prepared instance's candidates and diffs with the local model, cached by content. Resumable |
| `freeze` | Record the configuration and a hash of the scoring code. Unseen instances are evaluated only after this, and only while the code is unchanged |
| `estimate` | Price the Jev work left on prepared instances, against the cap |
| `run` | Run or resume, then write the report |
| `report` | Rebuild the report |
| `upload --s3-uri s3://bucket/prefix` | Copy results to S3, without clones |

The 50-instance pilot, in order, so the cost is known before anything is spent:

```sh
.venv/bin/python -m context_retrieval prepare --config configs/pilot50.toml
.venv/bin/python -m context_retrieval estimate --config configs/pilot50.toml
.venv/bin/python -m context_retrieval run --config configs/pilot50.toml
```

Jev answers are cached per diff and candidate, so the hybrids share answers with each other and with full Jev; each is still charged what it would cost alone in the report.

Filter with `--instances`, `--languages`, `--repositories`, `--ids` and `--seed`. Budgets, shortlist sizes and all other settings are in [config.py](context_retrieval/config.py). With the same seed and filters, a 50-instance sample is always the start of the 500-instance one.

### The expansion: 500 local, 250 with RRF + Jev

[expansion500.toml](configs/expansion500.toml) runs every local strategy on all 500 changes at 4K, 8K and 16K, and RRF + Jev (top 100 and top 200) on 250: the pilot's 50 plus 200 unseen changes. Full Jev does not run.

```sh
.venv/bin/python -m context_retrieval prepare --config configs/expansion500.toml
.venv/bin/python -m context_retrieval embed --config configs/expansion500.toml
.venv/bin/python -m context_retrieval estimate --config configs/expansion500.toml
.venv/bin/python -m context_retrieval freeze --config configs/expansion500.toml
.venv/bin/python -m context_retrieval run --config configs/expansion500.toml
```

The pilot's paid Jev answers are reused: its RRF rankings are unchanged, so the top 200 of each is already cached, and top 100 is a subset of top 200. The cap (`jev_cost_limit_usd = 3.0137`) is the ledger's $1.8137 plus $1.20; at the cap, local strategies continue and the cohort is completed in its sampled order as far as the money goes.

**Cohorts.** Results are reported four ways, each comparing strategies only on identical changes:

| Cohort | Changes | Headline budget | Role |
| --- | --- | --- | --- |
| Pilot | the first 50 of the seeded order | 4K | exploratory: examined before the expansion |
| Validation | the 200 unseen changes with RRF + Jev | 8K | confirmatory: evaluated only under the frozen configuration |
| Combined | pilot plus validation | 8K | descriptive |
| All 500 | every change, local strategies | 8K | confirmatory for local comparisons |

### Confirmation: PPR + Jev on the 249 held-out changes

On the validation cohort, PPR wins when the needed code sits next to the edit and RRF + Jev wins when it sits in other files, tests or far parts of the edited file. `ppr_jev` combines them; an offline estimate from saved validation selections, made after seeing them, puts it 6.2 points above PPR. [confirm249.toml](configs/confirm249.toml) tests that on the 249 changes where RRF + Jev never ran, with the comparisons fixed in the file before the run. `confirmatory = true` makes every change wait for `freeze`, though the run has no pilot.

```sh
./deploy/run-confirm.sh                       # prepare, estimate, freeze, run; in tmux
S3_URI=s3://your-bucket/confirm ./deploy/run-confirm.sh   # the same, then upload
```

It uses its own workdir, `work-confirm`, so its Jev ledger starts at $0 and its cap of $2.00 leaves the expansion's ledger alone. Expect about $1.10 of Jev (top 200 on each change; top 100 and `ppr_jev` reuse those answers) and roughly an hour of local work on 8 vCPUs (the README estimates 1–2 hours for 500 changes).

### Developer intent: PPR + Jev with the PR's title and description

[intent50.toml](configs/intent50.toml) compares `ppr_jev` (A) with `ppr_jev_title` (B) and `ppr_jev_desc` (C) on 50 changes. B and C show Jev the PR's original title, or its title and cleaned description (at most 300 estimated tokens), as untrusted data. Everything else is identical, and A's answers come from the earlier runs' caches.

```sh
python -m context_retrieval pr-metadata --config configs/intent50.toml --workdir work-intent  # needs gh; prints the hash
python -m context_retrieval pr-reclean  --config configs/intent50.toml --workdir work-intent  # re-clean offline after rule changes
python -m context_retrieval estimate    --config configs/intent50.toml --workdir work-intent
python -m context_retrieval freeze      --config configs/intent50.toml --workdir work-intent
python -m context_retrieval run         --config configs/intent50.toml --workdir work-intent
python -m context_retrieval intent-report --config configs/intent50.toml --workdir work-intent
```

Outside a full checkout, set `TORTOISE_PR_TEXT` to a copy of `backend/review_tools/pr_text.py`. Run `edbdf24244bcaa74` (2026-12-24) cost $0.45, and neither B nor C changed recall@8K on any change. See `work-intent/intent-report.md`.

### Stopping rule: PPR + Jev that stops before the budget is full

The packer fills every budget, while the median change needs about 1,650 tokens of gold, so precision at 8K is capped near 32% whatever the ranking. `ppr_jev_cut@T+K` keeps PPR + Jev's order but drops every fragment Jev scored below T (fragments outside the Jev shortlist have no score and are dropped too), except PPR's first K picks in the edited files. The budget becomes a ceiling. It uses PPR + Jev's cached answers, so it costs nothing.

```sh
python -m context_retrieval run        --config configs/cut-tune.toml    --workdir work-pprjev   # 12 variants; picks one
python -m context_retrieval cut-report --config configs/cut-tune.toml    --workdir work-pprjev
python -m context_retrieval freeze     --config configs/cut-confirm.toml --workdir work-confirm  # the pick only
python -m context_retrieval run        --config configs/cut-confirm.toml --workdir work-confirm
python -m context_retrieval cut-report --config configs/cut-confirm.toml --workdir work-confirm
```

Step 1 chose `ppr_jev_cut@1+10` on the 249 expansion changes by a rule fixed before the run (highest precision at 8K among variants within 3 points of PPR + Jev's recall). Step 2 tested it once on the 249 confirmation changes (run `a4f8681da8af1e7b`, 2026-12-24, $0): against PPR + Jev at 8K, precision 19.2% vs 17.2% (+2.0 pts, clustered CI [+0.6, +3.4]), recall 64.0% vs 63.3% (+0.7 [−1.8, +2.6]), cross-file recall +2.8 [+0.6, +4.8], 7,272 tokens used on average instead of 7,965. It passed its pre-registered rule. See `work-confirm/cut-report.md`.

### A local model in Jev's place

`judge = "local"` sends Jev's questions to an open-weight model behind an OpenAI-compatible endpoint
(llama.cpp's `llama-server`) instead (`context_retrieval/local_judge.py`). The model's answers go in
the same cache under `local:<model>`, every Jev-based strategy runs unchanged, and `judge-report`
compares the run with Jev's on the same changes. [LOCAL-JUDGE.md](LOCAL-JUDGE.md) walks through the whole
procedure for a desktop GPU: choose the model, tune the stopping rule, test once on the held-out
changes. `deploy/pack_local_judge.py` packs the data that needs. `judge-export` and `judge-import` move
a model's answers between machines, so any machine can rebuild the rankings without the model.

## Cost and time

Measured on 11 repositories, weighted by how often each appears in the dataset. Jev costs use the standard price of $0.042 per million tokens and a deliberately high token estimate.

| | 50 instances | 500 instances |
| --- | --- | --- |
| Local strategies, 3 workers | 5–15 min | 1–2 h |
| `jev` on every instance | about $8, 40 min | about $83, 6 h |
| `hybrid`, shortlists up to 200 | about $0.25 | about $2.50 |
| Pilot as configured (hybrids on 50, full Jev on 10) | estimated $2.02 | |
| Stored results | 60 MB | 600 MB |

Jev time assumes the default limit of 5 requests per second. Your TypeSafe account limit may differ. Large repositories dominate the cost: one sympy instance has 38,000 candidates.

`jev_cost_limit_usd` caps total spending recorded in the work directory, across runs. The estimate is reserved before each request, so parallel requests cannot pass the cap. At the cap, local strategies continue and a later run with a higher limit picks up where it stopped. `full500.toml` has a limit of $0, so you must choose one.

## How it works

1. Clone the repository, check out the base commit and commit the benchmark patch.
2. Run diffctx's discovery and fragmentation once. Every strategy ranks this same candidate list.
3. Score. Results are saved after each strategy and Jev answers after each request.
4. Compare with ContextBench's gold context, which is read only after all scoring is done.

diffctx is pinned to its `paper-v2` tag. [export-rankings.patch](diffctx/export-rankings.patch) adds one function that returns raw scores before filtering, core packing and budgeting, plus diffctx's own selections and their timings. It changes no diffctx algorithm. For the unchanged-context view, diffctx's budget is raised by what it spends on changed code and lowered until the unchanged code it keeps fits, so it works under the same rule as the other strategies.

Clones omit file contents until needed but keep full history, because diffctx reads the last 500 commits. A depth-1 clone would change EGO and PPR scores. Each clone is deleted when its repository is finished, and `max_repo_cache_gb` and `min_free_disk_gb` are enforced throughout.

## Reading the results

**Unchanged context** is the main view. The reviewer already has the changed fragments, so only the remaining gold counts. **Only the diff is free** also charges for the rest of each changed fragment, which is retrieved first. **All gold** counts and charges the changed fragments themselves, as diffctx does.

- **Recall@K**: share of gold spans at least half covered by the top K fragments.
- **Precision@K, MRR, nDCG**: a fragment is relevant if at least half of it is gold, or it covers at least half of a gold span.
- **Outside recall**: recall counting only gold in files the patch does not touch. 216 of the 500 instances have any.
- **Token budgets**: one packing rule for all strategies, reported apart from ranking. The oracle row packs with knowledge of the gold, so the gap to it is what ranking loses.
- **Discovery recall**: share of gold in the shared candidate set. Gold outside it is a discovery miss that no strategy can fix. Gold inside it that was not selected is a ranking miss.
- **Within and outside changed files**: the same ranking and selection, judged against the gold of each group. Precision covers only what was retrieved from that group.

- **Shortlist recall**: share of gold inside the top N of `rrf`, before any budget. The most a reranker of that shortlist can recover.
- **Recall per 1K, budget used**: recall divided by thousands of tokens used, and tokens used as a share of the budget.
- **diffctx paper metrics**: file recall and precision, non-trivial file recall, fragment recall and precision and line F1, computed as in diffctx's `benchmarks/adapters/evaluator.py`. Changed code is charged, gold files are the patch files plus every annotated file, and fragments hit on any line overlap.
- **Latency by phase**: shared discovery, graph build, scoring, fusion, Jev API (at the configured concurrency), diffctx's packing and our packing. P50 and P95 per strategy.
- **Wins, losses and ties**: per instance, every strategy against every other, with the mean difference and its 95% intervals.
- **Statistics**: a paired bootstrap over changes, and a bootstrap that resamples whole repositories (changes from one repository are not independent). Claims rest on the repository-clustered test, with Holm correction across the pre-specified comparisons behind the executive summary. A claim is *supported* only if every comparison behind it is significant in its favour, *exploratory* below 30 changes, and otherwise *not supported*, *mixed* or *contradicted*.
- **Where relevant code is lost**: never discovered; discovered but unable to fit even when chosen perfectly (budget); would fit but not chosen (ranking).
- **By language and change size**: the same strategies within each group.

The report opens with an executive summary answering eight fixed questions, each with its cohort, sample size and limitation. The quality-to-cost recommendation is the cheapest, then fastest, strategy on the combined cohort whose recall is not credibly below the best's (repository-clustered interval).

On the Context retrieval page, select a change to see its gold, what each strategy retrieved at each budget, and why a range was missed.

## Context budgets

Budgets are fixed: `budgets`, 2K, 4K and 8K by default and 4K, 8K and 16K in the expansion, applied the same way to every strategy. Rankings are computed once and packed into each budget, so budgets cost no extra API calls. The report also includes diffctx's own selection at these budgets and at its automatic one.

Diff-relative budgets (`ratios`, such as 1:1 to 5:1 context to changed code) are still supported but off by default. When set, a change whose diff and 1:1 context do not fit the model window (`review_window_tokens`, default the 922K input limit of `gpt-6.2-sol`) is split into related review units. No diff in this dataset comes close.

The headline metric is recall of unchanged context: within 4K tokens for the pilot, chosen before any Jev result was seen, and within 8K for the unseen cohorts, chosen before the expansion ran.

Known limits:

- ContextBench gold was annotated for fixing issues, not for reviewing diffs.
- Gold lines refer to the base commit. They are mapped through the patch, and spans that do not exist at that revision are dropped and counted.
- Jev sees each fragment with the diff, not with other fragments. Diffs over 12K tokens and fragments over 6K are truncated.
- Jev latency is total request time divided by the configured concurrency, so cached and live runs report the same number.
- Semantic latency covers embedding the diff and ranking. Embedding the candidates is indexing work done before review, and is reported separately as offline time.
- Aider ran once per change on the whole diff; for a change split into review units, each unit uses that ranking restricted to its candidates.

## Run on AWS

Nothing here creates AWS resources. AWS credits do not cover Jev, which TypeSafe bills.

1. Launch one Ubuntu 24.04 instance with 8 vCPUs and 32 GB of memory, such as `m7i.2xlarge`, and a 100 GB gp3 volume. Expect roughly $0.40 an hour plus $8 a month for the disk; check current prices for your region.
2. For uploads, attach an IAM role that allows `s3:ListBucket` on your bucket and `s3:GetObject` and `s3:PutObject` on its objects.
3. Copy this directory to the instance, then:

```sh
./deploy/bootstrap-ubuntu.sh
tmux new -s bench
echo "TYPESAFE_API_KEY=..." > .env
.venv/bin/python -m context_retrieval run --config configs/pilot50.toml
.venv/bin/python -m context_retrieval run --config configs/full500.toml --jev-cost-limit-usd 100
.venv/bin/python -m context_retrieval upload --s3-uri s3://your-bucket/context-retrieval
```

After an interruption, run the same command again. To continue on another machine, first download the results with `aws s3 sync s3://your-bucket/context-retrieval work`. Upload only while no run is active. Terminate the instance and delete its volume when you finish.

## Publish the results site

The results page also builds as a standalone static site, published at
https://tortoise.ypatodkar.com/. It reads `work/`, `work-confirm/` and `work-pprjev/` and
never writes to them; local paths in error messages are shortened to `~/` in the published copy.

```sh
cd frontend
npm run build:results            # dist-results/: the page, data/results.json and the change files
npm run preview:results          # check it at http://localhost:4173/
```

Publish by committing the contents of `frontend/dist-results/` to the `gh-pages` branch. GitHub
Pages serves that branch at the domain in its `CNAME` file (`RESULTS_DOMAIN`, default
`tortoise.ypatodkar.com`). For a github.io project address instead, build with
`RESULTS_DOMAIN= RESULTS_BASE=/tortoise/`.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests -t .
```
