"""Generate adversarial & multi-case synthetic benchmark ``evaluation-v2``.

Addresses the limitations of ``evaluation-v1`` (where ``bytes_sent`` was a
constant 500 and only 4 basic patterns existed) by modelling all four cases
from Mahboubi et al. (JNCA 2025, Table 1 & Section 4):

Positive (beaconing, periodic_label = 1):
* ``regular``        — Case 1: deterministic 60 s beacon with tight payload.
* ``jitter_30``      — High stochastic jitter (+/-30% around 60 s) with tight payload.
* ``noisy_periodic`` — Case 2: periodic 60 s (+/-10%) with sporadic outlier spikes
                       (simulating adversarial noise injection / sleep overrides).
* ``multi_periodic`` — Case 3: dual-periodicity alternating ~12 s and ~55 s
                       (simulating Cobalt Strike / Sliver malleable profiles).

Negative (non-beaconing, periodic_label = 0):
* ``random_arrivals``  — Exponential inter-arrival times (mean 60 s) & wide bytes.
* ``bursty``           — 8 rapid clicks (1-5 s) then idle gap (300-600 s).
* ``heavy_tail_pareto``— Heavy-tailed Pareto intervals & transfer sizes.

Usage:
    python -m src.generate_synthetic_v2
"""

import argparse
import csv
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _build_flow(flow_id, deltas, bytes_sent, total_packets, src_ip, dst_ip, dst_port, protocol):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    relative = [0.0]
    for dt in deltas:
        relative.append(round(relative[-1] + dt, 6))
    timestamps = [
        (start + timedelta(seconds=offset)).isoformat().replace("+00:00", "Z")
        for offset in relative
    ]
    return {
        "flow_id": flow_id,
        "src_ip": src_ip,
        "dst_ip": dst_ip,
        "dst_port": dst_port,
        "protocol": protocol,
        "event_count": len(deltas) + 1,
        "timestamps": timestamps,
        "relative_times_seconds": relative,
        "time_deltas": [round(float(x), 6) for x in deltas],
        "bytes_sent": [int(b) for b in bytes_sent],
        "total_packets": [int(p) for p in total_packets],
    }


def _generate_pattern(pattern, n_events, rng):
    n_deltas = n_events - 1
    if pattern == "regular":
        deltas = [60.0] * n_deltas
        bytes_sent = [256 + rng.randint(-2, 2) for _ in range(n_events)]
        packets = [3] * n_events
    elif pattern == "jitter_30":
        deltas = [rng.uniform(42.0, 78.0) for _ in range(n_deltas)]
        bytes_sent = [256 + rng.randint(-16, 16) for _ in range(n_events)]
        packets = [rng.choice([3, 4]) for _ in range(n_events)]
    elif pattern == "noisy_periodic":
        deltas = [rng.uniform(54.0, 66.0) for _ in range(n_deltas)]
        spike_indices = rng.sample(range(n_deltas), k=min(4, max(2, n_deltas // 14)))
        for idx in spike_indices:
            deltas[idx] = rng.uniform(300.0, 900.0)
        bytes_sent = [240 + rng.randint(-10, 10) for _ in range(n_events)]
        for idx in spike_indices:
            bytes_sent[idx] = rng.randint(1200, 3200)
        packets = [3 for _ in range(n_events)]
        for idx in spike_indices:
            packets[idx] = rng.randint(8, 16)
    elif pattern == "multi_periodic":
        deltas = [
            rng.uniform(11.4, 12.6) if idx % 2 == 0 else rng.uniform(52.2, 57.8)
            for idx in range(n_deltas)
        ]
        bytes_sent = [
            180 + rng.randint(-6, 6) if idx % 2 == 0 else 420 + rng.randint(-10, 10)
            for idx in range(n_events)
        ]
        packets = [2 if idx % 2 == 0 else 5 for idx in range(n_events)]
    elif pattern == "random_arrivals":
        deltas = [max(0.1, rng.expovariate(1.0 / 60.0)) for _ in range(n_deltas)]
        bytes_sent = [rng.randint(100, 4000) for _ in range(n_events)]
        packets = [rng.randint(1, 40) for _ in range(n_events)]
    elif pattern == "bursty":
        deltas = []
        while len(deltas) < n_deltas:
            for _ in range(8):
                if len(deltas) >= n_deltas:
                    break
                deltas.append(rng.uniform(1.0, 5.0))
            if len(deltas) < n_deltas:
                deltas.append(rng.uniform(300.0, 600.0))
        bytes_sent = [rng.randint(200, 6000) for _ in range(n_events)]
        packets = [rng.randint(2, 60) for _ in range(n_events)]
    elif pattern == "heavy_tail_pareto":
        deltas = [min(3600.0, max(0.2, (rng.paretovariate(1.6) - 1.0) * 35.0 + 0.5)) for _ in range(n_deltas)]
        bytes_sent = [min(65000, int(rng.paretovariate(1.5) * 350.0)) for _ in range(n_events)]
        packets = [min(500, max(1, int(rng.paretovariate(1.7) * 3.0))) for _ in range(n_events)]
    else:
        raise ValueError(f"Unknown pattern: {pattern}")
    return deltas, bytes_sent, packets


def generate_split(split_name, base_seed, n_events=60):
    specs = [
        ("regular", 1, 15, 443, "tcp"),
        ("jitter_30", 1, 15, 443, "tcp"),
        ("noisy_periodic", 1, 15, 80, "tcp"),
        ("multi_periodic", 1, 15, 443, "tcp"),
        ("random_arrivals", 0, 20, 443, "tcp"),
        ("bursty", 0, 20, 80, "tcp"),
        ("heavy_tail_pareto", 0, 20, 443, "udp"),
    ]
    flows = []
    labels = []
    counter = 0
    for pattern, periodic_label, count, port, proto in specs:
        for i in range(count):
            seed = base_seed + counter
            rng = random.Random(seed)
            deltas, bytes_sent, packets = _generate_pattern(pattern, n_events, rng)
            flow_id = f"synthetic-eval-v2|{split_name}|sample-{seed:04d}-{periodic_label}"
            src_ip = f"10.0.{(counter // 200) + 1}.{(counter % 200) + 10}"
            dst_ip = f"198.51.100.{(counter % 200) + 10}"
            flows.append(_build_flow(
                flow_id, deltas, bytes_sent, packets, src_ip, dst_ip, port, proto,
            ))
            labels.append({
                "flow_id": flow_id,
                "split": split_name,
                "pattern": pattern,
                "periodic_label": periodic_label,
                "seed": seed,
            })
            counter += 1
    return flows, labels


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("data/synthetic/evaluation-v2"))
    parser.add_argument("--events", type=int, default=60)
    args = parser.parse_args(argv)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    config = {
        "dataset_id": "synthetic-eval-v2",
        "events_per_group": args.events,
        "splits": {
            "dev": {"base_seed": 1000, "groups": 120},
            "test": {"base_seed": 2000, "groups": 120},
        },
        "patterns": {
            "positive": ["regular", "jitter_30", "noisy_periodic", "multi_periodic"],
            "negative": ["random_arrivals", "bursty", "heavy_tail_pareto"],
        },
    }
    (args.out_dir / "generation_config.json").write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8"
    )

    for split_name, base_seed in (("dev", 1000), ("test", 2000)):
        split_dir = args.out_dir / split_name
        split_dir.mkdir(parents=True, exist_ok=True)
        flows, labels = generate_split(split_name, base_seed, n_events=args.events)
        (split_dir / "groups.json").write_text(
            json.dumps(flows, indent=2) + "\n", encoding="utf-8"
        )
        with (split_dir / "labels.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(
                handle, fieldnames=["flow_id", "split", "pattern", "periodic_label", "seed"]
            )
            writer.writeheader()
            writer.writerows(labels)
        print(f"Generated {split_name}: {len(flows)} flows -> {split_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
