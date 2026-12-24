"""RITA-style statistical beaconing baseline (Mahboubi et al., 2025, Eq. 5).

Computes per-feature and flow-level scores based on:

    stats_score = average(skewness_score, mad_score, smallness_score)

* ``skewness_score``: ``1 - |Bowley skewness|``, where Bowley skewness is
  ``(Q3 + Q1 - 2 * Q2) / (Q3 - Q1)`` (0 when ``Q3 == Q1``).
* ``mad_score``: ``1 - min(1, MAD / dispersion_scale)`` using the median
  absolute deviation around the median (clamped to ``[0, 1]``).
* ``smallness_score``: rewards compact dispersion/size relative to a
  configurable reference scale (``time_scale`` for inter-arrival dispersion,
  ``size_scale`` for payload/packet volume), matching RITA's assumption that
  beacons have small, regular payloads and tight inter-arrival distributions.

Higher score in ``[0, 1]`` indicates stronger statistical beaconing regularity.
"""

import math
import numbers

import numpy as np


DEFAULT_CONFIG = {
    "min_events": 5,
    "features": ["time_deltas", "bytes_sent"],
    # Reference scales matching Active Countermeasures RITA heuristics.
    "ts_mad_scale": 30.0,
    "ts_smallness_scale": 60.0,
    "ds_mad_scale": 128.0,
    "ds_smallness_scale": 8192.0,
    "pkt_mad_scale": 10.0,
    "pkt_smallness_scale": 100.0,
}


def _rita_config(config=None):
    if isinstance(config, int) and not isinstance(config, bool):
        return dict(DEFAULT_CONFIG, min_events=config)
    if config is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(config, dict):
        raise ValueError("RITA config must be a JSON object.")
    nested = config.get("rita")
    values = nested if isinstance(nested, dict) else config
    merged = dict(DEFAULT_CONFIG)
    merged.update({key: values[key] for key in DEFAULT_CONFIG if key in values})
    if isinstance(merged["min_events"], bool) or not isinstance(merged["min_events"], int) or merged["min_events"] < 2:
        raise ValueError("RITA min_events must be an integer >= 2.")
    if not isinstance(merged["features"], list) or not merged["features"]:
        raise ValueError("RITA features must be a nonempty list.")
    return merged


def _bowley_skewness(values):
    q1, q2, q3 = np.percentile(values, [25.0, 50.0, 75.0])
    iqr = float(q3 - q1)
    if iqr <= 1e-12:
        return 0.0
    skew = float((q3 + q1 - 2.0 * q2) / iqr)
    return max(-1.0, min(1.0, skew))


def _feature_rita_score(values, feature_name, settings):
    arr = np.asarray(values, dtype=float)
    if arr.size == 0 or not np.isfinite(arr).all() or np.any(arr < 0):
        return None, {}, f"{feature_name}_invalid_values"

    median = float(np.median(arr))
    mad = float(np.median(np.abs(arr - median)))
    skew = _bowley_skewness(arr)
    skewness_score = max(0.0, min(1.0, 1.0 - abs(skew)))

    if feature_name == "time_deltas":
        # Relative + absolute dispersion around median interval.
        denom = max(median, settings["ts_mad_scale"])
        mad_score = max(0.0, min(1.0, 1.0 - mad / denom))
        # RITA ts_smallness: rewards tight dispersion relative to ts_smallness_scale.
        iqr = float(np.percentile(arr, 75.0) - np.percentile(arr, 25.0))
        smallness_score = max(0.0, min(1.0, 1.0 - min(iqr, settings["ts_smallness_scale"]) / settings["ts_smallness_scale"]))
    elif feature_name == "total_packets":
        denom = max(median, settings["pkt_mad_scale"])
        mad_score = max(0.0, min(1.0, 1.0 - mad / denom))
        smallness_score = max(0.0, min(1.0, 1.0 - min(median, settings["pkt_smallness_scale"]) / settings["pkt_smallness_scale"]))
    else:
        # Data size / bytes_sent / durations
        denom = max(median, settings["ds_mad_scale"])
        mad_score = max(0.0, min(1.0, 1.0 - mad / denom))
        smallness_score = max(0.0, min(1.0, 1.0 - min(median, settings["ds_smallness_scale"]) / settings["ds_smallness_scale"]))

    score = round(float((skewness_score + mad_score + smallness_score) / 3.0), 6)
    details = {
        "d": int(arr.size),
        "status": "ok",
        "skip_reason": "",
        "skewness_score": round(skewness_score, 6),
        "mad_score": round(mad_score, 6),
        "smallness_score": round(smallness_score, 6),
        "median": round(median, 6),
        "mad": round(mad, 6),
    }
    return score, details, ""


def score_flow(flow, config=None):
    """Score one flow using RITA statistical heuristics (Eq. 5)."""
    if not isinstance(flow, dict) or "flow_id" not in flow:
        raise ValueError("Each flow must be a JSON object with flow_id.")
    settings = _rita_config(config)

    event_count = flow.get("event_count")
    if isinstance(event_count, bool) or not isinstance(event_count, int) or event_count < 1:
        # Fallback if event_count is omitted on ad-hoc flows
        deltas = flow.get("time_deltas")
        if isinstance(deltas, list):
            event_count = len(deltas) + 1
        else:
            raise ValueError("Flow is missing a valid integer event_count.")

    feature_scores = {}
    feature_details = {}
    skip_reasons = []

    if event_count < settings["min_events"]:
        reason = f"fewer_than_{settings['min_events']}_events"
        for feature in settings["features"]:
            feature_scores[feature] = None
            feature_details[feature] = {"d": 0, "status": "skipped", "skip_reason": reason}
        return {
            "flow_id": flow["flow_id"],
            "method": "rita_statistical_baseline",
            "event_count": event_count,
            "score": None,
            "status": "skipped",
            "skip_reason": reason,
            "reason": reason,
            "feature_scores": feature_scores,
            "feature_details": feature_details,
        }

    for feature in settings["features"]:
        raw = flow.get(feature)
        if not isinstance(raw, list) or not raw:
            reason = f"{feature}_missing"
            feature_scores[feature] = None
            feature_details[feature] = {"d": 0, "status": "skipped", "skip_reason": reason}
            skip_reasons.append(f"{feature}: {reason}")
            continue
        if any(isinstance(x, bool) or not isinstance(x, numbers.Real) or not math.isfinite(float(x)) for x in raw):
            reason = f"{feature}_invalid_values"
            feature_scores[feature] = None
            feature_details[feature] = {"d": len(raw), "status": "skipped", "skip_reason": reason}
            skip_reasons.append(f"{feature}: {reason}")
            continue
        if feature == "time_deltas" and sum(float(x) for x in raw) <= 0.0:
            reason = "zero_mean_time_delta"
            feature_scores[feature] = None
            feature_details[feature] = {"d": len(raw), "status": "skipped", "skip_reason": reason}
            skip_reasons.append(f"{feature}: {reason}")
            continue

        score, details, reason = _feature_rita_score(raw, feature, settings)
        feature_scores[feature] = score
        if score is None:
            feature_details[feature] = {"d": len(raw), "status": "skipped", "skip_reason": reason}
            skip_reasons.append(f"{feature}: {reason}")
        else:
            feature_details[feature] = details

    valid = [s for s in feature_scores.values() if s is not None]
    if valid:
        overall = round(float(sum(valid) / len(valid)), 6)
        status = "ok"
    else:
        overall = None
        status = "skipped"

    reason_text = "; ".join(skip_reasons)
    return {
        "flow_id": flow["flow_id"],
        "method": "rita_statistical_baseline",
        "event_count": event_count,
        "score": overall,
        "status": status,
        "skip_reason": reason_text,
        "reason": reason_text,
        "feature_scores": feature_scores,
        "feature_details": feature_details,
    }


def score_flows(flows, config=None):
    if isinstance(flows, dict):
        if "flows" not in flows:
            raise ValueError("Processed JSON payload is missing flows.")
        flows = flows["flows"]
    if not isinstance(flows, list):
        raise ValueError("flows must be a list.")
    return [score_flow(flow, config=config) for flow in flows]
