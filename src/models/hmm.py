"""Discrete-step Gaussian HMM, feature-wise and separate from CT-HMM.

Supports:
* Multi-state selection up to ``n_states`` (paper Sec. 5.6 evaluates 2..5
  states): ``"bic"`` (default, 1..n_states), ``"likelihood"`` (2..n_states as
  in Mahboubi et al., 2025), or ``"fixed"``.
* Scoring modes: ``"regularized"`` (default, ``(n_b/d) / (1 + CV_b)``) and
  ``"paper"`` (Eq. 1, ``n_b/d``) for reproducible ablation studies.
* Configurable feature list (default ``["time_deltas", "bytes_sent"]``,
  extensible to ``total_packets`` and ``durations``).
"""

import logging
import math
import numbers
import warnings
from collections import Counter

import numpy as np
from hmmlearn.hmm import GaussianHMM

from src.models.state_scoring import (
    DEFAULT_VARIANCE_FLOOR_RATIO,
    bic,
    dominant_state_score,
    is_degenerate,
    single_state_fit,
    variance_floor,
)


DEFAULT_CONFIG = {
    "min_events": 5,
    "n_states": 5,
    "n_iter": 100,
    "random_seed": 42,
    "n_init": 3,
    # "bic": choose 1..n_states by BIC; "likelihood": choose 2..n_states by max LL (paper Sec 5.6); "fixed": n_states.
    "state_selection": "bic",
    "scoring_mode": "regularized",
    "variance_floor_ratio": DEFAULT_VARIANCE_FLOOR_RATIO,
    "max_observations": 512,
    "features": ["time_deltas", "bytes_sent"],
}


def _hmm_config(config=None):
    if isinstance(config, int) and not isinstance(config, bool):
        return dict(DEFAULT_CONFIG, min_events=config)
    if config is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(config, dict):
        raise ValueError("HMM config must be a JSON object.")

    nested = config.get("hmm")
    values = nested if isinstance(nested, dict) else config
    merged = dict(DEFAULT_CONFIG)
    merged.update({key: values[key] for key in DEFAULT_CONFIG if key in values})

    for key in ("min_events", "n_states", "n_iter", "n_init", "random_seed"):
        if isinstance(merged[key], bool) or not isinstance(merged[key], int):
            raise ValueError(f"HMM {key} must be an integer.")
    if merged["min_events"] < 2:
        raise ValueError("HMM min_events must be an integer >= 2.")
    if merged["n_states"] < 1:
        raise ValueError("HMM n_states must be an integer >= 1.")
    if merged["n_iter"] < 1:
        raise ValueError("HMM n_iter must be an integer >= 1.")
    if merged["n_init"] < 1:
        raise ValueError("HMM n_init must be an integer >= 1.")
    if merged["state_selection"] not in ("bic", "fixed", "likelihood"):
        raise ValueError("HMM state_selection must be 'bic', 'fixed', or 'likelihood'.")
    if merged["scoring_mode"] not in ("regularized", "paper"):
        raise ValueError("HMM scoring_mode must be 'regularized' or 'paper'.")
    ratio = merged["variance_floor_ratio"]
    if isinstance(ratio, bool) or not isinstance(ratio, numbers.Real) or ratio <= 0:
        raise ValueError("HMM variance_floor_ratio must be a positive number.")
    if not isinstance(merged["features"], list) or not merged["features"]:
        raise ValueError("HMM features must be a nonempty list.")
    return merged


def score_decoded_sequence(hidden_states, d=None):
    """Return n_b / d for a state-decoded sequence.

    The result is invariant to renaming or permuting integer state labels.
    """
    states = np.asarray(hidden_states)
    if states.ndim != 1 or states.size == 0:
        raise ValueError("hidden_states must be a nonempty 1-D sequence.")
    observation_count = states.size if d is None else d
    if isinstance(observation_count, bool) or not isinstance(observation_count, (int, np.integer)):
        raise ValueError("d must be an integer.")
    if observation_count <= 0 or states.size > observation_count:
        raise ValueError("d must cover at least the decoded observations.")
    dominant_count = max(Counter(states.tolist()).values())
    return round(dominant_count / observation_count, 6)


def _valid_vector(flow, feature_name):
    value = flow.get(feature_name)
    if not isinstance(value, list):
        return None, f"{feature_name}_missing"
    if any(isinstance(x, bool) or not isinstance(x, numbers.Real)
           or not math.isfinite(float(x)) for x in value):
        return None, f"{feature_name}_invalid_values"
    return np.asarray(value, dtype=float), ""


def _fit_k_states(observations, k, config, floor):
    """Best of n_init hmmlearn fits with k states (k >= 2)."""
    best = None
    hmm_logger = logging.getLogger("hmmlearn")
    previous_level = hmm_logger.level
    hmm_logger.setLevel(logging.ERROR)
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"hmmlearn(\.|$)")
            warnings.filterwarnings("ignore", message="Number of distinct clusters")
            for init_index in range(config["n_init"]):
                seed = config["random_seed"] + init_index
                model = GaussianHMM(
                    n_components=k,
                    covariance_type="diag",
                    n_iter=config["n_iter"],
                    random_state=seed,
                    min_covar=floor,
                )
                try:
                    model.fit(observations)
                    likelihood = float(model.score(observations))
                    states = model.predict(observations)
                except (ValueError, np.linalg.LinAlgError):
                    continue
                if not np.isfinite(likelihood):
                    continue
                if best is None or likelihood > best["log_likelihood"]:
                    best = {
                        "states": states,
                        "means": np.asarray(model.means_, dtype=float).reshape(k, -1)[:, 0],
                        "variances": np.maximum(
                            np.asarray(model.covars_, dtype=float).reshape(k, -1)[:, 0],
                            floor,
                        ),
                        "log_likelihood": likelihood,
                        "seed": seed,
                        "converged": bool(getattr(model.monitor_, "converged", False)),
                    }
    finally:
        hmm_logger.setLevel(previous_level)
    return best


def _n_parameters(k):
    # initial probabilities + transition rows + one mean and variance per state
    return (k - 1) + k * (k - 1) + 2 * k


def _fit_feature(values, config, d, feature_name):
    min_observations = config["min_events"] - (
        1 if feature_name == "time_deltas" else 0
    )
    if d < min_observations:
        return None, f"fewer_than_{min_observations}_observations", None
    if not np.isfinite(values).all():
        return None, "nonfinite_feature_values", None

    floor = variance_floor(values, config["variance_floor_ratio"])
    # Cap candidate k so every state has enough degrees of freedom.
    max_feasible_k = max(1, min(config["n_states"], d // 2 if d >= 4 else d))
    if is_degenerate(values, floor):
        candidate_states = (1,)
    elif config["state_selection"] == "bic":
        candidate_states = range(1, max_feasible_k + 1)
    elif config["state_selection"] == "likelihood":
        low = 2 if max_feasible_k >= 2 else 1
        candidate_states = range(low, max_feasible_k + 1)
    else:
        if d < config["n_states"]:
            return None, f"not_enough_observations_for_{config['n_states']}_states", None
        candidate_states = (config["n_states"],)

    observations = values.reshape(-1, 1)
    best = None
    for k in candidate_states:
        if k == 1:
            fit = single_state_fit(values, floor)
            fit.update(seed=config["random_seed"], converged=True)
        else:
            fit = _fit_k_states(observations, k, config, floor)
            if fit is None:
                continue
        fit["n_states"] = k
        fit["bic"] = bic(fit["log_likelihood"], _n_parameters(k), d)
        if best is None:
            best = fit
        elif config["state_selection"] == "likelihood":
            if fit["log_likelihood"] > best["log_likelihood"]:
                best = fit
        elif fit["bic"] < best["bic"]:
            best = fit

    if best is None:
        return None, "hmm_fit_failed", None
    score, details = dominant_state_score(
        best["states"],
        best["means"],
        best["variances"],
        d=d,
        floor=floor,
        scoring_mode=config["scoring_mode"],
    )
    best["details"] = details
    return score, "", best


def score_flow(flow, config=None):
    """Score one flow using configured features independently."""
    if not isinstance(flow, dict):
        raise ValueError("Each flow must be a JSON object.")
    if "flow_id" not in flow:
        raise ValueError("Flow is missing flow_id.")
    settings = _hmm_config(config)

    feature_scores = {}
    feature_details = {}
    skipped_reasons = []
    fitted = []

    for feature_name in settings["features"]:
        values, missing_reason = _valid_vector(flow, feature_name)
        if values is None:
            feature_scores[feature_name] = None
            feature_details[feature_name] = {
                "d": 0,
                "status": "skipped",
                "skip_reason": missing_reason,
            }
            skipped_reasons.append(f"{feature_name}: {missing_reason}")
            continue

        d = len(values)
        max_obs = settings["max_observations"]
        if max_obs is not None and d > max_obs:
            values = values[:max_obs]
            d = max_obs
        score, skip_reason, fit = _fit_feature(
            values,
            settings,
            d,
            feature_name,
        )
        feature_scores[feature_name] = score
        feature_details[feature_name] = {
            "d": d,
            "status": "ok" if score is not None else "skipped",
            "skip_reason": skip_reason,
        }
        if fit is not None:
            feature_details[feature_name].update(
                fit["details"], selected_states=fit["n_states"],
            )
        if skip_reason:
            skipped_reasons.append(f"{feature_name}: {skip_reason}")
        if fit is not None:
            fitted.append(fit)

    valid_scores = [score for score in feature_scores.values() if score is not None]
    if valid_scores:
        status = "ok"
        top_score = round(float(sum(valid_scores) / len(valid_scores)), 6)
    else:
        status = "skipped"
        top_score = None

    skip_reason = "; ".join(skipped_reasons)
    converged = bool(fitted) and all(item["converged"] for item in fitted)
    seed = fitted[0]["seed"] if fitted else settings["random_seed"]

    return {
        "flow_id": flow["flow_id"],
        "method": "discrete_step_gaussian_hmm",
        "event_count": flow.get("event_count"),
        "score": top_score,
        "status": status,
        "skip_reason": skip_reason,
        "reason": skip_reason,
        "feature_scores": feature_scores,
        "feature_details": feature_details,
        "metadata": {
            "n_states": settings["n_states"],
            "n_iter": settings["n_iter"],
            "n_init": settings["n_init"],
            "state_selection": settings["state_selection"],
            "scoring_mode": settings["scoring_mode"],
            "variance_floor_ratio": settings["variance_floor_ratio"],
            "features": list(settings["features"]),
            "configured_seed": settings["random_seed"],
            "seed": seed,
            "converged": converged,
        },
    }


def score_flows(flows, config=None):
    """Score a processed flows list or a processed JSON payload."""
    if isinstance(flows, dict):
        if "flows" not in flows:
            raise ValueError("Processed JSON payload is missing flows.")
        flows = flows["flows"]
    if not isinstance(flows, list):
        raise ValueError("flows must be a list.")
    return [score_flow(flow, config=config) for flow in flows]
