"""Unified evaluation metrics for beaconing threat hunting.

Implements both:
1. Standard threshold-based metrics (Precision, Recall, F1, Accuracy, FPR,
   Specificity) with explicit ``None`` for undefined ratios (never fabricates
   0.0 when a denominator is zero).
2. Ranking & unsupervised Gray List metrics from Mahboubi et al. (JNCA 2025,
   Sections 6.3-6.4, Table 3, Fig. 3-4): ROC-AUC, ROC curve coordinates,
   Top-p% Gray List evaluation (default p = 20%, sweep over p in [5%, 30%]),
   plus modern **PR-AUC (Average Precision)** for severely imbalanced traffic.
"""

import math


def _safe_ratio(numerator, denominator):
    if denominator <= 0:
        return None
    return numerator / denominator


def _normalise_label_map(labels):
    """Accept dict {flow_id: 0/1 or row dict} or list of label row dicts."""
    if isinstance(labels, dict):
        result = {}
        for flow_id, value in labels.items():
            if isinstance(value, dict):
                raw = value.get("actual", value.get("periodic_label", value.get("label")))
            else:
                raw = value
            result[str(flow_id)] = int(raw)
        return result
    if isinstance(labels, list):
        result = {}
        for row in labels:
            fid = str(row["flow_id"])
            raw = row.get("actual", row.get("periodic_label", row.get("label")))
            result[fid] = int(raw)
        return result
    raise ValueError("labels must be a dict or list of dicts.")


def _confusion_metrics(tp, fp, fn, tn):
    total = tp + fp + fn + tn
    precision = _safe_ratio(tp, tp + fp)
    recall = _safe_ratio(tp, tp + fn)
    fpr = _safe_ratio(fp, fp + tn)
    specificity = _safe_ratio(tn, tn + fp)
    accuracy = _safe_ratio(tp + tn, total)
    if precision is not None and recall is not None and (precision + recall) > 0:
        f1 = 2.0 * precision * recall / (precision + recall)
    elif precision == 0.0 and recall == 0.0:
        f1 = 0.0
    else:
        f1 = None
    return {
        "total_evaluated": total,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "accuracy": accuracy,
        "fpr": fpr,
        "specificity": specificity,
    }


def evaluate_predictions(labels, predictions):
    """Join binary predictions and ground-truth labels by ``flow_id``.

    ``predictions`` may be a dict ``{flow_id: 0/1 or record}`` or a list of
    dicts containing ``flow_id`` and ``predicted`` (or ``prediction``).
    Skipped items (``predicted is None``) are counted separately and never
    silently coerced to negative.
    """
    label_map = _normalise_label_map(labels)
    if isinstance(predictions, dict):
        pred_items = [
            {"flow_id": fid, "predicted": val["predicted"] if isinstance(val, dict) else val}
            for fid, val in predictions.items()
        ]
    elif isinstance(predictions, list):
        pred_items = predictions
    else:
        raise ValueError("predictions must be a dict or list of dicts.")

    tp = fp = fn = tn = 0
    skipped = 0
    unmatched = 0
    seen = set()

    for row in pred_items:
        fid = str(row["flow_id"])
        if fid in seen:
            raise ValueError(f"Duplicate flow_id in predictions: {fid}")
        seen.add(fid)
        if fid not in label_map:
            unmatched += 1
            continue
        pred = row.get("predicted", row.get("prediction"))
        if pred is None:
            skipped += 1
            continue
        actual = label_map[fid]
        pred_int = int(pred)
        if actual == 1 and pred_int == 1:
            tp += 1
        elif actual == 0 and pred_int == 1:
            fp += 1
        elif actual == 1 and pred_int == 0:
            fn += 1
        elif actual == 0 and pred_int == 0:
            tn += 1
        else:
            raise ValueError(f"Non-binary label/prediction for {fid}: actual={actual}, pred={pred_int}")

    result = _confusion_metrics(tp, fp, fn, tn)
    result["skipped"] = skipped
    result["unmatched_predictions"] = unmatched
    result["coverage"] = _safe_ratio(result["total_evaluated"], result["total_evaluated"] + skipped)
    return result


def roc_auc(rows):
    """Exact Mann-Whitney ROC-AUC over scored rows with ``score`` and ``actual``."""
    positives = [float(r["score"]) for r in rows if r.get("score") is not None and int(r["actual"]) == 1]
    negatives = [float(r["score"]) for r in rows if r.get("score") is not None and int(r["actual"]) == 0]
    if not positives or not negatives:
        return None
    wins = sum(
        1.0 if p > n else 0.5 if p == n else 0.0
        for p in positives
        for n in negatives
    )
    return wins / (len(positives) * len(negatives))


def pr_auc(rows):
    """Average Precision (PR-AUC) for imbalanced beaconing detection.

    Computes step-wise Average Precision ``sum_k (R_k - R_{k-1}) * P_k`` over
    descending scores (ties ordered conservatively with negatives before
    positives, matching worst-case tie handling or averaged via standard
    threshold grouping).
    """
    scored = [
        (float(r["score"]), int(r["actual"]))
        for r in rows
        if r.get("score") is not None
    ]
    total_pos = sum(label for _, label in scored)
    if total_pos == 0:
        return None

    # Group ties at identical score thresholds (matches sklearn average_precision_score).
    scored.sort(key=lambda pair: -pair[0])
    tp = 0
    fp = 0
    prev_recall = 0.0
    ap = 0.0
    idx = 0
    n = len(scored)
    while idx < n:
        threshold = scored[idx][0]
        while idx < n and scored[idx][0] == threshold:
            if scored[idx][1] == 1:
                tp += 1
            else:
                fp += 1
            idx += 1
        recall = tp / total_pos
        precision = tp / (tp + fp)
        ap += (recall - prev_recall) * precision
        prev_recall = recall
    return ap


def roc_curve_points(rows):
    """Return list of ``(fpr, tpr, threshold)`` tuples for ROC plotting."""
    scored = [
        (float(r["score"]), int(r["actual"]))
        for r in rows
        if r.get("score") is not None
    ]
    total_pos = sum(label for _, label in scored)
    total_neg = len(scored) - total_pos
    if total_pos == 0 or total_neg == 0:
        return []

    scored.sort(key=lambda pair: -pair[0])
    points = [(0.0, 0.0, math.inf)]
    tp = 0
    fp = 0
    idx = 0
    n = len(scored)
    while idx < n:
        threshold = scored[idx][0]
        while idx < n and scored[idx][0] == threshold:
            if scored[idx][1] == 1:
                tp += 1
            else:
                fp += 1
            idx += 1
        points.append((fp / total_neg, tp / total_pos, threshold))
    return points


def evaluate_top_p(records, labels, p_percent=20.0):
    """Unsupervised Top-p% Gray List evaluation (Mahboubi et al., Sec. 6.3-6.4).

    Ranks all scored flows descending by ``score`` (ties broken deterministically
    by ``flow_id`` ascending) and flags the top ``ceil(p% * N_scored)`` flows
    as gray-list candidates (predicted = 1); the rest are whitelisted (0).
    Skipped flows are excluded from ranking and reported explicitly.
    """
    if p_percent <= 0 or p_percent > 100:
        raise ValueError("p_percent must be in (0, 100].")
    label_map = _normalise_label_map(labels)

    scored = []
    skipped = 0
    for record in records:
        fid = str(record["flow_id"])
        if fid not in label_map:
            continue
        score = record.get("score")
        if score is None:
            skipped += 1
            continue
        scored.append({
            "flow_id": fid,
            "score": float(score),
            "actual": label_map[fid],
        })

    scored.sort(key=lambda r: (-r["score"], r["flow_id"]))
    n_scored = len(scored)
    gray_count = min(n_scored, max(1, math.ceil(n_scored * (p_percent / 100.0)))) if n_scored > 0 else 0

    predictions = [
        {
            "flow_id": row["flow_id"],
            "predicted": 1 if index < gray_count else 0,
        }
        for index, row in enumerate(scored)
    ]
    result = evaluate_predictions(label_map, predictions)
    result["p_percent"] = float(p_percent)
    result["gray_list_size"] = gray_count
    result["skipped"] = skipped
    result["coverage"] = _safe_ratio(n_scored, n_scored + skipped)
    result["roc_auc"] = roc_auc(scored)
    result["pr_auc"] = pr_auc(scored)
    result["cutoff_score"] = scored[gray_count - 1]["score"] if gray_count > 0 else None
    return result


def sweep_top_p(records, labels, p_values=(5.0, 10.0, 15.0, 20.0, 25.0, 30.0)):
    """Evaluate unsupervised Top-p% performance across multiple gray-list sizes."""
    return [evaluate_top_p(records, labels, p_percent=p) for p in p_values]
