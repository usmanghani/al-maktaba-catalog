"""Tests for OCR benchmark metric normalization and Pareto selection."""

import unittest

from benchmark_ocr import normalize_for_metrics, pareto_frontier, pick_top_two, score_pair


class BenchmarkTests(unittest.TestCase):
    def test_normalization_strips_arabic_diacritics_and_punctuation(self):
        compact, words, _ = normalize_for_metrics("  مُحَمَّدٌ، ﷺ 123! ")
        self.assertNotIn("\u064f", compact)
        self.assertIn("محمد", compact)
        self.assertIn("محمد", words)
        self.assertIn("123", words)

    def test_score_pair_exact_and_partial(self):
        ref = "The quick brown fox jumps over the lazy dog"
        self.assertEqual(score_pair(ref, ref)["cer"], 0.0)
        self.assertEqual(score_pair(ref, ref)["wer"], 0.0)
        partial = score_pair(ref, "The quick brown fox")
        self.assertGreater(partial["cer"], 0.0)
        self.assertGreater(partial["wer"], 0.0)
        self.assertLessEqual(partial["cer"], 1.0)

    def test_pareto_frontier_and_top_two(self):
        models = [
            {"model": "pricey_accurate", "mean_cer": 0.10, "avg_cost_per_page": 0.0010, "errors": 0},
            {"model": "cheap_good", "mean_cer": 0.12, "avg_cost_per_page": 0.0002, "errors": 0},
            {"model": "dominated", "mean_cer": 0.12, "avg_cost_per_page": 0.0005, "errors": 0},
            {"model": "broken", "mean_cer": None, "avg_cost_per_page": None, "errors": 2},
        ]
        frontier = pareto_frontier(models)
        self.assertEqual({m["model"] for m in frontier}, {"pricey_accurate", "cheap_good"})
        selection = pick_top_two(models)
        self.assertEqual(selection["top_two"], ["pricey_accurate", "cheap_good"])
        self.assertEqual(selection["quality_leader"], "pricey_accurate")
        self.assertEqual(selection["pareto_cheapest"], "cheap_good")

    def test_empty_models(self):
        self.assertEqual(pareto_frontier([]), [])
        self.assertEqual(pick_top_two([])["top_two"], [])


if __name__ == "__main__":
    unittest.main()
