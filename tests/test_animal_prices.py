"""Tests for `animal_prices.py` — `!sell all` ka estimate."""

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import animal_prices  # noqa: E402


class PriceTests(unittest.TestCase):
    def test_known_animals(self):
        self.assertEqual(animal_prices.price_of("bee"), 1)
        self.assertEqual(animal_prices.price_of("Bee"), 1)
        self.assertEqual(animal_prices.price_of("baby_chick"), 3)
        self.assertEqual(animal_prices.price_of("cat"), 10)
        self.assertEqual(animal_prices.price_of("dragon"), 5000)
        self.assertEqual(animal_prices.price_of("gowl"), 15000)
        self.assertEqual(animal_prices.price_of("gpanda"), 30000)
        self.assertEqual(animal_prices.price_of("dgorilla"), 250000)
        self.assertEqual(animal_prices.price_of("hlizard"), 1000000)

    def test_rank_fallback_when_not_in_table(self):
        # table me nahi, par rank map se price mile
        self.assertEqual(animal_prices.price_of("penguin"), 250)
        self.assertEqual(animal_prices.price_of("glitchparrot"), 300000)

    def test_unknown_is_none_never_zero(self):
        self.assertIsNone(animal_prices.price_of("not_an_animal"))
        self.assertIsNone(animal_prices.price_of(""))

    def test_plural_variants(self):
        self.assertEqual(animal_prices.price_of("bees"), 1)
        self.assertEqual(animal_prices.price_of("lady-beetle"), 1)

    def test_name_normalisation(self):
        self.assertEqual(animal_prices.normalize_name("Baby Chick"), "baby_chick")
        self.assertEqual(animal_prices.normalize_name("  Wolf!  "), "wolf")


class EstimateTests(unittest.TestCase):
    def test_estimate_sums_and_marks_unknown(self):
        out = animal_prices.estimate(
            [
                {"name": "bee", "count": 10},
                {"name": "wolf", "count": 1},
                {"name": "mystery", "count": 2},
            ]
        )
        self.assertEqual(out["cowoncy"], 250010)
        self.assertEqual(out["total"], 13)
        self.assertEqual(out["unknown"], ["mystery"])
        self.assertEqual(out["unknown_count"], 1)

    def test_zero_and_bad_counts_ignored(self):
        out = animal_prices.estimate(
            [{"name": "bee", "count": 0}, {"name": "bug", "count": "x"}]
        )
        self.assertEqual(out["cowoncy"], 0)
        self.assertEqual(out["total"], 0)

    def test_custom_price_table(self):
        out = animal_prices.estimate(
            [{"name": "mystery", "count": 3}], prices={"mystery": 500}
        )
        self.assertEqual(out["cowoncy"], 1500)
        self.assertEqual(out["unknown"], [])


class OverrideTests(unittest.TestCase):
    def test_load_json_prices_plain_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "p.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"mystery": 700, "Bee": 2}, handle)
            prices = animal_prices.load_json_prices(path)
            self.assertEqual(prices["mystery"], 700)
            self.assertEqual(prices["bee"], 2)

    def test_load_json_prices_emoji_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "emojis.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"<a:hlizard:1>": {"name": "hlizard", "sell_price": 1000000}}, handle)
            self.assertEqual(animal_prices.load_json_prices(path)["hlizard"], 1000000)

    def test_bad_json_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{not json")
            self.assertEqual(animal_prices.load_json_prices(path), {})

    def test_price_table_reads_engine_dir(self):
        base = os.path.join(ROOT, "blue-toolkit")
        table = animal_prices.price_table(base)
        self.assertEqual(table["bee"], 1)
        self.assertEqual(table["hlizard"], 1000000)

    def test_price_table_without_dir_is_bundled(self):
        self.assertEqual(animal_prices.price_table(None), animal_prices.BUNDLED_PRICES)


if __name__ == "__main__":
    unittest.main()
