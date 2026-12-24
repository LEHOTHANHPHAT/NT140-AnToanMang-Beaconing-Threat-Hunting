"""Unit tests for RITA-style statistical beaconing baseline (Eq. 5)."""

import random
import unittest

from src.baselines.rita import score_flow, score_flows


class RitaBaselineTests(unittest.TestCase):
    def test_regular_scores_higher_than_jitter_and_random(self):
        rng = random.Random(42)
        regular = {
            "flow_id": "regular",
            "event_count": 40,
            "time_deltas": [60.0] * 39,
            "bytes_sent": [256] * 40,
        }
        jitter = {
            "flow_id": "jitter",
            "event_count": 40,
            "time_deltas": [rng.uniform(48.0, 72.0) for _ in range(39)],
            "bytes_sent": [256 + rng.randint(-12, 12) for _ in range(40)],
        }
        rand_flow = {
            "flow_id": "random",
            "event_count": 40,
            "time_deltas": [rng.expovariate(1.0 / 60.0) for _ in range(39)],
            "bytes_sent": [rng.randint(100, 12000) for _ in range(40)],
        }

        s_reg = score_flow(regular)
        s_jit = score_flow(jitter)
        s_rnd = score_flow(rand_flow)

        self.assertEqual(s_reg["status"], "ok")
        self.assertGreater(s_reg["score"], s_jit["score"])
        self.assertGreater(s_jit["score"], s_rnd["score"])
        for rec in (s_reg, s_jit, s_rnd):
            self.assertGreaterEqual(rec["score"], 0.0)
            self.assertLessEqual(rec["score"], 1.0)

    def test_short_flow_is_skipped(self):
        flow = {
            "flow_id": "short",
            "event_count": 3,
            "time_deltas": [60.0, 60.0],
            "bytes_sent": [200, 200, 200],
        }
        rec = score_flow(flow, {"rita": {"min_events": 5}})
        self.assertEqual(rec["status"], "skipped")
        self.assertIsNone(rec["score"])
        self.assertIn("fewer_than_5_events", rec["skip_reason"])

    def test_score_flows_accepts_payload_dict(self):
        payload = {
            "schema_version": "1.1",
            "flows": [{
                "flow_id": "f1",
                "event_count": 6,
                "time_deltas": [30.0] * 5,
                "bytes_sent": [128] * 6,
            }],
        }
        records = score_flows(payload)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
