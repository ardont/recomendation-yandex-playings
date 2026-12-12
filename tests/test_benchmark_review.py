"""Guard the independent review packet and its comparison path."""

import csv
import json
import unittest
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from scripts.review_extended_benchmark import compare_responses, review_cases, write_packet
from scripts.validate_extended_benchmark import BENCHMARK


class BlindReviewTests(unittest.TestCase):
    def test_blind_pack_has_complete_coverage_without_reference_labels(self):
        manifest, _, cases = review_cases(BENCHMARK, "check")
        self.assertEqual(len({case.game_id for items in cases.values() for case in items}), 120)
        self.assertEqual(sum(manifest["files"].values()), 808)
        self.assertEqual(set(manifest["files"].values()), {101})
        repeat, _, _ = review_cases(BENCHMARK, "check")
        different, _, _ = review_cases(BENCHMARK, "check-other")
        self.assertEqual(repeat, manifest)
        self.assertNotEqual(different["packet_id"], manifest["packet_id"])

        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "blind.zip"
            self.assertEqual(write_packet(BENCHMARK, "check", output), manifest)
            with ZipFile(output) as archive:
                self.assertEqual(set(archive.namelist()), {"README.md", "packet.json", *manifest["files"]})
                for name in manifest["files"]:
                    with StringIO(archive.read(name).decode("utf-8-sig")) as source:
                        records = list(csv.DictReader(source))
                    self.assertEqual(len(records), 101)
                    for row in records:
                        self.assertEqual(set(row), {
                            "case_id", "title", "description", "how_to_play", "relevance", "evidence", "note",
                        })
                        self.assertRegex(row["case_id"], r"^r-[a-f0-9]{16}$")
                        self.assertEqual((row["relevance"], row["evidence"], row["note"]), ("", "", ""))

    def test_blank_and_partial_responses_are_reported_separately(self):
        manifest, _, cases = review_cases(BENCHMARK, "partial")
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            output = folder / "packet.zip"
            write_packet(BENCHMARK, "partial", output)
            with ZipFile(output) as archive:
                archive.extractall(folder)
            blank = compare_responses(BENCHMARK, "partial", folder)
            self.assertEqual(blank["overall"]["pending"], 808)
            self.assertIsNone(blank["overall"]["raw_agreement"])

            profile_id, available = next(iter(cases.items()))
            positive = next(case for case in available if case.reference == "1")
            negative = next(case for case in available if case.reference == "0")
            uncertain = next(
                case for case in available if case.case_id not in {positive.case_id, negative.case_id}
            )
            answers = {
                positive.case_id: ("1", positive.how_to_play, ""),
                negative.case_id: ("1", negative.description, ""),
                uncertain.case_id: ("?", "", "Два возможных толкования."),
            }
            path = folder / f"{profile_id}.csv"
            with path.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                rows = list(reader)
                fields = reader.fieldnames
            for row in rows:
                if row["case_id"] in answers:
                    row["relevance"], row["evidence"], row["note"] = answers[row["case_id"]]
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(reversed(rows))

            report = compare_responses(BENCHMARK, "partial", folder)
            self.assertEqual(report["packet_id"], manifest["packet_id"])
            self.assertEqual(report["overall"]["binary"], 2)
            self.assertEqual(report["overall"]["uncertain"], 1)
            self.assertEqual(report["overall"]["pending"], 805)
            self.assertEqual(report["overall"]["raw_agreement"], 0.5)
            self.assertEqual(report["overall"]["cohen_kappa"], 0.0)
            self.assertEqual(
                {row["game_id"] for row in report["cases_for_adjudication"]},
                {negative.game_id, uncertain.game_id},
            )
            with self.assertRaisesRegex(ValueError, "version of the review packet"):
                compare_responses(BENCHMARK, "other", folder)

            rows[0]["relevance"] = "0"
            rows[0]["evidence"] = "Этих слов ни в одном поле карточки нет."
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            with self.assertRaisesRegex(ValueError, "evidence must be copied"):
                compare_responses(BENCHMARK, "partial", folder)

    def test_final_holdout_has_evidence_and_expected_support(self):
        final = BENCHMARK.parent / "taxonomy-final/holdout.json"
        data = json.loads(final.read_text(encoding="utf-8"))
        self.assertEqual(data["split"], "test")
        self.assertEqual(len(data["games"]), 24)
        self.assertEqual(len(data["reviewed_tags"]), 15)
        games = data["games"]
        self.assertTrue(all(game["synthetic"] is True for game in games))
        for tag in data["reviewed_tags"]:
            self.assertGreaterEqual(sum(tag in game["gold"] for game in games), 3)
        for game in games:
            self.assertEqual(set(game["gold"]), game["evidence"].keys())
            for row in game["evidence"].values():
                self.assertIn(row["quote"], game[row["field"]])
