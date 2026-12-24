"""Modern Spectral & Entropy beaconing detector (2025-2026 enhancement).

Complements CT-HMM and TSD by capturing frequency-domain periodicity and
distribution concentration across:
* Deterministic and high-jitter beacons (via robust MAD regularity),
* Noisy periodic beacons with sporadic outlier jumps (MAD resists outliers),
* Multi-periodic C2 beacons such as Cobalt Strike / Sliver malleable profiles
  (via FFT / Lomb-Scargle spectral concentration and low binned entropy),
while penalising bursty / heavy-tail non-beaconing traffic via a robust
burstiness check.
"""

import math
import numbers

import numpy as np
from scipy.signal import lombscargle


DEFAULT_CONFIG = {
    "min_events": 5,
    "features": ["time_deltas", "bytes_sent"],
    "top_k_harmonics": 2,
    "use_lombscargle": True,
    "max_observations": 1024,
}


def _spectral_config(config=None):
    if isinstance(config, int) and not isinstance(config, bool):
        return dict(DEFAULT_CONFIG, min_events=config)
    if config is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(config, dict):
        raise ValueError("Spectral config must be a JSON object.")
    nested = config.get("spectral")
    values = nested if isinstance(nested, dict) else config
    merged = dict(DEFAULT_CONFIG)
    merged.update({key: values[key] for key in DEFAULT_CONFIG if key in values})
    if isinstance(merged["min_events"], bool) or not isinstance(merged["min_events"], int) or merged["min_events"] < 2:
        raise ValueError("Spectral min_events must be an integer >= 2.")
    if isinstance(merged["top_k_harmonics"], bool) or not isinstance(merged["top_k_harmonics"], int) or merged["top_k_harmonics"] < 1:
        raise ValueError("Spectral top_k_harmonics must be an integer >= 1.")
    if not isinstance(merged["features"], list) or not merged["features"]:
        raise ValueError("Spectral features must be a nonempty list.")
    return merged


def _spectral_peak_ratio(values, top_k=2):
    """Fraction of AC spectral energy concentrated in the top-k frequency bins."""
    n = values.size
    if n < 4:
        return 0.0
    centered = values - np.mean(values)
    if float(np.dot(centered, centered)) <= 1e-18:
        return 1.0
    window = np.hanning(n)
    spectrum = np.abs(np.fft.rfft(centered * window)) ** 2
    # Exclude DC component (index 0)
    ac_power = spectrum[1:]
    total = float(np.sum(ac_power))
    if total <= 1e-18 or ac_power.size == 0:
        return 0.0
    k = min(top_k, ac_power.size)
    top_energy = float(np.sum(np.partition(ac_power, -k)[-k:]))
    # Correct baseline expectation of k / len(ac_power) for white noise
    noise_floor = k / ac_power.size
    raw_ratio = top_energy / total
    if noise_floor >= 1.0:
        return 0.0
    return max(0.0, min(1.0, (raw_ratio - noise_floor) / (1.0 - noise_floor)))


def _lombscargle_concentration(times, values):
    """Normalised Lomb-Scargle peak concentration for irregularly spaced times."""
    if times is None or len(times) != len(values) or len(values) < 6:
        return None
    t = np.asarray(times, dtype=float)
    y = np.asarray(values, dtype=float)
    span = float(t[-1] - t[0])
    if span <= 0.0 or not np.isfinite(span):
        return None
    centered = y - np.mean(y)
    if float(np.var(centered)) <= 1e-18:
        return 1.0
    min_freq = 2.0 * math.pi / span
    max_freq = min(math.pi * len(t) / span, min_freq * 64.0)
    if max_freq <= min_freq:
        return None
    freqs = np.linspace(min_freq, max_freq, 64)
    try:
        pgram = lombscargle(t, centered, freqs, normalize=True)
    except (ValueError, FloatingPointError):
        return None
    if pgram.size == 0 or not np.isfinite(pgram).all():
        return None
    return max(0.0, min(1.0, float(np.max(pgram))))


def _normalised_entropy_regularity(values):
    """1 - H_norm over outlier-clipped histogram bins; high when modes are sharp."""
    n = values.size
    if n < 4:
        return 0.0
    low, high = np.percentile(values, [5.0, 95.0])
    if high - low <= 1e-12:
        return 1.0
    clipped = np.clip(values, low, high)
    bins = min(12, max(4, int(math.ceil(math.sqrt(n)))))
    counts, _ = np.histogram(clipped, bins=bins)
    probs = counts[counts > 0] / float(n)
    entropy = -float(np.sum(probs * np.log(probs)))
    max_entropy = math.log(bins)
    if max_entropy <= 0.0:
        return 0.0
    return max(0.0, min(1.0, 1.0 - entropy / max_entropy))


def _score_feature(values, feature_name, settings, relative_times=None):
    arr = np.asarray(values, dtype=float)
    d = arr.size
    mean_val = float(np.mean(arr))
    std_val = float(np.std(arr))
    scale = max(abs(mean_val), 1.0)

    if std_val <= 1e-9 * scale:
        return 1.0, {
            "d": d,
            "status": "ok",
            "skip_reason": "",
            "robust_regularity": 1.0,
            "spectral_concentration": 1.0,
            "entropy_regularity": 1.0,
            "lombscargle_peak": 1.0,
            "burstiness_factor": 1.0,
        }

    median = float(np.median(arr))
    mad = float(np.median(np.abs(arr - median)))
    if abs(median) > 1e-12:
        robust_cv = 1.4826 * mad / abs(median)
        robust_regularity = 1.0 / (1.0 + robust_cv)
    else:
        robust_regularity = 0.0

    spec_conc = _spectral_peak_ratio(arr, top_k=settings["top_k_harmonics"])
    entropy_reg = _normalised_entropy_regularity(arr)

    ls_peak = None
    if settings["use_lombscargle"] and relative_times is not None:
        ls_peak = _lombscargle_concentration(relative_times, arr)

    # Periodic / multi-periodic branch combines spectral peak + modal concentration.
    spectral_signal = max(spec_conc, ls_peak if ls_peak is not None else 0.0)
    periodic_score = math.sqrt(max(0.0, spectral_signal * entropy_reg))

    # Goh-Barabasi burstiness index B = (std - mean) / (std + mean) penalises
    # burst-then-idle / heavy-tail non-beaconing flows on time_deltas.
    if feature_name == "time_deltas" and (std_val + abs(mean_val)) > 1e-12:
        # Compare tail ratio to distinguish sporadic single outliers from true burstiness
        q90 = float(np.percentile(arr, 90.0))
        q50 = max(abs(median), 1e-12)
        trimmed = arr[arr <= max(q90, q50 * 2.0)]
        t_mean = float(np.mean(trimmed)) if trimmed.size >= 4 else mean_val
        t_std = float(np.std(trimmed)) if trimmed.size >= 4 else std_val
        raw_b = (std_val - abs(mean_val)) / (std_val + abs(mean_val))
        trim_b = (t_std - abs(t_mean)) / (t_std + abs(t_mean)) if (t_std + abs(t_mean)) > 1e-12 else 0.0
        # Penalise strongly when both overall traffic is bursty and core is irregular
        burst_penalty = max(0.0, raw_b) * (0.5 + 0.5 * max(0.0, trim_b + 0.5))
        burstiness_factor = max(0.25, min(1.0, 1.0 - burst_penalty))
    else:
        burstiness_factor = 1.0

    combined = max(robust_regularity, periodic_score) * burstiness_factor
    score = round(max(0.0, min(1.0, float(combined))), 6)
    return score, {
        "d": d,
        "status": "ok",
        "skip_reason": "",
        "robust_regularity": round(robust_regularity, 6),
        "spectral_concentration": round(spec_conc, 6),
        "entropy_regularity": round(entropy_reg, 6),
        "lombscargle_peak": round(ls_peak, 6) if ls_peak is not None else None,
        "burstiness_factor": round(burstiness_factor, 6),
    }


def score_flow(flow, config=None):
    """Score one flow using Spectral & Entropy beaconing features."""
    if not isinstance(flow, dict) or "flow_id" not in flow:
        raise ValueError("Each flow must be a JSON object with flow_id.")
    settings = _spectral_config(config)

    rel_times = flow.get("relative_times_seconds")
    feature_scores = {}
    feature_details = {}
    skip_reasons = []

    for feature_name in settings["features"]:
        raw = flow.get(feature_name)
        min_obs = settings["min_events"] - (1 if feature_name == "time_deltas" else 0)
        if not isinstance(raw, list):
            reason = f"{feature_name}_missing"
            feature_scores[feature_name] = None
            feature_details[feature_name] = {"d": 0, "status": "skipped", "skip_reason": reason}
            skip_reasons.append(f"{feature_name}: {reason}")
            continue
        if len(raw) < min_obs:
            reason = f"fewer_than_{min_obs}_observations"
            feature_scores[feature_name] = None
            feature_details[feature_name] = {"d": len(raw), "status": "skipped", "skip_reason": reason}
            skip_reasons.append(f"{feature_name}: {reason}")
            continue
        if any(isinstance(x, bool) or not isinstance(x, numbers.Real) or not math.isfinite(float(x)) or float(x) < 0 for x in raw):
            reason = f"{feature_name}_invalid_values"
            feature_scores[feature_name] = None
            feature_details[feature_name] = {"d": len(raw), "status": "skipped", "skip_reason": reason}
            skip_reasons.append(f"{feature_name}: {reason}")
            continue

        times_for_feature = None
        if isinstance(rel_times, list):
            if feature_name == "time_deltas" and len(rel_times) == len(raw) + 1:
                times_for_feature = rel_times[1:]
            elif len(rel_times) == len(raw):
                times_for_feature = rel_times

        max_obs = settings["max_observations"]
        if max_obs is not None and len(raw) > max_obs:
            raw = raw[:max_obs]
            if times_for_feature is not None:
                times_for_feature = times_for_feature[:max_obs]

        score, details = _score_feature(raw, feature_name, settings, times_for_feature)
        feature_scores[feature_name] = score
        feature_details[feature_name] = details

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
        "method": "spectral_entropy_detector",
        "event_count": flow.get("event_count"),
        "score": overall,
        "status": status,
        "skip_reason": reason_text,
        "reason": reason_text,
        "feature_scores": feature_scores,
        "feature_details": feature_details,
        "metadata": {
            "top_k_harmonics": settings["top_k_harmonics"],
            "use_lombscargle": settings["use_lombscargle"],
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
