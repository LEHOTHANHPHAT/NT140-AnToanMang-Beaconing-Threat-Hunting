"""Tests for modern model upgrades: Van Loan CT-HMM, STL/auto TSD, Spectral, Ensemble."""

import unittest

import numpy as np

from src.models import ct_hmm, ensemble, hmm, spectral, tsd


def _make_flow(flow_id, deltas, bytes_sent=None):
    deltas = [float(x) for x in deltas]
    if bytes_sent is None:
        bytes_sent = [256] * (len(deltas) + 1)
    rel = [0.0]
    for dt in deltas:
        rel.append(rel[-1] + dt)
    return {
        "flow_id": flow_id,
        "event_count": len(deltas) + 1,
        "relative_times_seconds": rel,
        "time_deltas": deltas,
        "bytes_sent": [float(b) for b in bytes_sent],
    }


class ModernModelUpgradeTests(unittest.TestCase):
    def test_van_loan_generator_update_preserves_ctmc_properties(self):
        Q = np.array([[-0.3, 0.3], [0.15, -0.15]])
        times = np.array([1.0, 2.0, 1.0, 5.0, 2.0, 0.0, 3.0])
        P = ct_hmm.transition_matrices(Q, times)
        rng = np.random.default_rng(0)
        log_em = rng.normal(-2.0, 1.0, (len(times) + 1, 2))
        pi = np.array([0.5, 0.5])
        _, _, _, step_xi = ct_hmm._forward_backward(log_em, P, pi, return_step_xi=True)

        Q_new = ct_hmm.update_generator_van_loan(Q, step_xi, times)
        self.assertEqual(Q_new.shape, (2, 2))
        np.testing.assert_allclose(Q_new.sum(axis=1), 0.0, atol=1e-12)
        self.assertGreaterEqual(Q_new[0, 1], 0.0)
        self.assertGreaterEqual(Q_new[1, 0], 0.0)
        self.assertLessEqual(Q_new[0, 0], 0.0)
        self.assertLessEqual(Q_new[1, 1], 0.0)

    def test_van_loan_eigen_shortcut_matches_block_expm_exactly(self):
        Q = np.array([
            [-0.4, 0.25, 0.15],
            [0.10, -0.30, 0.20],
            [0.05, 0.20, -0.25],
        ])
        unique_times = np.array([0.5, 1.5, 4.0])
        rng = np.random.default_rng(99)
        ratio = rng.uniform(0.1, 2.0, size=(3, 3, 3))
        s_eigen = ct_hmm._van_loan_integrals_eigen(Q, unique_times, ratio)
        s_block = ct_hmm._van_loan_integrals_block_expm(Q, unique_times, ratio)
        self.assertIsNotNone(s_eigen)
        np.testing.assert_allclose(s_eigen, s_block, atol=1e-10)

    def test_paper_ablation_modes_work_for_hmm_cthmm_tsd(self):
        rng = np.random.default_rng(12)
        flow = _make_flow("jit", rng.uniform(48, 72, 35), rng.uniform(220, 280, 36))

        h = hmm.score_flow(flow, {"hmm": {"n_states": 4, "state_selection": "likelihood", "scoring_mode": "paper", "n_init": 1}})
        c = ct_hmm.score_flow(flow, {"ct_hmm": {"n_states": 3, "state_selection": "likelihood", "scoring_mode": "paper", "q_update": "first_order", "n_init": 1, "n_iter": 15}})
        t = tsd.score_flow(flow, {"tsd": {"decomposition": "classical", "period": 6, "scoring_mode": "paper"}})

        for rec in (h, c, t):
            self.assertEqual(rec["status"], "ok")
            self.assertGreaterEqual(rec["score"], 0.0)
            self.assertLessEqual(rec["score"], 1.0)

    def test_stl_and_auto_period_detects_multi_periodicity(self):
        # Alternating period-2 beacon (12s, 55s) with outlier spike
        deltas = [12.0 if i % 2 == 0 else 55.0 for i in range(40)]
        deltas[20] = 600.0
        flow = _make_flow("multi", deltas, [200.0 if i % 2 == 0 else 400.0 for i in range(41)])
        rec = tsd.score_flow(flow, {"tsd": {"decomposition": "stl", "period": "auto"}})
        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["metadata"]["decomposition"], "stl")
        self.assertEqual(rec["feature_details"]["time_deltas"]["period"], 2)

    def test_spectral_detector_separates_beacons_from_random_and_bursty(self):
        rng = np.random.default_rng(7)
        regular = _make_flow("reg", [60.0] * 49, [256.0] * 50)
        noisy = _make_flow("noisy", [60.0] * 20 + [600.0] + [60.0] * 28, [256.0] * 50)
        multi = _make_flow("multi", [12.0 if i % 2 == 0 else 55.0 for i in range(49)], [180.0 if i % 2 == 0 else 420.0 for i in range(50)])
        rand_f = _make_flow("rand", rng.exponential(60.0, 49), rng.uniform(100, 4000, 50))
        bursty_deltas = ([2.5] * 8 + [450.0]) * 5 + [2.5] * 4
        bursty = _make_flow("bursty", bursty_deltas[:49], rng.uniform(200, 5000, 50))

        s_reg = spectral.score_flow(regular)["feature_scores"]["time_deltas"]
        s_noisy = spectral.score_flow(noisy)["feature_scores"]["time_deltas"]
        s_multi = spectral.score_flow(multi)["feature_scores"]["time_deltas"]
        s_rand = spectral.score_flow(rand_f)["feature_scores"]["time_deltas"]
        s_bursty = spectral.score_flow(bursty)["feature_scores"]["time_deltas"]

        self.assertGreater(s_reg, s_rand)
        self.assertGreater(s_noisy, s_rand)
        self.assertGreater(s_multi, s_rand)
        self.assertGreater(s_multi, s_bursty)

    def test_ensemble_three_branch_and_length_shrinkage(self):
        short_flow = {"flow_id": "short-5", "event_count": 5}
        long_flow = {"flow_id": "long-60", "event_count": 60}
        state_s = {"time_deltas": 0.8, "bytes_sent": 0.9}
        tsd_s = {"time_deltas": 0.7, "bytes_sent": 0.85}
        spec_s = {"time_deltas": 0.95, "bytes_sent": 0.9}

        cfg = {"ensemble": {"use_spectral": True, "length_shrinkage_k": 10.0}}
        r_short = ensemble.score_flow(short_flow, state_s, tsd_s, cfg, spectral_scores=spec_s)
        r_long = ensemble.score_flow(long_flow, state_s, tsd_s, cfg, spectral_scores=spec_s)

        self.assertEqual(r_short["metadata"]["raw_score"], 0.925)
        self.assertEqual(r_long["metadata"]["raw_score"], 0.925)
        # Longer evidence retains higher confidence than a 5-event coincidence
        self.assertGreater(r_long["score"], r_short["score"])


if __name__ == "__main__":
    unittest.main()
