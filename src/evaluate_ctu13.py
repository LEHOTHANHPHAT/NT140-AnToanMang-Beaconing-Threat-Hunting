"""Evaluate beaconing detection models on real CTU-13 captures (Mahboubi et al., 2025).

Reads preprocessed CTU-13 ``flows.json`` (schema 1.1, strictly without labels)
and ``labels.json`` (joined ONLY after scoring by ``flow_id``). Evaluates:

* ``baseline_cv``       — Simple timing CV baseline ``1 / (1 + CV)``
* ``rita``              — Paper Eq. (5) RITA statistical baseline
* ``isolation_forest``  — Unsupervised Isolation Forest on flow statistics
* ``paper_ensemble``    — Paper Eq. (1-4) reproduction (HMM likelihood + classical TSD)
* ``tsd``               — Modernized STL + auto-period TSD
* ``spectral``          — Modern Spectral (FFT/Lomb-Scargle) + Entropy detector
* ``ct_hmm``            — Exact Van Loan CT-HMM
* ``ensemble``          — Modernized NetSpectra Sentinel (CT-HMM + STL TSD + Spectral)
* ``ensemble_shrunk``   — Modernized NetSpectra with Empirical Bayes length shrinkage (k=10)

Reports ROC-AUC, PR-AUC, and unsupervised Top-p% Gray List metrics (p=5%, 20%
matching Table 3 & Fig. 4 of Mahboubi et al., JNCA 2025). Note: CTU-13 labels
identify botnet vs. normal/background flows (not verified C2-only ground truth);
this distinction is preserved explicitly in outputs and reports.
"""

import argparse
import copy
import csv
import json
import time
from pathlib import Path

import numpy as np
from sklearn.ensemble import IsolationForest

from src.baselines import rita, statistical
from src.evaluation.metrics import evaluate_top_p, pr_auc, roc_auc, sweep_top_p
from src.models import ct_hmm, ensemble, hmm, spectral, tsd


# Reference numbers reported in Mahboubi et al. (JNCA 2025), Table 3 (at p=20%).
PAPER_TABLE3_REFERENCE = {
    5: {"paper_nss_auc": 0.65, "paper_nss_prec": 0.50, "paper_nss_acc": 0.6465, "paper_nss_fpr": 0.0104,
        "paper_stat_auc": 0.28, "paper_stat_prec": 0.25, "paper_eif_auc": 0.6661},
    6: {"paper_nss_auc": 0.7512, "paper_nss_prec": 1.00, "paper_nss_acc": 0.8500, "paper_nss_fpr": 0.0000,
        "paper_stat_auc": 0.29, "paper_stat_prec": 0.00},
    7: {"paper_nss_auc": 0.80, "paper_nss_prec": 1.00, "paper_nss_acc": 0.7991, "paper_nss_fpr": 0.0000,
        "paper_stat_auc": 0.54, "paper_stat_prec": 0.00},
    12: {"paper_nss_auc": 0.91, "paper_nss_prec": 1.00, "paper_nss_acc": 0.8540, "paper_nss_fpr": 0.0000,
         "paper_stat_auc": 0.94, "paper_stat_prec": 1.00},
}


def _score_isolation_forest(flows, random_seed=42):
    """Unsupervised Isolation Forest baseline over per-flow summary features."""
    vectors = []
    valid_indices = []
    for idx, flow in enumerate(flows):
        deltas = np.asarray(flow.get("time_deltas", []), dtype=float)
        nbytes = np.asarray(flow.get("bytes_sent", []), dtype=float)
        pkts = np.asarray(flow.get("total_packets", []), dtype=float)
        if deltas.size < 2 or nbytes.size < 2:
            continue
        dt_med = float(np.median(deltas))
        dt_mad = float(np.median(np.abs(deltas - dt_med)))
        b_med = float(np.median(nbytes))
        b_mad = float(np.median(np.abs(nbytes - b_med)))
        p_mean = float(np.mean(pkts)) if pkts.size else 0.0
        p_std = float(np.std(pkts)) if pkts.size else 0.0
        vectors.append([
            float(flow.get("event_count", nbytes.size)),
            float(np.mean(deltas)),
            float(np.std(deltas)),
            dt_med,
            dt_mad,
            float(np.mean(nbytes)),
            float(np.std(nbytes)),
            b_med,
            b_mad,
            p_mean,
            p_std,
        ])
        valid_indices.append(idx)

    records = [
        {
            "flow_id": flow["flow_id"],
            "method": "isolation_forest_baseline",
            "event_count": flow.get("event_count"),
            "score": None,
            "status": "skipped",
            "skip_reason": "insufficient_features",
            "reason": "insufficient_features",
        }
        for flow in flows
    ]
    if len(vectors) < 5:
        return records

    X = np.asarray(vectors, dtype=float)
    clf = IsolationForest(n_estimators=100, random_state=random_seed)
    clf.fit(X)
    # Negate decision_function so higher = more anomalous, then min-max to [0, 1].
    raw = -clf.score_samples(X)
    lo, hi = float(np.min(raw)), float(np.max(raw))
    norm = (raw - lo) / (hi - lo) if hi > lo else np.full_like(raw, 0.5)
    for pos, flow_idx in enumerate(valid_indices):
        records[flow_idx].update({
            "score": round(float(norm[pos]), 6),
            "status": "ok",
            "skip_reason": "",
            "reason": "",
        })
    return records


def _select_features(flows):
    if flows and all("total_packets" in f for f in flows):
        return ["time_deltas", "bytes_sent", "total_packets"]
    return ["time_deltas", "bytes_sent"]


def evaluate_scenario(
    data_dir,
    scenario_num,
    out_dir,
    min_events=12,
    n_states=3,
    n_init=1,
    n_iter=25,
    skip_cthmm=False,
):
    data_dir = Path(data_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    flows_payload = json.loads((data_dir / "flows.json").read_text(encoding="utf-8"))
    labels_payload = json.loads((data_dir / "labels.json").read_text(encoding="utf-8"))
    if flows_payload.get("run_id") != labels_payload.get("run_id"):
        raise ValueError("run_id mismatch between flows.json and labels.json")

    all_flows = flows_payload["flows"]
    flows = [f for f in all_flows if int(f.get("event_count", 0)) >= min_events]
    if not flows:
        raise ValueError(f"No flows with event_count >= {min_events} in {data_dir}")

    features = _select_features(flows)
    base_cfg = {
        "baseline": {"min_events": min_events},
        "rita": {"min_events": min_events, "features": features},
        "hmm": {
            "min_events": min_events,
            "n_states": n_states,
            "n_iter": 40,
            "n_init": n_init,
            "random_seed": 42,
            "state_selection": "bic",
            "scoring_mode": "regularized",
            "features": features,
        },
        "ct_hmm": {
            "min_events": min_events,
            "n_states": n_states,
            "n_iter": n_iter,
            "n_init": n_init,
            "tolerance": 1e-4,
            "random_seed": 42,
            "state_selection": "bic",
            "scoring_mode": "regularized",
            "q_update": "van_loan",
            "features": features,
        },
        "tsd": {
            "min_events": min_events,
            "mode": "event",
            "decomposition": "stl",
            "period": "auto",
            "max_auto_period": 12,
            "z_threshold": 3.0,
            "scoring_mode": "regularized",
            "features": features,
        },
        "spectral": {
            "min_events": min_events,
            "top_k_harmonics": 2,
            "use_lombscargle": True,
            "features": features,
        },
        "ensemble": {
            "state_model": "hmm" if skip_cthmm else "ct_hmm",
            "features": features,
            "partial_policy": "fallback",
            "use_spectral": True,
            "length_shrinkage_k": 0.0,
        },
    }

    # Strictly score ALL flows before inspecting labels.json.
    records = {}
    seconds = {}

    t0 = time.perf_counter()
    records["baseline_cv"] = statistical.score_flows(flows, min_events)
    seconds["baseline_cv"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    records["rita"] = rita.score_flows(flows, base_cfg)
    seconds["rita"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    records["isolation_forest"] = _score_isolation_forest(flows, random_seed=42)
    seconds["isolation_forest"] = time.perf_counter() - t0

    paper_cfg = copy.deepcopy(base_cfg)
    paper_cfg["hmm"].update({"n_states": min(5, max(3, n_states)), "state_selection": "likelihood", "scoring_mode": "paper", "n_init": 1})
    paper_cfg["tsd"].update({"decomposition": "classical", "period": 6, "scoring_mode": "paper"})
    paper_cfg["ensemble"].update({"state_model": "hmm", "use_spectral": False, "length_shrinkage_k": 0.0})
    t0 = time.perf_counter()
    p_hmm = hmm.score_flows(flows, paper_cfg)
    p_tsd = tsd.score_flows(flows, paper_cfg)
    records["paper_ensemble"] = ensemble.score_flows(flows, p_hmm, p_tsd, paper_cfg)
    seconds["paper_ensemble"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    records["tsd"] = tsd.score_flows(flows, base_cfg)
    seconds["tsd"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    records["spectral"] = spectral.score_flows(flows, base_cfg)
    seconds["spectral"] = time.perf_counter() - t0

    if skip_cthmm:
        t0 = time.perf_counter()
        records["hmm"] = hmm.score_flows(flows, base_cfg)
        seconds["hmm"] = time.perf_counter() - t0
        state_records = records["hmm"]
        state_sec = seconds["hmm"]
    else:
        t0 = time.perf_counter()
        records["ct_hmm"] = ct_hmm.score_flows(flows, base_cfg)
        seconds["ct_hmm"] = time.perf_counter() - t0
        state_records = records["ct_hmm"]
        state_sec = seconds["ct_hmm"]

    t0 = time.perf_counter()
    records["ensemble"] = ensemble.score_flows(
        flows, state_records, records["tsd"], base_cfg, spectral_records=records["spectral"]
    )
    seconds["ensemble"] = (time.perf_counter() - t0) + state_sec + seconds["tsd"] + seconds["spectral"]

    shrunk_cfg = copy.deepcopy(base_cfg)
    shrunk_cfg["ensemble"]["length_shrinkage_k"] = 10.0
    t0 = time.perf_counter()
    records["ensemble_shrunk"] = ensemble.score_flows(
        flows, state_records, records["tsd"], shrunk_cfg, spectral_records=records["spectral"]
    )
    seconds["ensemble_shrunk"] = (time.perf_counter() - t0) + state_sec + seconds["tsd"] + seconds["spectral"]

    # Join labels AFTER scoring is completely finished.
    label_by_id = {}
    cc_flows = 0
    for item in labels_payload["labels"]:
        cat = item["category"]
        cat_counts = item.get("category_counts", {})
        is_bot = 1 if (cat == "botnet" or (cat == "mixed" and cat_counts.get("botnet", 0) > 0)) else 0
        label_by_id[item["flow_id"]] = is_bot
        if item["flow_id"] in {f["flow_id"] for f in flows} and item.get("cc_annotated_rows", 0) > 0:
            cc_flows += 1

    flow_ids = {f["flow_id"] for f in flows}
    eligible_labels = {fid: label_by_id[fid] for fid in flow_ids}
    bot_count = sum(eligible_labels.values())

    summary_rows = []
    sweep_rows = []
    for model_name, model_records in records.items():
        joined = [
            {"flow_id": r["flow_id"], "score": r["score"], "actual": eligible_labels[r["flow_id"]]}
            for r in model_records
            if r["score"] is not None
        ]
        top5 = evaluate_top_p(model_records, eligible_labels, p_percent=5.0)
        top20 = evaluate_top_p(model_records, eligible_labels, p_percent=20.0)
        r_auc = roc_auc(joined)
        p_auc = pr_auc(joined)
        summary_rows.append({
            "scenario": scenario_num,
            "model": model_name,
            "flows_evaluated": len(flows),
            "scored": len(joined),
            "bot_flows": bot_count,
            "cc_annotated_flows": cc_flows,
            "features": "+".join(features),
            "roc_auc": round(r_auc, 4) if r_auc is not None else None,
            "pr_auc": round(p_auc, 4) if p_auc is not None else None,
            "top20_precision": round(top20["precision"], 4) if top20["precision"] is not None else None,
            "top20_recall": round(top20["recall"], 4) if top20["recall"] is not None else None,
            "top20_acc": round(top20["accuracy"], 4) if top20["accuracy"] is not None else None,
            "top20_fpr": round(top20["fpr"], 4) if top20["fpr"] is not None else None,
            "top5_precision": round(top5["precision"], 4) if top5["precision"] is not None else None,
            "top5_recall": round(top5["recall"], 4) if top5["recall"] is not None else None,
            "top5_fpr": round(top5["fpr"], 4) if top5["fpr"] is not None else None,
            "seconds": round(seconds[model_name], 2),
        })
        for sw in sweep_top_p(model_records, eligible_labels, p_values=(5.0, 10.0, 15.0, 20.0, 25.0, 30.0)):
            sweep_rows.append({
                "scenario": scenario_num,
                "model": model_name,
                "p_percent": sw["p_percent"],
                "gray_list_size": sw["gray_list_size"],
                "tp": sw["tp"],
                "fp": sw["fp"],
                "precision": round(sw["precision"], 4) if sw["precision"] is not None else None,
                "recall": round(sw["recall"], 4) if sw["recall"] is not None else None,
                "accuracy": round(sw["accuracy"], 4) if sw["accuracy"] is not None else None,
                "fpr": round(sw["fpr"], 4) if sw["fpr"] is not None else None,
            })

    with (out_dir / "summary.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(summary_rows[0]))
        writer.writeheader()
        writer.writerows(summary_rows)

    with (out_dir / "top_p_sweep.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(sweep_rows[0]))
        writer.writeheader()
        writer.writerows(sweep_rows)

    ref = PAPER_TABLE3_REFERENCE.get(scenario_num)
    if ref:
        (out_dir / "paper_table3_reference.json").write_text(
            json.dumps(ref, indent=2) + "\n", encoding="utf-8"
        )

    print(f"=== CTU-13 Scenario {scenario_num}: {len(flows)} flows ({bot_count} botnet, {cc_flows} CC-annotated) ===")
    for row in summary_rows:
        print(
            f"  {row['model']:18s} | ROC-AUC={row['roc_auc']} | PR-AUC={row['pr_auc']} | "
            f"Top20% Rec={row['top20_recall']} Prec={row['top20_precision']} ACC={row['top20_acc']} FPR={row['top20_fpr']} | "
            f"Top5% Rec={row['top5_recall']} | {row['seconds']}s"
        )
    if ref:
        print(f"  [Paper Table 3 Ref] NSS AUC={ref['paper_nss_auc']} Prec={ref['paper_nss_prec']} ACC={ref['paper_nss_acc']} | Stat AUC={ref['paper_stat_auc']}")
    return summary_rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--scenario", type=int, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--min-events", type=int, default=12)
    parser.add_argument("--n-states", type=int, default=3)
    parser.add_argument("--n-init", type=int, default=1)
    parser.add_argument("--n-iter", type=int, default=25)
    parser.add_argument("--skip-cthmm", action="store_true")
    args = parser.parse_args(argv)
    evaluate_scenario(
        data_dir=args.data_dir,
        scenario_num=args.scenario,
        out_dir=args.out_dir,
        min_events=args.min_events,
        n_states=args.n_states,
        n_init=args.n_init,
        n_iter=args.n_iter,
        skip_cthmm=args.skip_cthmm,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
