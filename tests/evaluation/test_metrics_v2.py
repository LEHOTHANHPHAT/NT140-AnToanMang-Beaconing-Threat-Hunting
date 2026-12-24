"""Unit tests for unified evaluation metrics (Top-p%, ROC-AUC, PR-AUC)."""

import unittest

from src.evaluation.metrics import (
    evaluate_predictions,
    evaluate_top_p,
    pr_auc,
    roc_auc,
    roc_curve_points,
    sweep_top_p,
)


class UnifiedMetricsTests(unittest.TestCase):
    def test_evaluate_predictions_handles_skipped_explicitly(self):
        labels = {"a": 1, "b": 1, "c": 0, "d": 0}
        preds = [
            {"flow_id": "a", "predicted": 1},
            {"flow_id": "b", "predicted": None},
            {"flow_id": "c", "predicted": 0},
            {"flow_id": "d", "predicted": 1},
        ]
        m = evaluate_predictions(labels, preds)
        self.assertEqual((m["tp"], m["fp"], m["fn"], m["tn"]), (1, 1, 0, 1))
        self.assertEqual(m["skipped"], 1)
        self.assertAlmostEqual(m["coverage"], 0.75)
        self.assertAlmostEqual(m["precision"], 0.5)
        self.assertAlmostEqual(m["recall"], 1.0)

    def test_roc_and_pr_auc_perfect_ranking(self):
        rows = [
            {"score": 0.95, "actual": 1},
            {"score": 0.90, "actual": 1},
            {"score": 0.30, "actual": 0},
            {"score": 0.10, "actual": 0},
        ]
        self.assertAlmostEqual(roc_auc(rows), 1.0)
        self.assertAlmostEqual(pr_auc(rows), 1.0)
        pts = roc_curve_points(rows)
        self.assertEqual(pts[0][:2], (0.0, 0.0))
        self.assertEqual(pts[-1][:2], (1.0, 1.0))

    def test_top_p_gray_list_evaluation_and_sweep(self):
        records = [
            {"flow_id": f"f{i}", "score": 1.0 - i * 0.1}
            for i in range(10)
        ]
        labels = {f"f{i}": (1 if i < 2 else 0) for i in range(10)}
        top20 = evaluate_top_p(records, labels, p_percent=20.0)
        self.assertEqual(top20["gray_list_size"], 2)
        self.assertAlmostEqual(top20["precision"], 1.0)
        self.assertAlmostEqual(top20["recall"], 1.0)
        self.assertAlmostEqual(top20["fpr"], 0.0)

        sweep = sweep_top_p(records, labels, p_values=(10.0, 20.0, 50.0))
        self.assertEqual(len(sweep), 3)
        self.assertEqual(sweep[0]["gray_list_size"], 1)
        self.assertEqual(sweep[2]["gray_list_size"], 5)


if __name__ == "__main__":
    unittest.main()
