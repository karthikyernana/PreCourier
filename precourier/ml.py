"""P(RTO) models in the standard library: PRD section 7.

Logistic regression is the interpretable baseline, gradient-boosted trees the
challenger, and the hand-written rule score the incumbent. All three are
isotonically calibrated on a held-out window, compared on a later one, and the
winner ships only if its calibration error is inside the merchant's bound.
Floats are fine here: a probability is quantised to ppm before it meets money.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

_ORDINAL = {
    "pincode_tier": {"metro": 0, "tier_1": 1, "tier_2": 2, "tier_3": 3},
    "distance_band": {"band_%d" % i: i for i in range(5)},
    "carrier_validation": {"valid": 0, "invalid": 1, "unreachable": 2,
                           "not_serviceable": 3},
}
_SKIP = ("category",)
MIN_ROWS = 200


def feature_names(payload: Mapping[str, Any]) -> List[str]:
    return sorted(k for k in payload if k not in _SKIP)


def vector(payload: Mapping[str, Any], names: Sequence[str]) -> List[float]:
    row = []
    for name in names:
        value = payload.get(name)
        if name in _ORDINAL:
            value = _ORDINAL[name].get(value, -1)
        row.append(-1.0 if value is None or isinstance(value, str)
                   else float(value))
    return row


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _logit(p: float) -> float:
    p = min(1 - 1e-6, max(1e-6, p))
    return math.log(p / (1 - p))


# -- logistic regression ---------------------------------------------------

def fit_logistic(rows: List[List[float]], labels: List[int], *,
                 epochs: int = 200, rate: float = 0.3,
                 l2: float = 0.01) -> Dict[str, Any]:
    n, width = len(rows), len(rows[0])
    mean = [sum(r[j] for r in rows) / n for j in range(width)]
    scale = [math.sqrt(sum((r[j] - mean[j]) ** 2 for r in rows) / n) or 1.0
             for j in range(width)]
    xs = [[(r[j] - mean[j]) / scale[j] for j in range(width)] for r in rows]
    weights, bias = [0.0] * width, _logit(sum(labels) / n)
    for _ in range(epochs):
        grad, grad_bias = [0.0] * width, 0.0
        for x, y in zip(xs, labels):
            err = _sigmoid(bias + sum(w * v for w, v in zip(weights, x))) - y
            grad_bias += err
            for j in range(width):
                grad[j] += err * x[j]
        bias -= rate * grad_bias / n
        weights = [w - rate * (g / n + l2 * w) for w, g in zip(weights, grad)]
    return {"mean": mean, "scale": scale, "weights": weights, "bias": bias}


# -- gradient boosted trees --------------------------------------------------

def _cuts(column: List[float], bins: int = 16) -> List[float]:
    ordered = sorted(set(column))
    if len(ordered) <= bins:
        return ordered[:-1]
    return sorted({ordered[i * len(ordered) // bins] for i in range(1, bins)})


def _tree(binned: List[List[int]], cuts: List[List[float]], idx: List[int],
          grad: List[float], hess: List[float], depth: int,
          min_leaf: int = 30, lam: float = 1.0) -> Any:
    g, h = sum(grad[i] for i in idx), sum(hess[i] for i in idx)
    leaf = -g / (h + lam)
    if depth == 0 or len(idx) < 2 * min_leaf:
        return leaf
    best: Optional[Tuple[float, int, int]] = None
    for feature, edges in enumerate(cuts):
        if not edges:
            continue
        column = binned[feature]
        gs, hs = [0.0] * (len(edges) + 1), [0.0] * (len(edges) + 1)
        ns = [0] * (len(edges) + 1)
        for i in idx:
            b = column[i]
            gs[b] += grad[i]
            hs[b] += hess[i]
            ns[b] += 1
        gl = hl = 0.0
        nl = 0
        for b in range(len(edges)):
            gl, hl, nl = gl + gs[b], hl + hs[b], nl + ns[b]
            if nl < min_leaf or len(idx) - nl < min_leaf:
                continue
            gain = (gl * gl / (hl + lam) + (g - gl) ** 2 / (h - hl + lam)
                    - g * g / (h + lam))
            if gain > 1e-9 and (best is None or gain > best[0]):
                best = (gain, feature, b)
    if best is None:
        return leaf
    _, feature, b = best
    left = [i for i in idx if binned[feature][i] <= b]
    right = [i for i in idx if binned[feature][i] > b]
    return [feature, cuts[feature][b],
            _tree(binned, cuts, left, grad, hess, depth - 1),
            _tree(binned, cuts, right, grad, hess, depth - 1)]


def _walk(node: Any, row: Sequence[float]) -> float:
    while isinstance(node, list):
        node = node[2] if row[node[0]] <= node[1] else node[3]
    return node


def fit_boosted(rows: List[List[float]], labels: List[int], *,
                trees: int = 60, depth: int = 3,
                rate: float = 0.08) -> Dict[str, Any]:
    n, width = len(rows), len(rows[0])
    cuts = [_cuts([r[j] for r in rows]) for j in range(width)]
    binned = []
    for j in range(width):
        binned.append([sum(1 for e in cuts[j] if r[j] > e) for r in rows])
    base = _logit(sum(labels) / n)
    raw, grown = [base] * n, []
    for _ in range(trees):
        probs = [_sigmoid(z) for z in raw]
        grad = [p - y for p, y in zip(probs, labels)]
        hess = [p * (1 - p) for p in probs]
        tree = _tree(binned, cuts, list(range(n)), grad, hess, depth)
        grown.append(tree)
        raw = [z + rate * _walk(tree, r) for z, r in zip(raw, rows)]
    return {"base": base, "rate": rate, "trees": grown}


# -- calibration and metrics -------------------------------------------------

def fit_isotonic(scores: Sequence[float], labels: Sequence[int],
                 block: int = 25) -> List[List[float]]:
    """Pool-adjacent-violators over small blocks. Returns [upper, value] steps."""
    pairs = sorted(zip(scores, labels))
    steps: List[List[float]] = []                  # [upper, sum, count]
    for start in range(0, len(pairs), block):
        chunk = pairs[start:start + block]
        steps.append([chunk[-1][0], float(sum(y for _, y in chunk)),
                      float(len(chunk))])
        while len(steps) > 1 and (steps[-2][1] / steps[-2][2]
                                  >= steps[-1][1] / steps[-1][2]):
            upper, total, count = steps.pop()
            steps[-1] = [upper, steps[-1][1] + total, steps[-1][2] + count]
    return [[u, (s + 0.5) / (c + 1.0)] for u, s, c in steps]


def calibrate(steps: List[List[float]], score: float) -> float:
    for upper, value in steps:
        if score <= upper:
            return value
    return steps[-1][1]


def evaluate(probs: Sequence[float], labels: Sequence[int]) -> Dict[str, Any]:
    n = len(labels)
    bins: List[List[float]] = [[0.0, 0.0, 0] for _ in range(10)]
    for p, y in zip(probs, labels):
        slot = bins[min(9, int(p * 10))]
        slot[0] += p
        slot[1] += y
        slot[2] += 1
    ece = sum(abs(s[0] - s[1]) for s in bins) / n
    ranked = sorted(zip(probs, labels), reverse=True)
    positives = sum(labels)
    negatives = n - positives
    # Ties share credit, or a constant score would look informative.
    tp = fp = 0
    auc = ap = 0.0
    i = 0
    while i < n:
        j = i
        while j < n and ranked[j][0] == ranked[i][0]:
            j += 1
        hits = sum(y for _, y in ranked[i:j])
        misses = (j - i) - hits
        if positives and negatives:
            auc += misses * (tp + hits / 2.0) / (positives * negatives)
        tp, fp = tp + hits, fp + misses
        if positives:
            ap += hits / positives * tp / (tp + fp)
        i = j
    ppm = lambda v: int(round(v * 1_000_000))
    return {
        "n": n,
        "brier_ppm": ppm(sum((p - y) ** 2 for p, y in zip(probs, labels)) / n),
        "ece_ppm": ppm(ece), "auc_ppm": ppm(auc), "pr_auc_ppm": ppm(ap),
        "reliability": [{"predicted_ppm": ppm(s[0] / s[2]),
                         "observed_ppm": ppm(s[1] / s[2]), "n": s[2]}
                        for s in bins if s[2]],
    }


# -- training and prediction ---------------------------------------------------

def raw_score(artefact: Mapping[str, Any], payload: Mapping[str, Any],
              rule_ppm: int) -> float:
    kind = artefact["kind"]
    if kind == "rule":
        return rule_ppm / 1_000_000
    row = vector(payload, artefact["features"])
    model = artefact["model"]
    if kind == "logistic":
        return _sigmoid(model["bias"] + sum(
            w * (v - m) / s for w, v, m, s in zip(
                model["weights"], row, model["mean"], model["scale"])))
    return _sigmoid(model["base"] + model["rate"] * sum(
        _walk(tree, row) for tree in model["trees"]))


def predict(artefact: Mapping[str, Any], payload: Mapping[str, Any],
            rule_ppm: int) -> float:
    return calibrate(artefact["calibration"],
                     raw_score(artefact, payload, rule_ppm))


def train(examples: Sequence[Tuple[Mapping[str, Any], int, int]], *,
          max_ece_ppm: int = 50_000) -> Dict[str, Any]:
    """Fit and compare on `(features, rule_ppm, returned)` rows in time order.

    Splits 60% fit, 20% calibrate, 20% test, never shuffled, so no model is
    judged on orders older than the ones it learned from.
    """
    if len(examples) < MIN_ROWS:
        raise ValueError("need at least %d labelled orders, got %d"
                         % (MIN_ROWS, len(examples)))
    a, b = len(examples) * 6 // 10, len(examples) * 8 // 10
    fit, held, test = examples[:a], examples[a:b], examples[b:]
    if len({y for _, _, y in fit}) < 2:
        raise ValueError("training needs both delivered and returned orders")
    names = feature_names(fit[0][0])
    rows = [vector(p, names) for p, _, _ in fit]
    labels = [y for _, _, y in fit]
    candidates = {
        "rule": {"kind": "rule", "features": names, "model": {}},
        "logistic": {"kind": "logistic", "features": names,
                     "model": fit_logistic(rows, labels)},
        "boosted": {"kind": "boosted", "features": names,
                    "model": fit_boosted(rows, labels)},
    }
    report = {}
    for name, artefact in candidates.items():
        artefact["calibration"] = fit_isotonic(
            [raw_score(artefact, p, r) for p, r, _ in held],
            [y for _, _, y in held])
        report[name] = evaluate([predict(artefact, p, r) for p, r, _ in test],
                                [y for _, _, y in test])
    report["rule_uncalibrated"] = evaluate(
        [r / 1_000_000 for _, r, _ in test], [y for _, _, y in test])
    winner = min(candidates, key=lambda k: report[k]["brier_ppm"])
    return {
        "winner": winner,
        "artefact": candidates[winner],
        "promotable": report[winner]["ece_ppm"] <= max_ece_ppm,
        "n_labels": len(examples),
        "metrics": report,
    }
