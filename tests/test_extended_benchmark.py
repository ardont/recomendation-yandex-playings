"""Checks for the frozen benchmark and the coverage requirements."""

import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.validate_extended_benchmark import BENCHMARK, validate_benchmark


class ExtendedBenchmarkTests(unittest.TestCase):
    def test_frozen_snapshot_and_ml_protocol(self):
        protocol, summary = validate_benchmark(BENCHMARK)
        self.assertEqual(summary["games"], 120)
        self.assertEqual(len(summary["genres"]), 16)
        self.assertEqual(summary["splits"], {"feedback": 24, "development": 32, "holdout": 64})
        self.assertEqual(len(protocol["profiles"]), 8)
        self.assertEqual(summary["contrasts"], 7)
        self.assertEqual(summary["scenarios"], 5)

    def test_rejects_a_profile_with_the_previous_precision_ceiling(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "extended"
            shutil.copytree(BENCHMARK, directory)
            path = directory / "profiles.json"
            profiles = json.loads(path.read_text(encoding="utf-8"))
            holdout = profiles["profiles"][0]["relevant"]["holdout"]
            profiles["profiles"][0]["relevant"]["holdout"] = dict(list(holdout.items())[:4])
            path.write_text(json.dumps(profiles, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Precision@5 ceiling"):
                validate_benchmark(directory)

    def test_cannot_reuse_labels_after_catalog_changes(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "extended"
            shutil.copytree(BENCHMARK, directory)
            path = directory / "catalog.json"
            with path.open("a", encoding="utf-8") as stream:
                stream.write("\n")
            with self.assertRaisesRegex(ValueError, "checksum"):
                validate_benchmark(directory)


if __name__ == "__main__":
    unittest.main()
