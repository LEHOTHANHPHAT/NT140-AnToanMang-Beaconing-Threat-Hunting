"""Benchmark baselines, paper ablation, and modernized models on labelled datasets.

Evaluates:
* ``baseline_cv``       — Simple timing CV baseline ``1 / (1 + CV)``
* ``rita``              — Paper Eq. (5) RITA statistical baseline
* ``paper_ensemble``    — Direct reproduction of Mahboubi et al. (2025) Eq. 1-4
                          (HMM 2..5 states by likelihood + classical TSD Eq. 2)
* ``hmm``               — Upgraded BIC Gaussian HMM with CV regularity
* ``ct_hmm``            — Upgraded exact Van Loan CT-HMM with BIC + CV regularity
* ``tsd``               — Upgraded robust STL + auto-period + MAD/scale scoring
* ``spectral``          — Modern Spectral (FFT/Lomb-Scargle) + Entropy detector
* ``ensemble``          — Modernized NetSpectra Sentinel (CT-HMM + STL TSD + Spectral)

Reports both supervised dev-threshold metrics (F1, Precision, Recall, FPR) and
the paper's unsupervised Top-p% Gray List metrics alongside ROC-AUC and PR-AUC.
"""

import argparse
import copy
import csv
import json
import math
import time
from pathlib import Path

from src.baselines import rita, statistical
from src.evaluation.evaluate_synthetic import calculate_metrics
from src.evaluation.metrics import evaluate_top_p, pr_auc, roc_auc, sweep_top_p
from src.models import ct_hmm, ensemble, hmm, spectral, tsd

MODELS = (
    "baseline_cv",
    "rita",
    "paper_ensemble",
    "hmm",
    "ct_hmm",
    "tsd",
    "spectral",
    "ensemble",
)


def load_labels(path):
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return {row["flow_id"]: row for row in csv.DictReader(handle)}


def _paper_ablation_config(base_config):
    cfg = copy.deepcopy(base_config)
    cfg["hmm"] = {
        **cfg.get("hmm", {}),
        "n_states": 5,
        "state_selection": "likelihood",
        "scoring_mode": "paper",
        "n_init": 1,
    }
    cfg["tsd"] = {
        **cfg.get("tsd", {}),
        "mode": "event",
        "decomposition": "classical",
        "period": 6,
        "scoring_mode": "paper",
        "z_threshold": 3.0,
    }
    cfg["ensemble"] = {
        **cfg.get("ensemble", {}),
        "state_model": "hmm",
        "partial_policy": "fallback",
        "use_spectral": False,
        "length_shrinkage_k": 0.0,
    }
    return cfg


def score_split(flows, config):
    """Return ({model: records}, {model: seconds})."""
    records, seconds = {}, {}

    start = time.perf_counter()
    records["baseline_cv"] = statistical.score_flows(
        flows, config.get("baseline", {}).get("min_events", 5)
    )
    seconds["baseline_cv"] = time.perf_counter() - start

    start = time.perf_counter()
    records["rita"] = rita.score_flows(flows, config)
    seconds["rita"] = time.perf_counter() - start

    paper_cfg = _paper_ablation_config(config)
    start = time.perf_counter()
    paper_hmm = hmm.score_flows(flows, paper_cfg)
    paper_tsd = tsd.score_flows(flows, paper_cfg)
    records["paper_ensemble"] = ensemble.score_flows(
        flows, paper_hmm, paper_tsd, paper_cfg
    )
    seconds["paper_ensemble"] = time.perf_counter() - start

    for name, module in (
        ("hmm", hmm),
        ("ct_hmm", ct_hmm),
        ("tsd", tsd),
        ("spectral", spectral),
    ):
        start = time.perf_counter()
        records[name] = module.score_flows(flows, config)
        seconds[name] = time.perf_counter() - start

    ens_cfg = config.get("ensemble", {})
    state_model = ens_cfg.get("state_model", "ct_hmm")
    use_spectral = bool(ens_cfg.get("use_spectral", True))
    start = time.perf_counter()
    records["ensemble"] = ensemble.score_flows(
        flows,
        records[state_model],
        records["tsd"],
        config,
        spectral_records=records["spectral"] if use_spectral else None,
    )
    seconds["ensemble"] = (
        time.perf_counter()
        - start
        + seconds[state_model]
        + seconds["tsd"]
        + (seconds["spectral"] if use_spectral else 0.0)
    )
    return records, seconds


def select_threshold(rows):
    if not rows:
        return None
    candidates = sorted(
        {r["score"] for r in rows}
        | {math.nextafter(max(r["score"] for r in rows), math.inf)}
    )
    sweep = [calculate_metrics(rows, t) for t in candidates]
    best = max(sweep, key=lambda m: (m["f1"] or 0.0, -(m["fpr"] or 0.0), m["threshold"]))
    return best["threshold"]


def joined_rows(records, labels):
    rows = []
    for record in records:
        label = labels[record["flow_id"]]
        rows.append({
            "flow_id": record["flow_id"],
            "pattern": label["pattern"],
            "actual": int(label["periodic_label"]),
            "score": record["score"],
            "status": record["status"],
            "skip_reason": record.get("skip_reason", ""),
        })
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("data/synthetic/evaluation-v1"))
    parser.add_argument("--config", type=Path, default=Path("configs/default.json"))
    parser.add_argument("--out-dir", type=Path, default=Path("outputs/model-evaluation-v1"))
    args = parser.parse_args(argv)

    config = json.loads(args.config.read_text(encoding="utf-8"))
    args.out_dir.mkdir(parents=True, exist_ok=True)

    split_rows, split_records, split_labels, split_seconds = {}, {}, {}, {}
    for split in ("dev", "test"):
        payload = json.loads((args.dataset / split / "groups.json").read_text(encoding="utf-8"))
        flows = payload["flows"] if isinstance(payload, dict) else payload
        labels = load_labels(args.dataset / split / "labels.csv")
        records, seconds = score_split(flows, config)
        split_records[split] = records
        split_labels[split] = labels
        split_rows[split] = {m: joined_rows(records[m], labels) for m in MODELS}
        split_seconds[split] = seconds

    summary, by_pattern, score_rows, top_p_rows = [], [], [], []
    for model in MODELS:
        test_rows = split_rows["test"][model]
        dev_scored = [r for r in split_rows["dev"][model] if r["score"] is not None]
        scored = [r for r in test_rows if r["score"] is not None]
        threshold = select_threshold(dev_scored)
        metrics = calculate_metrics(scored, threshold) if threshold is not None and scored else {}
        r_auc = roc_auc(scored)
        p_auc = pr_auc(scored)
        top20 = evaluate_top_p(split_records["test"][model], split_labels["test"], p_percent=20.0)
        summary.append({
            "model": model,
            "test_groups": len(test_rows),
            "scored": len(scored),
            "skipped": len(test_rows) - len(scored),
            "partial_scored": sum(r["status"] == "partial_scored" for r in test_rows),
            "roc_auc": round(r_auc, 4) if r_auc is not None else None,
            "pr_auc": round(p_auc, 4) if p_auc is not None else None,
            "dev_threshold": threshold,
            "f1": round(metrics["f1"], 4) if metrics.get("f1") is not None else None,
            "precision": round(metrics["precision"], 4) if metrics.get("precision") is not None else None,
            "recall": round(metrics["recall"], 4) if metrics.get("recall") is not None else None,
            "fpr": round(metrics["fpr"], 4) if metrics.get("fpr") is not None else None,
            "top20_precision": round(top20["precision"], 4) if top20.get("precision") is not None else None,
            "top20_fpr": round(top20["fpr"], 4) if top20.get("fpr") is not None else None,
            "test_seconds": round(split_seconds["test"][model], 2),
        })

        for sweep_row in sweep_top_p(
            split_records["test"][model],
            split_labels["test"],
            p_values=(5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 50.0),
        ):
            top_p_rows.append({
                "model": model,
                "p_percent": sweep_row["p_percent"],
                "gray_list_size": sweep_row["gray_list_size"],
                "precision": round(sweep_row["precision"], 4) if sweep_row["precision"] is not None else None,
                "recall": round(sweep_row["recall"], 4) if sweep_row["recall"] is not None else None,
                "fpr": round(sweep_row["fpr"], 4) if sweep_row["fpr"] is not None else None,
                "accuracy": round(sweep_row["accuracy"], 4) if sweep_row["accuracy"] is not None else None,
            })

        for pattern in sorted({r["pattern"] for r in test_rows}):
            group = [r for r in test_rows if r["pattern"] == pattern]
            values = [r["score"] for r in group if r["score"] is not None]
            by_pattern.append({
                "model": model,
                "pattern": pattern,
                "periodic_label": group[0]["actual"],
                "groups": len(group),
                "scored": len(values),
                "mean_score": round(sum(values) / len(values), 4) if values else None,
                "min_score": round(min(values), 4) if values else None,
                "max_score": round(max(values), 4) if values else None,
            })
        score_rows.extend({"model": model, **r} for r in test_rows)

    for name, rows in (
        ("summary.csv", summary),
        ("by_pattern.csv", by_pattern),
        ("top_p_sweep.csv", top_p_rows),
        ("test_scores.csv", score_rows),
    ):
        with (args.out_dir / name).open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    for row in summary:
        print(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
