"""Tests for Zeek conn.log, Sysmon network logs, CTU-13 wrapper, and schema 1.1 runner."""

import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from src.data.ctu13 import prepare_ctu13
from src.data.zeek import prepare_sysmon_network, prepare_zeek_conn
from src.runner import main


class ModernDataAdapterTests(unittest.TestCase):
    def test_zeek_jsonl_conn_log_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conn.log"
            lines = [
                json.dumps({
                    "ts": 1700000000.0 + i * 60.0,
                    "id.orig_h": "10.0.0.5",
                    "id.resp_h": "198.51.100.20",
                    "id.resp_p": 443,
                    "proto": "tcp",
                    "duration": 0.25,
                    "orig_bytes": 240,
                    "orig_pkts": 3,
                    "resp_pkts": 2,
                })
                for i in range(6)
            ]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            payload = prepare_zeek_conn(path, dataset_id="zeek-test", min_events=5)
            self.assertEqual(payload["schema_version"], "1.1")
            self.assertEqual(len(payload["flows"]), 1)
            flow = payload["flows"][0]
            self.assertEqual(flow["time_deltas"], [60.0] * 5)
            self.assertEqual(flow["bytes_sent"], [240] * 6)
            self.assertEqual(flow["total_packets"], [5] * 6)
            self.assertEqual(flow["durations"], [0.25] * 6)

    def test_zeek_tsv_conn_log_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conn_tsv.log"
            header = [
                "#separator \\x09",
                "#fields\tts\tid.orig_h\tid.resp_h\tid.resp_p\tproto\tduration\torig_bytes\torig_pkts\tresp_pkts",
            ]
            rows = [
                f"{1700000000.0 + i * 30.0}\t10.0.0.9\t203.0.113.5\t53\tudp\t0.1\t80\t1\t1"
                for i in range(5)
            ]
            path.write_text("\n".join(header + rows) + "\n", encoding="utf-8")
            payload = prepare_zeek_conn(path, dataset_id="zeek-tsv", min_events=5)
            self.assertEqual(len(payload["flows"]), 1)
            self.assertEqual(payload["flows"][0]["protocol"], "udp")
            self.assertEqual(payload["flows"][0]["time_deltas"], [30.0] * 4)

    def test_sysmon_network_adapter_groups_by_process_guid(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sysmon.jsonl"
            lines = [
                json.dumps({
                    "ProcessGuid": "{11111111-2222-3333-4444-555555555555}",
                    "UtcTime": f"2026-01-01T00:0{i}:00Z",
                    "Image": "C:\\Windows\\System32\\beacon.exe",
                    "DestinationIp": "198.51.100.77",
                    "DestinationPort": 443,
                    "Protocol": "tcp",
                })
                for i in range(5)
            ]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            payload = prepare_sysmon_network(path, dataset_id="sysmon-test", min_events=5)
            self.assertEqual(payload["schema_version"], "1.1")
            self.assertEqual(len(payload["flows"]), 1)
            self.assertEqual(payload["flows"][0]["time_deltas"], [60.0] * 4)

    def test_ctu13_wrapper_and_runner_schema_1_1(self):
        fields = "StartTime,Dur,Proto,SrcAddr,Sport,Dir,DstAddr,Dport,State,sTos,dTos,TotPkts,TotBytes,SrcBytes,Label".split(",")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = root / "mini.binetflow"
            with src.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                for i in range(6):
                    writer.writerow({
                        "StartTime": f"2011/08/10 10:0{i}:00.000000",
                        "Dur": "0.5",
                        "Proto": "udp",
                        "SrcAddr": "147.32.84.165",
                        "Sport": "50000",
                        "Dir": "->",
                        "DstAddr": "91.221.71.46",
                        "Dport": "53",
                        "State": "CON",
                        "sTos": "0",
                        "dTos": "0",
                        "TotPkts": "2",
                        "TotBytes": "240",
                        "SrcBytes": "120",
                        "Label": "flow=From-Botnet-V42-UDP-DNS",
                    })
            payload = prepare_ctu13(src, dataset_id="ctu-mini", protocols=("tcp", "udp"), min_events=5)
            self.assertEqual(payload["schema_version"], "1.1")
            self.assertEqual(len(payload["flows"]), 1)
            self.assertEqual(payload["flows"][0]["total_packets"], [2] * 6)
            self.assertEqual(payload["flows"][0]["durations"], [0.5] * 6)

            flows_path = root / "flows.json"
            flows_path.write_text(json.dumps(payload), encoding="utf-8")
            config = {
                "dataset_id": "ctu-mini",
                "input_csv": str(root / "unused.csv"),
                "processed_json": str(flows_path),
                "scores_json": str(root / "baseline.json"),
                "model_scores_dir": str(root / "model_scores"),
                "baseline": {"min_events": 5},
                "rita": {"min_events": 5},
                "spectral": {"min_events": 5},
            }
            cfg_path = root / "cfg.json"
            cfg_path.write_text(json.dumps(config), encoding="utf-8")
            for name in ("rita", "spectral"):
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = main(["model", "--name", name, "--config", str(cfg_path)])
                self.assertEqual(rc, 0)
                self.assertTrue((root / "model_scores" / f"{name}.json").exists())


if __name__ == "__main__":
    unittest.main()
