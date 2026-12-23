"""Paired bootstrap, repository-clustered bootstrap and Holm correction."""

import numpy as np

ROUNDS = 10_000
SEED = 7


def _clean(values, groups=None):
    keep = [i for i, v in enumerate(values) if v is not None]
    v = np.array([values[i] for i in keep], dtype=float)
    return v, (None if groups is None else [groups[i] for i in keep])


def mean(values):
    v, _ = _clean(values)
    return float(v.mean()) if len(v) else None


def interval(values, rounds=ROUNDS):
    """95% percentile interval of the mean, resampling instances."""
    v, _ = _clean(values)
    if len(v) < 2:
        return None
    rng = np.random.default_rng(SEED + len(v))
    means = v[rng.integers(0, len(v), size=(rounds, len(v)))].mean(axis=1)
    return [float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))]


def clustered(values, groups, rounds=ROUNDS):
    """(95% interval, two-sided p for mean != 0), resampling repositories with all their instances.
    Instances of one repository are not independent, so this is the conservative interval."""
    v, g = _clean(values, groups)
    names = sorted(set(g or []))
    if len(v) < 2 or len(names) < 2:
        return None, None
    index = np.array([names.index(x) for x in g])
    rng = np.random.default_rng(SEED + 1000 + len(v))
    counts = rng.multinomial(len(names), [1 / len(names)] * len(names), size=rounds)  # rounds x repos
    weights = counts[:, index]  # rounds x instances
    means = (weights * v).sum(axis=1) / np.maximum(weights.sum(axis=1), 1)
    p = min(1.0, 2 * min(float((means <= 0).mean()), float((means >= 0).mean())))
    if not v.any():
        p = 1.0
    return [float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))], p


def paired(pairs, groups, rounds=ROUNDS):
    """`pairs` [(a, b)] on identical instances; `groups` their repositories."""
    keep = [(a, b, g) for (a, b), g in zip(pairs, groups) if a is not None and b is not None]
    if not keep:
        return None
    d = [a - b for a, b, _ in keep]
    cl, p = clustered(d, [g for *_, g in keep], rounds)
    return {"n": len(d), "repositories": len({g for *_, g in keep}), "a": mean([a for a, _, _ in keep]),
            "b": mean([b for _, b, _ in keep]), "delta": mean(d), "ci": interval(d, rounds), "cluster_ci": cl, "p": p,
            "wins": sum(x > 1e-9 for x in d), "losses": sum(x < -1e-9 for x in d), "ties": sum(abs(x) <= 1e-9 for x in d)}


def holm(ps):
    """Holm-adjusted p-values, in input order. None stays None."""
    idx = sorted((i for i, p in enumerate(ps) if p is not None), key=lambda i: ps[i])
    out, running = [None] * len(ps), 0.0
    for rank, i in enumerate(idx):
        running = max(running, min(1.0, (len(idx) - rank) * ps[i]))
        out[i] = running
    return out


def percentile(values, q):
    v, _ = _clean(values)
    return float(np.quantile(v, q, method="inverted_cdf")) if len(v) else None
