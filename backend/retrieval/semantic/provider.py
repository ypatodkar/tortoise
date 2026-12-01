"""Embedding configuration, local estimates and provider-specific transports."""

import hashlib
import json
import math
import os
from email.utils import parsedate_to_datetime
import time
from dataclasses import dataclass
from functools import lru_cache

from types import SimpleNamespace

import requests
import numpy as np
import tiktoken
from backend.retrieval.lexical.storage import connection
from openai import OpenAI, APIConnectionError, APIStatusError

VOYAGE_MODEL = "voyage-code-4"
VOYAGE_DIMENSIONS = (256, 512, 1024, 2048)
MODELS = {
    VOYAGE_MODEL: (2048, 0.12),
    "text-embedding-3-small": (1536, 0.02),
    "text-embedding-3-large": (3072, 0.13),
}
VERSION = "contextual-code-v1"


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Config:
    model: str
    dimensions: int
    batch_size: int
    concurrency: int
    batch_tokens: int
    retries: int
    rpm: int
    tpm: int

    @classmethod
    def load(cls, model=None, dimensions=None):
        configured = os.getenv("TORTOISE_EMBED_MODEL", VOYAGE_MODEL)
        model = configured if model is None else model
        if not isinstance(model, str) or model not in MODELS:
            raise ValueError("Select a supported embedding model.")
        if dimensions is None:
            default = 1024 if model == VOYAGE_MODEL else MODELS[model][0]
            dimensions = (
                int(os.getenv("TORTOISE_EMBED_DIMENSIONS", default))
                if model == configured
                else default
            )
        if model == VOYAGE_MODEL and dimensions not in VOYAGE_DIMENSIONS:
            raise ValueError("Voyage dimensions must be 256, 512, 1024 or 2048.")
        if type(dimensions) is not int or not 1 <= dimensions <= MODELS[model][0]:
            raise ValueError("Invalid dimensions for the selected model.")

        def setting(name, default, low, high):
            value = int(os.getenv("TORTOISE_EMBED_" + name, default))
            if not low <= value <= high:
                raise ValueError("Invalid embedding setting: " + name)
            return value

        return cls(
            model,
            dimensions,
            setting("BATCH_SIZE", 32, 1, 2048),
            setting("CONCURRENCY", 3, 1, 32),
            setting("BATCH_TOKENS", 64000, 1, 300000),
            setting("RETRIES", 2, 0, 5),
            setting("RPM", 120, 1, 1000000),
            setting("TPM", 1000000, 1, 1000000000),
        )

    @property
    def provider(self):
        return "voyage" if self.model == VOYAGE_MODEL else "openai"

    def estimate_tokens(self, text):
        if self.provider == "voyage":
            # Conservative offline reservation including the provider retrieval prefix.
            return len(text.encode("utf-8")) + 64
        return count_tokens(text)

    def cost(self, tokens):
        return tokens * MODELS[self.model][1] / 1_000_000

    @property
    def identity(self):
        return (self.model, self.dimensions, VERSION)


@lru_cache(maxsize=1)
def tokenizer():
    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text):
    return len(tokenizer().encode_ordinary(text))


class RateGate:
    """Atomic rolling-minute limits shared by Flask workers and local CLI processes."""

    def __init__(self, path):
        self.path = path

    def _slot(self, config, tokens):
        with connection(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS slots(sent REAL, tokens INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS cooldown(id INTEGER PRIMARY KEY, until REAL)")
            now = time.time()
            db.execute("DELETE FROM slots WHERE sent <= ?", (now - 60,))
            row = db.execute("SELECT until FROM cooldown WHERE id=1").fetchone()
            if row and row[0] > now:
                return row[0] - now
            requests, used, first = db.execute(
                "SELECT count(*),coalesce(sum(tokens),0),min(sent) FROM slots"
            ).fetchone()
            if requests >= config.rpm or used + tokens > config.tpm:
                return max(0.001, first + 60 - now)
            db.execute("INSERT INTO slots VALUES(?,?)", (now, tokens))
            return 0

    def wait(self, config, tokens):
        if tokens > config.tpm:
            raise ValueError("The request exceeds the embedding TPM limit.")
        while delay := self._slot(config, tokens):
            time.sleep(delay)

    def defer(self, seconds):
        with connection(self.path) as db:
            db.execute(
                """INSERT INTO cooldown VALUES(1,?) ON CONFLICT(id) DO UPDATE SET
                until=max(cooldown.until,excluded.until)""",
                (time.time() + seconds,),
            )


class ProviderError(RuntimeError):
    def __init__(self, message, *, retry=False, uncertain=False, delay=0):
        super().__init__(message)
        self.retry, self.uncertain, self.delay = retry, uncertain, delay


class Provider:
    def __init__(self):
        if not os.getenv("OPENAI_API_KEY", "").strip():
            raise ValueError("Configure OPENAI_API_KEY on the server before requesting embeddings.")
        self.client = OpenAI(max_retries=0, timeout=45, base_url="https://api.openai.com/v1")

    def embed(self, cfg, texts, *, input_type="document"):
        try:
            result = self.client.embeddings.create(
                model=cfg.model, dimensions=cfg.dimensions, input=texts, encoding_format="float"
            )
        except APIConnectionError:
            raise ProviderError(
                "Embedding request lost its connection.", retry=True, uncertain=True
            ) from None
        except APIStatusError as e:
            status = e.status_code
            raise http_error("OpenAI", status, e.response.headers) from None
        return result


def http_error(name, status, headers):
    raw = headers.get("retry-after", "0")
    try:
        if "retry-after-ms" in headers:
            delay = float(headers["retry-after-ms"]) / 1000
        else:
            try:
                delay = float(raw)
            except ValueError:
                delay = parsedate_to_datetime(raw).timestamp() - time.time()
    except (ValueError, TypeError, OverflowError):
        delay = 0
    delay = max(0, delay) if math.isfinite(delay) else 0
    return ProviderError(
        f"{name} embedding request returned HTTP {status}.",
        retry=(status in (408, 429) or status >= 500) and delay <= 120,
        uncertain=status == 408 or status >= 500,
        delay=delay,
    )


class VoyageProvider:
    def __init__(self):
        self.key = os.getenv("VOYAGE_API_KEY", "").strip()
        if not self.key:
            raise ValueError(
                "Configure VOYAGE_API_KEY on the server before requesting Voyage embeddings."
            )

    def embed(self, cfg, texts, *, input_type):
        try:
            response = requests.post(
                "https://api.voyageai.com/v1/embeddings",
                headers={"Authorization": f"Bearer {self.key}"},
                json=dict(
                    model=cfg.model,
                    input=texts,
                    input_type=input_type,
                    output_dimension=cfg.dimensions,
                    output_dtype="float",
                    truncation=False,
                ),
                allow_redirects=False,
                timeout=45,
            )
        except requests.RequestException:
            raise ProviderError(
                "Voyage embedding request lost its connection.", retry=True, uncertain=True
            ) from None
        if response.status_code != 200:
            raise http_error("Voyage AI", response.status_code, response.headers)
        try:
            payload = response.json()
            if payload.get("model") != cfg.model or not isinstance(payload.get("data"), list):
                raise ValueError
            usage = payload.get("usage") or {}
            return SimpleNamespace(
                data=[
                    SimpleNamespace(index=row.get("index"), embedding=row.get("embedding"))
                    for row in payload["data"]
                    if isinstance(row, dict)
                ],
                usage=SimpleNamespace(prompt_tokens=usage.get("total_tokens")),
            )
        except (AttributeError, TypeError, ValueError):
            raise ProviderError(
                "Voyage returned an invalid embedding response.", uncertain=True
            ) from None


def validated(response, count, dimensions):
    """A duplicate response index invalidates only that item's result."""
    vectors, seen = {}, set()
    for item in getattr(response, "data", None) or ():
        index = getattr(item, "index", None)
        if type(index) is not int or not 0 <= index < count:
            continue
        if index in seen:
            vectors.pop(index, None)
            continue
        seen.add(index)
        try:
            array = np.asarray(getattr(item, "embedding", None), dtype="<f4")
            if array.shape != (dimensions,) or not np.isfinite(array).all():
                continue
            norm = np.linalg.norm(array.astype(np.float64))
            if norm > 0:
                vectors[index] = (array / norm).astype("<f4").tobytes()
        except (TypeError, ValueError, OverflowError):
            continue
    return vectors
