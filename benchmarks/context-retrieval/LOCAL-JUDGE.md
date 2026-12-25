# Local judge: an open-weight model in Jev's place

Instructions for running this benchmark on a desktop PC with a GTX 1080-class GPU, with a local
open-weight model doing the job of Jev. The reader is the Claude Code session on that PC. Read all of it
before starting. Work through the steps in order, and keep to the rules at the end.

## What this benchmark is, and what you are replacing

Tortoise is an AI pull-request reviewer. Before it reviews a change, it has to pick which other code in
the repository the reviewer should read alongside the diff: the callers, callees and shared types the
change depends on. This benchmark measures how well different strategies pick that code within a token
budget (4K, 8K or 16K tokens). The answer key is ContextBench's gold: the code that was really needed.

For every change, a fixed list of candidate code fragments was prepared in advance on another machine.
That step needs Rust and full repository clones; you do not repeat it. Strategies only rank that list:

- **PPR** (Personalized PageRank over the code graph) and **RRF** (a fusion of three graph and text
  rankings) need no model.
- **Jev** is a paid relevance API. For each candidate it answers: *"How useful is this fragment for
  reviewing the correctness, security and behavioural impact of this diff?"*, scored 0 to 4 on a fixed
  rubric. It returns the probability of each score, and we use the expected value.
- **RRF + Jev 200**: Jev reranks RRF's top 200 candidates.
- **PPR + Jev** (`ppr_jev`), the best strategy so far: PPR's picks in the edited files, with the other
  slots filled by RRF + Jev's best picks.
- **PPR + Jev with a stopping rule** (`ppr_jev_cut@T+K`): the same, but it keeps only fragments scored at
  least T (plus PPR's first K picks in the edited files), so it stops before the budget is full. It
  raises precision.

**Your job:** answer the same questions with a local model instead of Jev, then measure whether
PPR + local judge is as good as PPR + Jev. All the plumbing exists. `judge = "local"` in a config makes
the benchmark send each question to an OpenAI-compatible chat endpoint (llama.cpp's `llama-server`). It
reads the probabilities of the first answer token over the digits 0 to 4, and stores the answers in the
same cache Jev's answers live in, under the model's own name (`context_retrieval/local_judge.py`). Every
strategy then runs unchanged.

Jev's results on the same changes are already in the data you will download, so every local number is
compared with Jev's on identical changes and identical candidates.

## The hardware, and what that means for the model

The PC has an i7-7700-class CPU (4 cores), 24 GB of RAM and a GTX 1080 or 1080 Ti (Pascal, 8 or 11 GB).
Pascal has no tensor cores and slow FP16, so in practice only quantised dense models of about 9B
parameters or fewer run fast enough. Each step asks about 50,000 questions (up to 200 per change, about
250 changes). Two consequences:

- **One request per question, with the server's prompt cache.** Each prompt is the instructions, then the
  diff (up to about 10K tokens), then one candidate (usually a few hundred tokens). `llama-server` keeps
  the last prompt in its cache, so for the second and later candidates of a change it only computes the
  candidate part. This is what makes the run take hours rather than days. It only works with **one
  server slot (`-np 1`) and `workers = 1`**, which the configs already set.
- **No thinking.** The score is read from the first generated token. Every request asks the chat template
  to switch thinking off (`enable_thinking: false`, which needs `--jinja`). `judge-check` fails if the
  first token still is not a digit; then also start the server with `--reasoning-budget 0`.

### Models

The user chose these two for the bake-off in step 3, run one after the other:

| Alias (use it as `--alias` and in `local:<alias>`) | Model | Quantisation | Size |
| --- | --- | --- | --- |
| `qwen3.5-4b` | Qwen3.5-4B | Q8_0 | ~4.5 GB |
| `qwen3.5-9b` | Qwen3.5-9B | Q5_K_M | ~6.5–7 GB |

They are newer than the instructions' author knows, so check before use:

- **Find the GGUFs.** Look on huggingface.co for the official Qwen GGUF repositories, or failing those
  unsloth's or bartowski's. Note the exact repository and file in NOTES.md.
- **Text only.** If the model also handles images, download only the main `.gguf`, not the `mmproj`
  file.
- **A recent llama.cpp build.** Use one that supports the model's architecture.

Then run `judge-check` (step 2) on each. A model that cannot pass it is out of the bake-off. This is
most likely if its architecture keeps a recurrent state that llama.cpp cannot reuse across prompts
(as Qwen3-Next did): every question would recompute the whole diff, and the run would take days.

Fallbacks, only for a model that fails `judge-check`. Both are non-thinking models known to work with
llama.cpp:

| Alias | Hugging Face GGUF | File | Size |
| --- | --- | --- | --- |
| `qwen3-4b-instruct-2507` | `unsloth/Qwen3-4B-Instruct-2507-GGUF` | `Qwen3-4B-Instruct-2507-Q8_0.gguf` | ~4.3 GB |
| `qwen2.5-coder-7b-instruct` | `bartowski/Qwen2.5-Coder-7B-Instruct-GGUF` | `Qwen2.5-Coder-7B-Instruct-Q5_K_M.gguf` | ~5.4 GB |

Not suitable:

- 30B mixture-of-experts models (too big for the card; CPU offload is far too slow on 4 cores).
- Models that cannot answer without reasoning first.
- Dedicated rerankers (they answer yes or no, not the 0 to 4 rubric).

No other model may be added after step 3 starts.

## Step 0: get the code

```bash
git clone https://github.com/ypatodkar/tortoise.git
cd tortoise
git checkout local-judge
cd benchmarks/context-retrieval
python -m venv .venv            # Python 3.11 or newer
```

From here on, `PY` means the virtualenv's Python: `.venv/bin/python` on Linux, `.venv\Scripts\python`
on Windows (PowerShell). Every command runs from `benchmarks/context-retrieval`.

```bash
PY -m pip install -r requirements-judge.txt
PY -m unittest discover -s tests
```

All tests should pass. Some will be reported as skipped: those need the full setup (diffctx), which you
do not need. Do not run `setup.sh`. A failure in `test_local_judge` or `test_core` blocks you: stop and
report it. Any other failure that only happens on Windows (paths, `git`): note it in NOTES.md and go on.

## Step 1: get the data

The user will give you a download link (valid for 7 days) and a SHA-256. Download the archive into
`benchmarks/context-retrieval`, check its SHA-256 (`sha256sum` on Linux, `Get-FileHash` on Windows),
and unpack it there (`tar -xf local-judge-data.tar` works on both). It creates:

- `work-tune/`: the 249 tuning changes (candidates, gold, dataset), Jev's answers, and Jev's results for
  run `94e6f022669b6fb7`.
- `work-confirm/`: the 249 held-out changes, the same contents, Jev's run `a4f8681da8af1e7b`.

Check that the data arrived intact by rebuilding Jev's two stopping-rule reports from it (no model needed):

```bash
PY -m context_retrieval cut-report --config configs/cut-tune.toml --workdir work-tune
PY -m context_retrieval cut-report --config configs/cut-confirm.toml --workdir work-confirm
```

The first must choose `ppr_jev_cut@1+10`, with precision at 8K 14.9% against PPR + Jev's 13.3%. The
second must say **Passed**, with recall 64.0% against 63.3% and precision 19.2% against 17.2%. If they
differ, stop and report.

## Step 2: the model server

Install llama.cpp (https://github.com/ggml-org/llama.cpp):

- **Windows:** from the releases page, the `bin-win-cuda-12.x-x64` zip plus the matching `cudart` zip,
  unpacked into one folder.
- **Linux:** build with CUDA toolkit 12.x:
  `cmake -B build -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=61 && cmake --build build -j --config Release`.

Use CUDA **12**: CUDA 13 dropped Pascal. If the CUDA build will not run on the card, the Vulkan build is
the fallback. Download the models into a `models/` folder outside the repository (for example
`hf download <repo> <file> --local-dir models`).

Start the server for one model at a time, and leave it running in its own terminal:

```bash
llama-server -m models/<the 4B file>.gguf --alias qwen3.5-4b \
  -ngl 999 -c 24576 -np 1 --jinja --host 127.0.0.1 --port 8080
```

Its log must show every layer offloaded to the GPU. If the card has 8 GB and loading fails, use
`-c 16384` (try this first for the 9B if it does not load at 24576). A prompt too long for the context is retried once with a shorter diff and fragment, and
marked `reduced` in its answer; a few are fine.

Then check it, as a run would use it:

```bash
PY -m context_retrieval judge-check --config configs/local-bakeoff.toml --jev-model local:qwen3.5-4b
```

It must print `OK`. It checks three things:

- The server serves that alias.
- The first token is a digit.
- The second question reuses the shared diff from the prompt cache. If this one fails, runs would be
  several times slower: fix it before going on (one slot, a recent llama-server).

It also checks that the changed function scores above an unrelated one. Repeat for each model when you
start its server.

## Step 3: choose the model (bake-off, about 30 to 90 minutes per model)

25 of the tuning changes, once per model. For each model, with its server running:

```bash
PY -m context_retrieval run --config configs/local-bakeoff.toml --workdir work-tune --jev-model local:<alias>
PY -m context_retrieval judge-report --config configs/local-bakeoff.toml --workdir work-tune \
  --jev-model local:<alias> --against configs/cut-tune.toml
```

Runs are resumable: after any interruption, run the same command again. Nothing is asked twice.
`judge-report` writes `work-tune/judge-report-<alias>.md` with:

- PPR + local judge against PPR + Jev on the same changes.
- The check that PPR is identical in both runs (it must say 25 of 25).
- How closely the two judges agree.
- The model's speed.

**Choice rule (fixed now, before any run):** the model with the highest PPR + judge recall at 8K. If two
are within 1 point, the faster one. Write down which model won and why.

## Step 4: tune the stopping rule (about 4 to 14 hours, depending on the model)

Set `jev_model = "local:<winner>"` in `configs/local-tune.toml` **and** `configs/local-confirm.toml`,
restart the server with the winner if needed, then:

```bash
PY -m context_retrieval estimate --config configs/local-tune.toml --workdir work-tune
PY -m context_retrieval run --config configs/local-tune.toml --workdir work-tune
PY -m context_retrieval cut-report --config configs/local-tune.toml --workdir work-tune
PY -m context_retrieval judge-report --config configs/local-tune.toml --workdir work-tune --against configs/cut-tune.toml
```

`estimate` prints how many questions are left and, once 20 are answered, the projected hours. The 25
bake-off changes are already done. `cut-report` writes `work-tune/cut-report-<winner>.md` and names the
chosen variant: its rule is fixed in `cut_report.py`, the same rule that chose Jev's. If it says no
variant qualifies, the stopping rule is skipped in step 5: say so, and leave `ppr_jev_cut` out of the
confirm config's strategies.

## Step 5: test once on the held-out changes (about 4 to 14 hours)

In `configs/local-confirm.toml` set `cut_thresholds = [T]` and `cut_protect = [K]` from the chosen
variant `ppr_jev_cut@T+K` (`@1.5` means T = 1.5 and K = 0). **Commit and push that config change before
running anything on work-confirm**, so the choice is on record before the results exist. Then:

```bash
PY -m context_retrieval freeze --config configs/local-confirm.toml --workdir work-confirm
PY -m context_retrieval run --config configs/local-confirm.toml --workdir work-confirm
PY -m context_retrieval cut-report --config configs/local-confirm.toml --workdir work-confirm
PY -m context_retrieval judge-report --config configs/local-confirm.toml --workdir work-confirm --against configs/cut-confirm.toml
```

**Questions this step answers (rules fixed now):**

1. **Can the local model replace Jev?** Yes if, in the judge-report, PPR + local judge's recall at 8K is
   within 3 points of PPR + Jev's: the clustered 95% lower bound of (local minus Jev) is above −3.
2. **Is it at least useful?** PPR + local judge against plain PPR, from the same report's tables (PPR
   alone: recall 55.9% at 8K on these changes).
3. **Does its stopping rule hold?** `cut-report` says Passed or Not passed, by the same rule as Jev's.

## Step 6: send the results back

```bash
mkdir -p results/local-judge
PY -m context_retrieval judge-export --config configs/local-tune.toml --workdir work-tune --file results/local-judge/<winner>-tune.jsonl.gz
PY -m context_retrieval judge-export --config configs/local-confirm.toml --workdir work-confirm --file results/local-judge/<winner>-confirm.jsonl.gz
```

For each bake-off loser, export its answers from work-tune with `--config configs/local-bakeoff.toml
--jev-model local:<alias>`. With these files, the main machine rebuilds every ranking without the model
(`judge-import`). Copy every `judge-report-*.md/.json` and `cut-report-*.md/.json` into
`results/local-judge/` as well. Add a `results/local-judge/NOTES.md` covering:

- The models and files used, the llama.cpp version, the GPU and its memory.
- The server command.
- The bake-off choice and why.
- The tuning choice.
- Run times.
- The three answers from step 5, in plain words.
- Anything that went wrong or was done differently from these instructions.

Commit those files on a new branch `local-judge-results`, made from `local-judge`, and push it. Do not
commit the `work-*` folders, the models or the archive.

## Rules

- **Do not change code under `context_retrieval/`, or any config setting other than those the steps name**
  (`jev_model`, `cut_thresholds`, `cut_protect`). Results must be comparable with Jev's. If something
  breaks, write down the exact error and stop rather than working around it in the scoring code. A fix
  that cannot change any score (say, a Windows path problem in a report) is acceptable if you describe it
  in NOTES.md.
- If you ever change the prompt in `local_judge.py`, raise its `PROMPT_VERSION`. But do not: the steps
  above never need it.
- Never look at work-confirm results before step 5's config is committed and frozen. Never re-run step 5
  with other settings after seeing its results. If it has to be redone, say so in NOTES.md.
- Never edit or delete `results.sqlite3` or `jev-cache.sqlite3` by hand. They hold Jev's answers and
  results, which cannot be re-bought from this machine.
- No API keys are needed or wanted on this machine. `TYPESAFE_API_KEY` stays unset.
- Long runs: start them so they survive a closed terminal (a separate terminal window left open, `tmux`
  on Linux), and keep the PC from sleeping. Interrupting is always safe: the same command resumes.
- Report numbers as the reports give them. If a result is bad, it is still the result.
