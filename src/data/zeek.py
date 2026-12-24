"""Adapters for modern Zeek conn.log (JSONL / TSV) and Windows Sysmon logs.

Aligned with Section 6.1.2 (HTTP Zeek logs) and Section 6.1.3 (Sysmon logs
grouped by ``ProcessGuid``) of Mahboubi et al. (JNCA 2025), producing
schema ``1.1`` flow payloads directly consumable by all baselines and models.
"""

import csv
import ipaddress
import json
import math
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


def _parse_epoch_or_iso(value):
    if value is None:
        raise ValueError("missing_timestamp")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ValueError("nonfinite_timestamp")
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip()
    if not text or text == "-":
        raise ValueError("missing_timestamp")
    try:
        epoch = float(text)
        if not math.isfinite(epoch):
            raise ValueError("nonfinite_timestamp")
        return datetime.fromtimestamp(epoch, tz=timezone.utc)
    except ValueError:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)


def _opt_nonneg_float(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in ("-", "(empty)"):
        return None
    parsed = float(text)
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _opt_nonneg_int(value):
    parsed = _opt_nonneg_float(value)
    if parsed is None:
        return None
    return int(round(parsed))


def _iter_zeek_records(path):
    """Yield dicts from either JSON-lines Zeek conn.log or classic TSV conn.log."""
    fields = None
    separator = "\t"
    with Path(path).open(encoding="utf-8-sig") as handle:
        for line_no, raw in enumerate(handle, start=1):
            line = raw.rstrip("\r\n")
            if not line:
                continue
            if line.startswith("{"):
                record = json.loads(line)
                yield line_no, record
                continue
            if line.startswith("#separator"):
                parts = line.split(" ", 1)
                if len(parts) == 2 and parts[1].startswith("\\x"):
                    separator = bytes.fromhex(parts[1][2:]).decode("ascii")
                continue
            if line.startswith("#fields"):
                fields = line.split(separator)[1:]
                continue
            if line.startswith("#"):
                continue
            if fields is None:
                raise ValueError(f"Zeek TSV log missing #fields header before line {line_no}.")
            values = line.split(separator)
            if len(values) != len(fields):
                continue
            yield line_no, dict(zip(fields, values))


def prepare_zeek_conn(
    input_path,
    dataset_id="zeek-conn",
    protocols=("tcp", "udp"),
    min_events=5,
):
    """Convert a Zeek ``conn.log`` (JSONL or TSV) into schema 1.1 flows."""
    protocols = {p.lower() for p in protocols}
    groups = defaultdict(list)
    total_rows = 0
    accepted_rows = 0
    skipped_rows = 0

    for line_no, row in _iter_zeek_records(input_path):
        total_rows += 1
        proto = str(row.get("proto", "")).strip().lower()
        if proto not in protocols:
            skipped_rows += 1
            continue
        try:
            stamp = _parse_epoch_or_iso(row.get("ts"))
            src = str(ipaddress.ip_address(str(row.get("id.orig_h", "")).strip()))
            dst = str(ipaddress.ip_address(str(row.get("id.resp_h", "")).strip()))
            port = int(str(row.get("id.resp_p", "")).strip())
            if not 0 <= port <= 65535:
                raise ValueError("port_out_of_range")
        except (ValueError, TypeError):
            skipped_rows += 1
            continue

        orig_bytes = _opt_nonneg_int(row.get("orig_bytes"))
        if orig_bytes is None:
            orig_bytes = _opt_nonneg_int(row.get("orig_ip_bytes"))
        if orig_bytes is None:
            orig_bytes = 0
        orig_pkts = _opt_nonneg_int(row.get("orig_pkts"))
        resp_pkts = _opt_nonneg_int(row.get("resp_pkts"))
        tot_pkts = (orig_pkts + resp_pkts) if (orig_pkts is not None and resp_pkts is not None) else orig_pkts
        duration = _opt_nonneg_float(row.get("duration"))

        groups[(src, dst, port, proto)].append(
            (stamp, line_no, orig_bytes, tot_pkts, duration)
        )
        accepted_rows += 1

    flows = []
    short_groups = 0
    for key in sorted(groups):
        events = sorted(groups[key], key=lambda item: (item[0], item[1]))
        if len(events) < min_events:
            short_groups += 1
            continue
        times = [e[0] for e in events]
        deltas = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
        relative = [(t - times[0]).total_seconds() for t in times]
        flow = {
            "flow_id": "|".join((dataset_id, *(str(v) for v in key))),
            "src_ip": key[0],
            "dst_ip": key[1],
            "dst_port": key[2],
            "protocol": key[3],
            "event_count": len(events),
            "timestamps": [t.isoformat().replace("+00:00", "Z") for t in times],
            "timestamp_basis": "zeek_utc",
            "relative_times_seconds": relative,
            "time_deltas": deltas,
            "bytes_sent": [e[2] for e in events],
            "bytes_semantics": "zeek_orig_bytes",
        }
        if all(e[3] is not None for e in events):
            flow["total_packets"] = [e[3] for e in events]
        if all(e[4] is not None for e in events):
            flow["durations"] = [e[4] for e in events]
        flows.append(flow)

    return {
        "schema_version": "1.1",
        "run_id": str(uuid.uuid4()),
        "source": {
            "dataset_id": dataset_id,
            "input_file": Path(input_path).name,
            "format": "zeek_conn_log",
            "grouping_key": ["id.orig_h", "id.resp_h", "id.resp_p", "proto"],
            "min_events": min_events,
        },
        "flows": flows,
        "quality": {
            "total_rows": total_rows,
            "accepted_rows": accepted_rows,
            "skipped_rows": skipped_rows,
            "exported_groups": len(flows),
            "short_groups": short_groups,
        },
    }


def prepare_sysmon_network(input_path, dataset_id="sysmon-net", min_events=5):
    """Convert Sysmon Event ID 3 network logs (JSONL or CSV) grouped by ProcessGuid."""
    path = Path(input_path)
    groups = defaultdict(list)
    total_rows = 0
    accepted_rows = 0

    def _rows():
        if path.suffix.lower() in (".jsonl", ".ndjson", ".json"):
            with path.open(encoding="utf-8-sig") as handle:
                text = handle.read().strip()
                if not text:
                    return
                if text.startswith("["):
                    for idx, item in enumerate(json.loads(text), start=1):
                        yield idx, item
                else:
                    for idx, line in enumerate(text.splitlines(), start=1):
                        if line.strip():
                            yield idx, json.loads(line)
        else:
            with path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                for idx, item in enumerate(reader, start=2):
                    yield idx, item

    for line_no, row in _rows():
        total_rows += 1
        guid = str(row.get("ProcessGuid") or row.get("process_guid") or "").strip()
        ts_raw = row.get("UtcTime") or row.get("timestamp") or row.get("TimeCreated")
        if not guid or ts_raw is None:
            continue
        try:
            stamp = _parse_epoch_or_iso(ts_raw)
        except ValueError:
            continue
        image = str(row.get("Image") or row.get("process_image") or "").strip()
        dst_ip = str(row.get("DestinationIp") or row.get("dst_ip") or "").strip()
        dst_port = _opt_nonneg_int(row.get("DestinationPort") or row.get("dst_port"))
        proto = str(row.get("Protocol") or row.get("protocol") or "tcp").strip().lower()
        nbytes = _opt_nonneg_int(row.get("BytesSent") or row.get("bytes_sent"))
        groups[guid].append((stamp, line_no, image, dst_ip, dst_port, proto, nbytes))
        accepted_rows += 1

    flows = []
    short_groups = 0
    for guid in sorted(groups):
        events = sorted(groups[guid], key=lambda item: (item[0], item[1]))
        if len(events) < min_events:
            short_groups += 1
            continue
        times = [e[0] for e in events]
        deltas = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
        relative = [(t - times[0]).total_seconds() for t in times]
        flow = {
            "flow_id": f"{dataset_id}|{guid}",
            "process_guid": guid,
            "process_image": events[0][2],
            "event_count": len(events),
            "timestamps": [t.isoformat().replace("+00:00", "Z") for t in times],
            "timestamp_basis": "sysmon_utc",
            "relative_times_seconds": relative,
            "time_deltas": deltas,
        }
        if all(e[6] is not None for e in events):
            flow["bytes_sent"] = [e[6] for e in events]
            flow["bytes_semantics"] = "sysmon_bytes_sent"
        flows.append(flow)

    return {
        "schema_version": "1.1",
        "run_id": str(uuid.uuid4()),
        "source": {
            "dataset_id": dataset_id,
            "input_file": path.name,
            "format": "sysmon_network",
            "grouping_key": ["ProcessGuid"],
            "min_events": min_events,
        },
        "flows": flows,
        "quality": {
            "total_rows": total_rows,
            "accepted_rows": accepted_rows,
            "exported_groups": len(flows),
            "short_groups": short_groups,
        },
    }
