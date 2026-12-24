"""NetSpectra-style feature-wise ensemble with optional modern enhancements.

Per feature: ``max`` of the available component scores (state model, TSD, and
optional modern Spectral/Entropy branch) — matching Eq. (3) of Mahboubi et al.
(2025).
Per group: ``mean`` over the features that have at least one component score —
matching Eq. (4).

Modern optional enhancements (opt-in via config so default / paper tests stay
strictly comparable):
* ``use_spectral`` (default ``False``): includes the Spectral & Entropy branch
  when ``spectral_scores`` are supplied.
* ``length_shrinkage_k`` (default ``0.0``): Empirical Bayes confidence
  shrinkage toward neutral ``0.5`` for short flows:
  ``score_shrunk = (N / (N + k)) * score + (k / (N + k)) * 0.5``, preventing
  5-7 event coincidences from dominating Top-p% threat-hunting queues.
"""

import numbers


DEFAULT_CONFIG = {
    "state_model": "ct_hmm",
    "features": ["time_deltas", "bytes_sent"],
    "partial_policy": "fallback",
    "use_spectral": False,
    "length_shrinkage_k": 0.0,
}


def _ensemble_config(config=None):
    if config is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(config, dict):
        raise ValueError("Ensemble config must be a JSON object.")
    values = config.get("ensemble", config)
    if not isinstance(values, dict):
        raise ValueError("Ensemble config must be a JSON object.")
    merged = dict(DEFAULT_CONFIG)
    merged.update({key: values[key] for key in DEFAULT_CONFIG if key in values})

    if merged["state_model"] not in ("ct_hmm", "hmm"):
        raise ValueError("Ensemble state_model must be 'ct_hmm' or 'hmm'.")
    if merged["partial_policy"] not in ("strict", "fallback"):
        raise ValueError("Ensemble partial_policy must be 'strict' or 'fallback'.")
    if not isinstance(merged["features"], list) or not merged["features"]:
        raise ValueError("Ensemble features must be a nonempty list.")
    if any(not isinstance(feature, str) or not feature for feature in merged["features"]):
        raise ValueError("Ensemble feature names must be nonempty strings.")
    shrink_k = merged["length_shrinkage_k"]
    if isinstance(shrink_k, bool) or not isinstance(shrink_k, numbers.Real) or shrink_k < 0:
        raise ValueError("Ensemble length_shrinkage_k must be a nonnegative number.")
    return merged


def _feature_score_mapping(record):
    if record is None:
        return {}
    if isinstance(record, dict) and isinstance(record.get("feature_scores"), dict):
        return record["feature_scores"]
    if isinstance(record, dict):
        return record
    raise ValueError("Model score input must be a dict.")


def _apply_length_shrinkage(score, event_count, shrinkage_k):
    if score is None or shrinkage_k <= 0 or not isinstance(event_count, int) or event_count <= 0:
        return score
    weight = event_count / (event_count + float(shrinkage_k))
    return round(weight * float(score) + (1.0 - weight) * 0.5, 6)


def combine_scores(hidden_state_scores, tsd_scores, config=None, spectral_scores=None):
    """Combine state-model, TSD, and optional Spectral scores: max per feature, then mean."""
    settings = _ensemble_config(config)
    state_features = _feature_score_mapping(hidden_state_scores)
    tsd_features = _feature_score_mapping(tsd_scores)
    include_spectral = spectral_scores is not None
    spectral_features = _feature_score_mapping(spectral_scores) if include_spectral else {}

    feature_scores = {}
    partial_notes = []
    partial_used = False
    for feature in settings["features"]:
        branch_values = [
            state_features.get(feature),
            tsd_features.get(feature),
        ]
        if include_spectral:
            branch_values.append(spectral_features.get(feature))

        valid = [
            score for score in branch_values
            if isinstance(score, numbers.Real) and not isinstance(score, bool)
        ]
        if len(valid) < len(branch_values):
            if settings["partial_policy"] == "strict":
                feature_scores[feature] = None
                partial_notes.append(
                    f"{feature}: strict_skip because one branch is skipped"
                )
            elif valid:
                feature_scores[feature] = round(float(max(valid)), 6)
                partial_notes.append(
                    f"{feature}: partial_scored using available branch"
                )
                partial_used = True
            else:
                feature_scores[feature] = None
                partial_notes.append(
                    f"{feature}: skipped because all branches are skipped"
                )
            continue

        feature_scores[feature] = round(float(max(valid)), 6)

    if any(score is None for score in feature_scores.values()):
        score = None
        status = "skipped"
        if settings["partial_policy"] == "fallback":
            scored_features = [
                value for value in feature_scores.values() if value is not None
            ]
            if scored_features:
                score = round(
                    sum(scored_features) / len(scored_features),
                    6,
                )
                status = "partial_scored"
        skip_reason = "; ".join(partial_notes)
    else:
        score = round(
            sum(feature_scores.values()) / len(settings["features"]),
            6,
        )
        if partial_used:
            status = "partial_scored"
            skip_reason = "; ".join(partial_notes)
        else:
            status = "ok"
            skip_reason = ""

    return {
        "score": score,
        "status": status,
        "skip_reason": skip_reason,
        "feature_scores": feature_scores,
    }


def score_flow(flow, hidden_state_scores, tsd_scores, config=None, spectral_scores=None):
    """Return one ensemble flow record."""
    settings = _ensemble_config(config)
    if not isinstance(flow, dict) or "flow_id" not in flow:
        raise ValueError("Flow is missing flow_id.")

    combined = combine_scores(
        hidden_state_scores,
        tsd_scores,
        settings,
        spectral_scores=spectral_scores,
    )
    raw_score = combined["score"]
    adjusted_score = _apply_length_shrinkage(
        raw_score, flow.get("event_count"), settings["length_shrinkage_k"]
    )
    combined["score"] = adjusted_score
    combined.update({
        "flow_id": flow["flow_id"],
        "method": "netspectra_sentinel_ensemble",
        "event_count": flow.get("event_count"),
        "reason": combined["skip_reason"],
        "metadata": {
            "state_model": settings["state_model"],
            "features": list(settings["features"]),
            "partial_policy": settings["partial_policy"],
            "use_spectral": spectral_scores is not None,
            "length_shrinkage_k": settings["length_shrinkage_k"],
            "raw_score": raw_score,
        },
    })
    return combined


def score_flows(flows, hidden_state_records, tsd_records, config=None, spectral_records=None):
    if not isinstance(flows, list):
        raise ValueError("flows must be a list.")
    if len(hidden_state_records) != len(flows) or len(tsd_records) != len(flows):
        raise ValueError("State-model, TSD and flow record counts must match.")
    if spectral_records is not None and len(spectral_records) != len(flows):
        raise ValueError("Spectral and flow record counts must match.")
    return [
        score_flow(
            flow,
            hidden_state_records[index],
            tsd_records[index],
            config,
            spectral_scores=spectral_records[index] if spectral_records is not None else None,
        )
        for index, flow in enumerate(flows)
    ]
