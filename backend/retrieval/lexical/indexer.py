"""Publish a consistent generation; unchanged chunks never need a Git read on refresh."""

import hashlib
import json
import time

from .storage import CONFIGS, FIELDS, connection, table
from .tokenizer import TOKENIZERS, prepare


def field_values(doc, original, cleaned):
    return dict(
        path=doc["path"],
        symbol=doc["symbol"] or "",
        identifiers=" ".join(doc["identifiers"]),
        original=original,
        cleaned=cleaned,
        description=doc["description"],
        keywords=" ".join(doc["keywords"]),
    )


def represented(config, doc):
    return config != "C" or bool(doc["description"] or doc["keywords"])


def synchronize(storage, source, scope, rebuild, progress):
    start = time.perf_counter()
    docs = source.manifest(scope)
    total = len(docs)
    progress(0, total)
    read = source.reader(scope)
    counts = dict(added=0, modified=0, deleted=0, unchanged=0)
    with connection(storage.path(scope)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        storage.schema(db)
        if rebuild:
            for config in CONFIGS:
                for tokenizer in TOKENIZERS:
                    db.execute(f"DELETE FROM {table(config, tokenizer)}")
            db.execute("DELETE FROM docs")
        old = {r["chunk_id"]: r for r in db.execute("SELECT * FROM docs")}
        for i, doc in enumerate(docs, 1):
            encoded = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
            prev = old.pop(doc["chunk_id"], None)
            if prev and prev["fingerprint"] == fingerprint:
                counts["unchanged"] += 1
            else:
                if prev:
                    counts["modified"] += 1
                    rowid = prev["id"]
                    db.execute(
                        "UPDATE docs SET fingerprint=?,data=? WHERE id=?", (fingerprint, encoded, rowid)
                    )
                else:
                    counts["added"] += 1
                    rowid = db.execute(
                        "INSERT INTO docs(chunk_id,fingerprint,data) VALUES(?,?,?)",
                        (doc["chunk_id"], fingerprint, encoded),
                    ).lastrowid
                before = json.loads(prev["data"]) if prev else None
                values = field_values(doc, *read(doc))
                for tokenizer in TOKENIZERS:
                    tokens = {field: prepare(values[field], tokenizer) for field in FIELDS}
                    for config, fields in CONFIGS.items():
                        if before and all(
                            before.get(f) == doc.get(f)
                            for f in fields
                            if f not in ("original", "cleaned")
                        ):
                            if not {"original", "cleaned"}.intersection(fields) or (
                                before["content_hash"] == doc["content_hash"]
                                and before["file_key"] == doc["file_key"]
                            ):
                                continue
                        name = table(config, tokenizer)
                        if prev and represented(config, before):
                            db.execute(f"DELETE FROM {name} WHERE rowid=?", (rowid,))
                        if represented(config, doc):
                            args = [rowid, *(tokens[f] for f in fields)]
                            placeholders = ",".join("?" for _ in args)
                            db.execute(
                                f"INSERT INTO {name}(rowid,{','.join(fields)}) VALUES({placeholders})",
                                args,
                            )
            if i % 32 == 0 or i == total:
                progress(i, total)
        for prev in old.values():
            counts["deleted"] += 1
            for config in CONFIGS:
                for tokenizer in TOKENIZERS:
                    db.execute(f"DELETE FROM {table(config, tokenizer)} WHERE rowid=?", (prev["id"],))
            db.execute("DELETE FROM docs WHERE id=?", (prev["id"],))
        stats = dict(
            chunks=total,
            corpus_counts={c: sum(represented(c, d) for d in docs) for c in CONFIGS},
            duration_ms=(time.perf_counter() - start) * 1000,
            updated_at=time.time(),
            **counts,
        )
        db.execute("INSERT OR REPLACE INTO publication VALUES(1,?)", (json.dumps(stats),))
    return stats
