"""Near-duplicate capture detection via 5-word shingle containment."""

import re

from knowledge_builder.text_fold import fold_strict

SHINGLE_SIZE = 5
MIN_SHINGLES = 40
CONTAINMENT_THRESHOLD = 0.8
_WORD_RE = re.compile(r"\w+")


def shingles(body: str) -> frozenset[tuple[str, ...]]:
    """Return distinct 5-word tuples over strictly folded word tokens."""
    words = _WORD_RE.findall(fold_strict(body))
    if len(words) < SHINGLE_SIZE:
        return frozenset()
    return frozenset(tuple(words[i : i + SHINGLE_SIZE]) for i in range(len(words) - SHINGLE_SIZE + 1))


def containment(a: frozenset, b: frozenset) -> float:
    """Overlap divided by the smaller set; 0.0 when either has fewer than MIN_SHINGLES."""
    if len(a) < MIN_SHINGLES or len(b) < MIN_SHINGLES:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def near_duplicate_pairs(
    bodies: dict[str, str],
    threshold: float = CONTAINMENT_THRESHOLD,
) -> list[tuple[str, str, float]]:
    """Return sorted (path_a, path_b, score) pairs matching identically or >= threshold."""
    paths = sorted(bodies)
    shingle_map = {path: shingles(bodies[path]) for path in paths}
    pairs: list[tuple[str, str, float]] = []
    for i, p1 in enumerate(paths):
        for p2 in paths[i + 1 :]:
            score = 1.0 if bodies[p1] == bodies[p2] else containment(shingle_map[p1], shingle_map[p2])
            if score >= threshold:
                pairs.append((p1, p2, score))
    return pairs


def cluster_keys(
    bodies: dict[str, str],
    threshold: float = CONTAINMENT_THRESHOLD,
) -> dict[str, str]:
    """Map each path to the lexicographically smallest path in its near-duplicate group."""
    paths = sorted(bodies)
    parent = {path: path for path in paths}

    def find(node: str) -> str:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for p1, p2, _score in near_duplicate_pairs(bodies, threshold=threshold):
        r1, r2 = find(p1), find(p2)
        if r1 == r2:
            continue
        if r1 < r2:
            parent[r2] = r1
        else:
            parent[r1] = r2

    return {path: find(path) for path in paths}
