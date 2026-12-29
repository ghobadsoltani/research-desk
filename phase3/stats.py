"""Small, dependency-free statistics used by the rule miner.

Fisher's exact test is one-sided: we only ask whether a condition is enriched
in winners compared with matched controls. Benjamini-Hochberg keeps the false
discovery rate in check when many thresholds are tried.
"""

from __future__ import annotations

import math
from typing import Any, Sequence


def fisher_exact_one_sided(a: int, b: int, c: int, d: int) -> float:
    """P(X >= a) under the fixed-margin hypergeometric null."""
    n1, n2 = a + b, c + d
    k, total = a + c, n1 + n2
    if n1 == 0 or n2 == 0 or k == 0 or k == total:
        return 1.0
    denominator = math.comb(total, n1)
    lower = max(0, n1 - (total - k))
    upper = min(n1, k)
    tail = sum(
        math.comb(k, x) * math.comb(total - k, n1 - x)
        for x in range(max(a, lower), upper + 1)
    )
    return min(1.0, tail / denominator)


def benjamini_hochberg(items: Sequence[Any]) -> list[float]:
    """Return adjusted p-values in the same order as ``items``.

    Each item must expose a numeric ``p_value`` key.
    """
    count = len(items)
    if count == 0:
        return []
    order = sorted(range(count), key=lambda index: float(items[index]["p_value"]))
    adjusted = [1.0] * count
    running = 1.0
    for rank in range(count, 0, -1):
        index = order[rank - 1]
        running = min(running, float(items[index]["p_value"]) * count / rank)
        adjusted[index] = min(1.0, running)
    return adjusted


def quantile_thresholds(values: Sequence[float], count: int = 4) -> list[float]:
    """A few distinct observed cut points, so thresholds stay interpretable."""
    unique = sorted({float(value) for value in values if value is not None})
    if not unique:
        return []
    if len(unique) <= count:
        return unique
    return [
        unique[min(len(unique) - 1, int((position + 1) * len(unique) / (count + 1)))]
        for position in range(count)
    ]
