import math
import statistics
from collections import Counter


def compute_accuracy(y_true: list[str], y_pred: list[str]) -> float:
    if not y_true:
        return 0.0
    correct = sum(1 for a, b in zip(y_true, y_pred, strict=True) if a == b)
    return round(correct / len(y_true), 4)


def compute_macro_f1_precision_recall(y_true: list[str], y_pred: list[str]) -> dict[str, float]:
    labels = sorted(set(y_true) | set(y_pred))
    if not labels:
        return {"macro_precision": 0.0, "macro_recall": 0.0, "macro_f1": 0.0}
    precisions: list[float] = []
    recalls: list[float] = []
    f1s: list[float] = []
    for lbl in labels:
        tp = sum(1 for t, p in zip(y_true, y_pred, strict=True) if t == lbl and p == lbl)
        fp = sum(1 for t, p in zip(y_true, y_pred, strict=True) if t != lbl and p == lbl)
        fn = sum(1 for t, p in zip(y_true, y_pred, strict=True) if t == lbl and p != lbl)
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        precisions.append(prec)
        recalls.append(rec)
        f1s.append(f1)
    return {
        "macro_precision": round(statistics.mean(precisions), 4),
        "macro_recall": round(statistics.mean(recalls), 4),
        "macro_f1": round(statistics.mean(f1s), 4),
    }


def compute_confusion_matrix(y_true: list[str], y_pred: list[str]) -> dict[str, dict[str, int]]:
    matrix: dict[str, Counter[str]] = {}
    for t, p in zip(y_true, y_pred, strict=True):
        if t not in matrix:
            matrix[t] = Counter()
        matrix[t][p] += 1
    return {t: dict(cnt) for t, cnt in sorted(matrix.items())}


def compute_ece(
    confidences: list[float], correct_flags: list[bool], *, n_bins: int = 10
) -> float | None:
    """Compute Expected Calibration Error over [0, 1] probability bins."""
    if not confidences or len(confidences) != len(correct_flags):
        return None
    n = len(confidences)
    ece = 0.0
    for b in range(n_bins):
        lo = b / n_bins
        hi = (b + 1) / n_bins
        indices = [
            i
            for i, c in enumerate(confidences)
            if (lo <= c <= hi if b == n_bins - 1 else lo <= c < hi)
        ]
        if not indices:
            continue
        acc = sum(1 for i in indices if correct_flags[i]) / len(indices)
        avg_conf = sum(confidences[i] for i in indices) / len(indices)
        ece += (len(indices) / n) * abs(acc - avg_conf)
    return round(ece, 4)


def compute_percentiles(latencies_ms: list[float]) -> dict[str, float | None]:
    if not latencies_ms:
        return {"p50_ms": None, "p95_ms": None, "mean_ms": None}
    ordered = sorted(latencies_ms)
    n = len(ordered)
    p50_idx = min(n - 1, math.floor(0.50 * (n - 1)))
    p95_idx = min(n - 1, math.floor(0.95 * (n - 1)))
    return {
        "p50_ms": round(ordered[p50_idx], 3),
        "p95_ms": round(ordered[p95_idx], 3),
        "mean_ms": round(statistics.mean(ordered), 3),
    }
