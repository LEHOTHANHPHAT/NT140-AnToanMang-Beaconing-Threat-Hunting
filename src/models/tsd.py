"""Time-series decomposition detector supporting modern robust STL and classical TSD.

Upgrades over Mahboubi et al. (2025, Sec. 5.5):
* ``decomposition="stl"`` (default): Seasonal-Trend decomposition using Loess
  (``STL(..., robust=True)``) resists adversarial noise/outlier injection and
  preserves boundary points without NaN truncation. ``"classical"`` retains
  ``seasonal_decompose`` for direct comparison with the paper.
* ``period="auto"``: estimates the dominant cycle automatically via
  autocorrelation (ACF) peak search instead of requiring a hard-coded period.
* ``scoring_mode="regularized"`` (default): robust MAD z-score combined with
  residual scale regularity ``1 / (1 + std(R) / |level|)``. ``"paper"``
  reproduces Eq. 2 (``(d - n_a) / d`` with mean/std z-score).
"""

import math
import numbers
from datetime import datetime, timezone

import numpy as np
from statsmodels.tsa.seasonal import STL, seasonal_decompose


DEFAULT_CONFIG = {
    "min_events": 5,
    "mode": "event",
    "decomposition": "stl",
    "period": 6,
    "max_auto_period": 12,
    "bin_size_seconds": 10,
    "clock_period_seconds": 60,
    "clock_aggregation": "sum",
    "z_threshold": 3.0,
    "scoring_mode": "regularized",
    "max_observations": 1024,
    "features": ["time_deltas", "bytes_sent"],
}


def _tsd_config(config=None):
    if isinstance(config, int) and not isinstance(config, bool):
        return dict(DEFAULT_CONFIG, min_events=config)
    if config is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(config, dict):
        raise ValueError("TSD config must be a JSON object.")

    values = config.get("tsd", config)
    if not isinstance(values, dict):
        raise ValueError("TSD config must be a JSON object.")
    merged = dict(DEFAULT_CONFIG)
    merged.update({key: values[key] for key in DEFAULT_CONFIG if key in values})

    mode = values.get("axis_mode", values.get("mode", merged["mode"]))
    if mode not in ("event", "clock"):
        raise ValueError("TSD mode must be 'event' or 'clock'.")
    merged["mode"] = mode

    if merged["decomposition"] not in ("stl", "classical"):
        raise ValueError("TSD decomposition must be 'stl' or 'classical'.")
    if merged["scoring_mode"] not in ("regularized", "paper"):
        raise ValueError("TSD scoring_mode must be 'regularized' or 'paper'.")

    period_val = merged["period"]
    if period_val != "auto":
        if isinstance(period_val, bool) or not isinstance(period_val, int) or period_val < 2:
            raise ValueError("TSD period must be 'auto' or an integer >= 2.")

    for key in ("min_events", "max_auto_period", "bin_size_seconds", "clock_period_seconds"):
        if key in values and (isinstance(values[key], bool) or not isinstance(values[key], int)):
            raise ValueError(f"TSD {key} must be an integer.")
    if isinstance(merged["z_threshold"], bool) or not isinstance(merged["z_threshold"], numbers.Real):
        raise ValueError("TSD z_threshold must be numeric.")
    if merged["z_threshold"] <= 0:
        raise ValueError("TSD z_threshold must be positive.")
    if merged["min_events"] < 2:
        raise ValueError("TSD min_events must be an integer >= 2.")
    if merged["max_auto_period"] < 2:
        raise ValueError("TSD max_auto_period must be an integer >= 2.")
    if merged["bin_size_seconds"] <= 0:
        raise ValueError("TSD bin_size_seconds must be positive.")
    if merged["clock_period_seconds"] <= 0:
        raise ValueError("TSD clock_period_seconds must be positive.")
    if merged["clock_aggregation"] not in ("count", "sum"):
        raise ValueError("TSD clock_aggregation must be 'count' or 'sum'.")
    if not isinstance(merged["features"], list) or not merged["features"]:
        raise ValueError("TSD features must be a nonempty list.")
    return merged


def _parse_timestamp(value):
    if not isinstance(value, str):
        return None
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _clock_series(flow, feature_name, settings):
    timestamps = flow.get("timestamps")
    if not isinstance(timestamps, list) or not timestamps:
        return None, "timestamps_missing"
    try:
        stamps = [_parse_timestamp(value) for value in timestamps]
    except (TypeError, ValueError):
        return None, "timestamps_invalid"
    if any(stamp is None for stamp in stamps):
        return None, "timestamps_invalid"

    start = min(stamps)
    bin_seconds = settings["bin_size_seconds"]
    duration = max((stamp - start).total_seconds() for stamp in stamps)
    bin_count = int(math.floor(duration / bin_seconds)) + 1
    series = np.zeros(bin_count, dtype=float)

    if feature_name == "time_deltas":
        deltas = flow.get("time_deltas")
        if not isinstance(deltas, list):
            return None, "time_deltas_missing"
        if len(deltas) != len(stamps) - 1:
            return None, "time_deltas_clock_length_mismatch"
        if any(isinstance(x, bool) or not isinstance(x, numbers.Real)
               or not math.isfinite(float(x)) or float(x) < 0 for x in deltas):
            return None, "time_deltas_invalid_values"
        for stamp, value in zip(stamps[1:], deltas):
            index = int(math.floor((stamp - start).total_seconds() / bin_seconds))
            series[index] += float(value)
    else:
        values = flow.get(feature_name)
        if not isinstance(values, list) or len(values) != len(stamps):
            return None, f"{feature_name}_clock_length_mismatch"
        if any(isinstance(x, bool) or not isinstance(x, numbers.Real)
               or not math.isfinite(float(x)) or float(x) < 0 for x in values):
            return None, f"{feature_name}_invalid_values"
        for stamp, value in zip(stamps, values):
            index = int(math.floor((stamp - start).total_seconds() / bin_seconds))
            if settings["clock_aggregation"] == "sum":
                series[index] += float(value)
            else:
                series[index] += 1.0

    return series, ""


def estimate_period(values, max_period=12, default_period=6):
    """Estimate fundamental cycle lag via outlier-robust autocorrelation (ACF)."""
    arr = np.asarray(values, dtype=float)
    n = arr.size
    upper = min(max_period, n // 2)
    if upper < 2:
        return None
    # Winsorise extreme spikes so sporadic outliers do not swamp ACF peaks.
    low, high = np.percentile(arr, [5.0, 95.0])
    if high - low <= 1e-12:
        return min(default_period, upper)
    clipped = np.clip(arr, low, high)
    centered = clipped - np.mean(clipped)
    var = float(np.dot(centered, centered))
    if var <= 1e-18:
        return min(default_period, upper)

    acfs = []
    for lag in range(2, upper + 1):
        # Normalise by overlapping sample count so shorter lags are not biased
        acf = float(np.dot(centered[:-lag], centered[lag:]) / (var * (n - lag) / n))
        acfs.append((lag, acf))

    max_acf = max(val for _, val in acfs)
    if max_acf <= 0.15:
        return min(default_period, upper)
    # Pick the smallest fundamental lag reaching >= 92% of the peak ACF.
    for lag, val in acfs:
        if val >= 0.92 * max_acf:
            return lag
    return min(default_period, upper)


def _decompose(values, period, method="stl"):
    arr = np.asarray(values, dtype=float)
    if method == "stl" and period >= 2 and arr.size >= 2 * period:
        # Robust Loess decomposition resists outlier distortion and avoids edge NaNs.
        stl = STL(arr, period=period, robust=True).fit()
        residual = np.asarray(stl.resid, dtype=float)
    else:
        result = seasonal_decompose(
            arr,
            model="additive",
            period=period,
            extrapolate_trend=0,
        )
        residual = np.asarray(result.resid, dtype=float)
    return residual[np.isfinite(residual)]


def score_residual(residual, z_threshold=3.0, level=None, scoring_mode="regularized"):
    """Score a decomposition residual; higher = more beaconing-like.

    * ``scoring_mode="regularized"`` (default):
      ``score = (1 - n_a / d) * 1 / (1 + std(R) / |level|)`` using robust MAD
      z-scores for ``n_a``.
    * ``scoring_mode="paper"`` (Mahboubi et al., 2025, Eq. 2):
      ``score = (d - n_a) / d`` using standard mean/std z-scores.
    """
    if scoring_mode not in ("regularized", "paper"):
        raise ValueError("scoring_mode must be 'regularized' or 'paper'.")
    residual = np.asarray(residual, dtype=float)
    residual = residual[np.isfinite(residual)]
    d = residual.size
    if d == 0:
        return None, 0, "insufficient_valid_residual"

    std_r = float(np.std(residual))
    reference = abs(float(level)) if level is not None else 0.0
    if std_r <= 1e-9 * max(reference, 1.0):
        return 1.0, d, ""

    if scoring_mode == "paper":
        center = float(np.mean(residual))
        sigma = std_r
        z_scores = (residual - center) / sigma
        n_a = int(np.count_nonzero(np.abs(z_scores) > z_threshold))
        return round((d - n_a) / d, 6), d, ""

    center = float(np.median(residual))
    sigma = 1.4826 * float(np.median(np.abs(residual - center)))
    if sigma <= 1e-12 * max(reference, 1.0):
        center = float(np.mean(residual))
        sigma = std_r
    z_scores = (residual - center) / sigma
    n_a = int(np.count_nonzero(np.abs(z_scores) > z_threshold))
    anomaly_term = (d - n_a) / d

    if level is None:
        regularity = 1.0
    elif reference > 0:
        regularity = 1.0 / (1.0 + std_r / reference)
    else:
        regularity = 0.0
    score = round(anomaly_term * regularity, 6)
    return score, d, ""


def score_flow(flow, config=None):
    if not isinstance(flow, dict):
        raise ValueError("Each flow must be a JSON object.")
    if "flow_id" not in flow:
        raise ValueError("Flow is missing flow_id.")

    settings = _tsd_config(config)
    configured_period = settings["period"]
    if settings["mode"] == "clock":
        configured_period = max(
            2,
            int(round(settings["clock_period_seconds"] / settings["bin_size_seconds"])),
        )

    feature_scores = {}
    feature_details = {}
    skip_reasons = []
    resolved_periods = {}

    for feature_name in settings["features"]:
        if settings["mode"] == "clock":
            values, reason = _clock_series(flow, feature_name, settings)
        else:
            values = flow.get(feature_name)
            reason = ""
            if not isinstance(values, list):
                reason = f"{feature_name}_missing"
            elif any(isinstance(x, bool) or not isinstance(x, numbers.Real)
                     or not math.isfinite(float(x)) or float(x) < 0 for x in values):
                reason = f"{feature_name}_invalid_values"
            else:
                values = np.asarray(values, dtype=float)

        d = 0
        used_period = configured_period
        if reason:
            score = None
            skip_reason = reason
        elif values is None:
            score = None
            skip_reason = f"{feature_name}_missing"
        else:
            values = np.asarray(values, dtype=float)
            max_obs = settings["max_observations"]
            if max_obs is not None and len(values) > max_obs:
                values = values[:max_obs]
            d = len(values)
            if configured_period == "auto":
                used_period = estimate_period(values, max_period=settings["max_auto_period"])
                if used_period is None:
                    score = None
                    skip_reason = "insufficient_cycles"
                else:
                    resolved_periods[feature_name] = used_period
            if used_period is not None:
                if d < 2 * used_period:
                    score = None
                    skip_reason = "insufficient_cycles"
                else:
                    try:
                        residual = _decompose(
                            values, used_period, method=settings["decomposition"]
                        )
                        decompose_reason = ""
                    except (ValueError, FloatingPointError, np.linalg.LinAlgError):
                        residual = np.asarray([], dtype=float)
                        decompose_reason = "seasonal_decompose_failed"
                    if residual.size == 0:
                        score = None
                        skip_reason = decompose_reason or "insufficient_valid_residual"
                    else:
                        score, d, skip_reason = score_residual(
                            residual,
                            settings["z_threshold"],
                            level=float(np.mean(np.abs(values))),
                            scoring_mode=settings["scoring_mode"],
                        )

        feature_scores[feature_name] = score
        feature_details[feature_name] = {
            "d": d,
            "period": used_period,
            "status": "ok" if score is not None else "skipped",
            "skip_reason": skip_reason,
        }
        if skip_reason:
            skip_reasons.append(f"{feature_name}: {skip_reason}")

    valid_scores = [score for score in feature_scores.values() if score is not None]
    if valid_scores:
        overall_score = round(float(sum(valid_scores) / len(valid_scores)), 6)
        status = "ok"
    else:
        overall_score = None
        status = "skipped"

    skip_reason = "; ".join(skip_reasons)
    return {
        "flow_id": flow["flow_id"],
        "method": "time_series_decomposition",
        "event_count": flow.get("event_count"),
        "score": overall_score,
        "status": status,
        "skip_reason": skip_reason,
        "reason": skip_reason,
        "feature_scores": feature_scores,
        "feature_details": feature_details,
        "metadata": {
            "mode": settings["mode"],
            "decomposition": settings["decomposition"],
            "scoring_mode": settings["scoring_mode"],
            "period": configured_period,
            "resolved_periods": resolved_periods,
            "bin_size_seconds": settings["bin_size_seconds"],
            "clock_aggregation": settings["clock_aggregation"],
            "z_threshold": settings["z_threshold"],
            "features": list(settings["features"]),
        },
    }


def score_flows(flows, config=None):
    if isinstance(flows, dict):
        if "flows" not in flows:
            raise ValueError("Processed JSON payload is missing flows.")
        flows = flows["flows"]
    if not isinstance(flows, list):
        raise ValueError("flows must be a list.")
    return [score_flow(flow, config=config) for flow in flows]
