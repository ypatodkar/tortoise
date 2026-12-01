"""Literal query terms; user text never becomes FTS5 operators."""

import re

IDENTIFIER = re.compile(r"\w+(?:\.\w+)*", re.UNICODE)
BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
TOKENIZERS = ("code", "standard")


def words(text):
    for match in IDENTIFIER.finditer(text):
        token = match.group()
        variants = [token]
        for part in token.split("."):
            variants.append(part)
            for component in part.split("_"):
                if component:
                    variants.extend(BOUNDARY.split(component))
        # Count repetitions across occurrences, not aliases of the same occurrence.
        seen = set()
        for term in variants:
            if term.casefold() not in seen:
                yield term
                seen.add(term.casefold())


def prepare(text, tokenizer):
    return " ".join(words(text)) if tokenizer == "code" else text


def field_tokens(value, tokenizer):
    return words(value) if tokenizer == "code" else (m.group() for m in re.finditer(r"[^\W_]+", value))


def query_terms(query, tokenizer, exact):
    if not isinstance(query, str) or len(query) > 512:
        raise ValueError("Enter a query of up to 512 characters.")
    query = query.strip()
    if exact:
        if IDENTIFIER.fullmatch(query):
            return [query]
        # FTS supplies candidates from the existing index. Verify punctuation
        # against the original field before accepting an exact literal match.
        return list(dict.fromkeys(t.casefold() for t in field_tokens(query, tokenizer)))[:64]
    tokens = field_tokens(query, tokenizer)
    return list(dict.fromkeys(t.casefold() for t in tokens))[:64]


def contains_identifier(value, term):
    return any(
        term == m.group().casefold() or term in m.group().casefold().split(".")
        for m in IDENTIFIER.finditer(value)
    )


def matches_exact(value, query):
    if IDENTIFIER.fullmatch(query):
        return contains_identifier(value, query.casefold())
    return re.search(r"(?<!\w)" + re.escape(query) + r"(?!\w)", value, re.IGNORECASE) is not None
