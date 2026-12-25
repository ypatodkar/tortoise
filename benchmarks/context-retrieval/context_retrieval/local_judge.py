"""A local open-weight model in Jev's place.

It asks the same question Jev is asked (same task text, same five-level rubric, the same clipped diff
and fragment), one candidate per request, to an OpenAI-compatible chat endpoint such as llama.cpp's
`llama-server`. The answer is read from the probabilities of the first generated token over the
digits 0-4, so the score is an expected value on 0-4, the same scale as Jev's. Answers go into the
same cache file under the model's own name, so every strategy built on Jev (RRF + Jev, PPR + Jev and
its stopping rule) runs unchanged and stores its results under its own fingerprint.

Like jev.py, this module only ever sees a diff and candidate fragments. Never gold.
"""

import gzip
import json
import math
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, urlunsplit

import requests

from .jev import RUBRIC, TASK, JevError, JevScorer, clip, estimate

# Part of every cache key and of the fingerprint: raise it whenever the prompt or the reading of
# the answer changes, so old answers are never mixed with new ones.
PROMPT_VERSION = "local-1"
PREFIX = "local:"
DIGITS = tuple(str(i) for i in range(len(RUBRIC)))
TOP_LOGPROBS = 20
RETRYABLE = {408, 429, 500, 502, 503, 504}
# Used once, if the server says a prompt does not fit its context window.
REDUCED_DIFF_TOKENS, REDUCED_FRAGMENT_TOKENS = 6_000, 1_500

SYSTEM = (
    "You decide which code a reviewer needs to read. You are shown a code change as a unified diff, "
    "then one candidate code fragment from the same repository.\n\n"
    f"Question: {TASK.replace('`candidate`', 'the candidate').replace('the `diff` state', 'the diff')}\n\n"
    "Score the candidate on this scale:\n"
    + "\n".join(f"{i} = {text}" for i, text in enumerate(RUBRIC))
    + "\n\nReply with the single digit only."
)


def messages(state, q):
    """Chat messages for one question. Everything before the candidate (instructions, then the diff) is
    the same for every candidate of a change, so the server reuses it from its prompt cache."""
    c = q["instructions"]["candidate"]
    user = (f"<diff>\n{state['diff']}\n</diff>\n\n<candidate>\nFile: {c['file_path']}\nSymbol: {c['symbol']}\n"
            f"Kind: {c['fragment_type']}\n<code>\n{c['source_code']}\n</code>\n</candidate>\n\nScore (0-4):")
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def model_name(jev_model):
    return jev_model.removeprefix(PREFIX)


def read_answer(data):
    """(score, confidence, probabilities, digit mass) from a chat completion with logprobs.
    Probabilities are those of the first token, over the digits, renormalised; if the server sent no
    logprobs, the generated digit counts as certain."""
    choice = data["choices"][0]
    probs = dict.fromkeys(DIGITS, 0.0)
    content = ((choice.get("logprobs") or {}).get("content") or [])
    if content:
        for t in content[0].get("top_logprobs") or []:
            token = str(t.get("token", "")).strip()
            if token in probs:
                probs[token] += math.exp(float(t["logprob"]))
    mass = sum(probs.values())
    if mass <= 0:
        text = ((choice.get("message") or {}).get("content") or "").strip()[:1]
        if text not in probs:
            raise ValueError(f"no digit 0-4 in the answer: {text!r}")
        probs[text], mass = 1.0, 0.0
    total = sum(probs.values())
    probs = {d: p / total for d, p in probs.items()}
    score = sum(int(d) * p for d, p in probs.items())
    return score, max(probs.values()), probs, mass


class LocalJudge(JevScorer):
    """Drop-in for JevScorer: the same plan, cache and answer format, from a local model."""

    def __init__(self, config, cache, session=None):
        super().__init__(config, cache, "", session)
        self.checked, self.lock = False, threading.Lock()

    def cache_key(self, state, q, version=None):
        return super().cache_key(state, q, PROMPT_VERSION)

    def score(self, diff, candidates, stats=None, pr=None):
        if pr:
            raise JevError("the local judge has no developer-intent prompt")
        state, _, keys, scores, batches = self.plan(diff, candidates)
        todo = [item for batch in batches for item in batch]
        if stats is not None:
            stats["sent"] = len(todo)
        if todo:
            self.check_model()
            # In shortlist order, so the server's prompt cache keeps the shared diff.
            with ThreadPoolExecutor(self.c.jev_concurrency) as pool:
                for key, answer in pool.map(lambda item: self.ask(diff, item), todo):
                    scores[key] = answer
        return {cid: scores[k] for cid, k in keys.items()}

    def models_url(self):
        u = urlsplit(self.c.jev_endpoint)
        return urlunsplit((u.scheme, u.netloc, "/v1/models", "", ""))

    def check_model(self):
        """Refuse to store answers under a name the server is not serving."""
        with self.lock:
            if self.checked:
                return
            try:
                r = self.session.get(self.models_url(), timeout=30)
                r.raise_for_status()
                served = [m.get("id") for m in r.json().get("data", [])]
            except (requests.RequestException, ValueError) as exc:
                raise JevError(f"Local model server not reachable at {self.models_url()}: {exc}") from exc
            if model_name(self.c.jev_model) not in served:
                raise JevError(f"Server serves {served}, not {model_name(self.c.jev_model)!r}: start llama-server with "
                               f"--alias {model_name(self.c.jev_model)} or fix jev_model")
            self.checked = True

    def ask(self, diff, item, reduced=False):
        key, q, tokens = item
        state = {"diff": clip(diff, REDUCED_DIFF_TOKENS if reduced else self.c.jev_diff_tokens)}
        if reduced:
            q = json.loads(json.dumps(q))
            q["instructions"]["candidate"]["source_code"] = clip(q["instructions"]["candidate"]["source_code"],
                                                                 REDUCED_FRAGMENT_TOKENS)
        body = {"model": model_name(self.c.jev_model), "messages": messages(state, q), "max_tokens": 1,
                "temperature": 0, "logprobs": True, "top_logprobs": TOP_LOGPROBS, "cache_prompt": True,
                # Hybrid thinking models (Qwen3 family) answer at once; templates without the switch ignore it.
                "chat_template_kwargs": {"enable_thinking": False}}
        failure = None
        for attempt in range(self.c.jev_retries + 1):
            start = time.monotonic()
            try:
                r = self.session.post(self.c.jev_endpoint, json=body, timeout=self.c.jev_timeout_seconds)
            except requests.RequestException as exc:
                failure = f"{type(exc).__name__}: {exc}"
            else:
                latency = (time.monotonic() - start) * 1000
                if r.status_code == 200:
                    return key, self.accept(key, r, latency, tokens, reduced)
                failure = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code == 400 and "context" in r.text.lower() and not reduced:
                    return self.ask(diff, (key, q, tokens), reduced=True)
                if r.status_code not in RETRYABLE:
                    raise JevError(failure)
            if attempt < self.c.jev_retries:
                time.sleep(min(30.0, 2.0**attempt) * random.uniform(0.5, 1.0))
        raise JevError(f"Gave up after {self.c.jev_retries + 1} attempts: {failure}")

    def accept(self, key, r, latency, tokens, reduced):
        try:
            data = r.json()
            score, confidence, probs, mass = read_answer(data)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise JevError(f"Unexpected answer from the local model: {type(exc).__name__} {exc}") from exc
        timings, usage = data.get("timings") or {}, data.get("usage") or {}
        used = int(usage.get("prompt_tokens") or tokens)
        answer = {"score": round(score, 4), "confidence": round(confidence, 4),
                  "probabilities": {d: round(p, 4) for d, p in probs.items()}, "digit_mass": round(mass, 4),
                  "model": self.c.jev_model, "tokens": used, "latency_ms": latency,
                  # Prompt tokens the server actually computed; the rest came from its prompt cache.
                  "evaluated_tokens": timings.get("prompt_n"), "reduced": reduced}
        # One ledger row per answer at no cost; the limit does not apply to a local model.
        row = self.cache.reserve(self.c.jev_model, 1, used, 0.0, math.inf)
        answer["request"] = row
        self.cache.settle(row, "ok", used, 0.0, latency, [(key, answer)])
        return answer


def make(config, cache, key):
    """The judge a configuration asks for: TypeSafe's Jev (only with an API key) or a local model."""
    if config.judge == "local":
        return LocalJudge(config, cache)
    return JevScorer(config, cache, key) if key else None


def speed(cache, model):
    """(answers, mean ms per answer, mean prompt tokens) for a local model, from the ledger."""
    with cache.lock:
        return cache.db.execute("SELECT count(*), avg(latency_ms), avg(input_tokens) FROM requests "
                                "WHERE model=? AND status='ok'", (model,)).fetchone()


def export(cache, model, path):
    """Every cached answer of one local model, as gzipped JSON lines of {"key", "data"}."""
    with cache.lock:
        rows = cache.db.execute("SELECT key, data FROM scores").fetchall()
    n = 0
    with gzip.open(path, "wt") as f:
        for key, data in rows:
            if json.loads(data).get("model") == model:
                f.write(json.dumps({"key": key, "data": json.loads(data)}) + "\n")
                n += 1
    return n


def load_answers(cache, path):
    """Adds exported answers to a cache (keys already there are kept), so another machine can rebuild
    every ranking from them without the model."""
    with gzip.open(path, "rt") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    with cache.lock:
        cache.db.execute("BEGIN IMMEDIATE")
        try:
            cache.db.executemany("INSERT OR IGNORE INTO scores VALUES(?,?)",
                                 [(r["key"], json.dumps(r["data"])) for r in rows])
            cache.db.execute("COMMIT")
        except BaseException:
            cache.db.execute("ROLLBACK")
            raise
    return len(rows)


def check(config, log=print):
    """Talks to the server like a run would, on a made-up change: the model is served under its name,
    answers carry digit probabilities, and the shared diff is reused from the prompt cache."""
    from .candidates import Candidate
    from .store import JevCache
    import tempfile
    from pathlib import Path

    diff = "".join(f"diff --git a/m{i}.py b/m{i}.py\n@@ -1,3 +1,3 @@\n def f{i}(x):\n-    return x + {i}\n"
                   f"+    return x * {i}\n" for i in range(150))
    picks = [Candidate("m3.py", 1, 2, "function", "f3", 20, "def f3(x):\n    return x * 3\n", False, {}),
             Candidate("zz.py", 1, 2, "function", "colour", 20, "def colour():\n    return 'blue'\n", False, {})]
    with tempfile.TemporaryDirectory() as d:
        cache = JevCache(Path(d) / "check.sqlite3")
        try:
            judge = LocalJudge(config, cache)
            judge.check_model()
            log(f"Server serves {model_name(config.jev_model)!r}.")
            state, _, keys, _, batches = judge.plan(diff, picks)
            items = [i for b in batches for i in b]
            answers = [judge.ask(diff, item)[1] for item in items]
        finally:
            cache.close()
    log(f"Prompt about {estimate(json.dumps(state)):,} estimated tokens of shared diff.")
    for c, a in zip(picks, answers):
        log(f"  {c.path:6} score {a['score']:.2f}  digits {a['probabilities']}  digit mass {a['digit_mass']:.2f}  "
            f"{a['latency_ms']:.0f} ms  prompt tokens computed {a['evaluated_tokens']} of {a['tokens']}")
    first, second = answers
    problems = []
    if min(first["digit_mass"], second["digit_mass"]) < 0.5:
        problems.append("the first token is often not a digit 0-4: the model may be thinking first (start "
                        "llama-server with --jinja, or add --reasoning-budget 0) or its chat template is off")
    if second["evaluated_tokens"] is not None and second["evaluated_tokens"] > 0.5 * second["tokens"]:
        problems.append("the second request recomputed the shared diff: prompt caching is off; runs will be "
                        "several times slower (use llama-server, one slot, cache_prompt on)")
    if first["score"] <= second["score"]:
        problems.append("the changed function did not score above an unrelated one: the model may be too weak")
    for p in problems:
        log(f"PROBLEM: {p}")
    log("OK" if not problems else f"{len(problems)} problem(s)")
    return not problems
