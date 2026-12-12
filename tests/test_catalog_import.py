import csv
import json
import os
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.ingestion.catalog import CatalogError, import_catalog
from src.ingestion.export import export_catalog


ROOT = Path(__file__).resolve().parents[1]
DATE = "2026-12-12"
OUTPUT_FILES = ("catalog.json", "memberships.csv", "matrix.csv", "quality_report.json")


def game(game_id="dev-a", **changes):
    return {
        "game_id": game_id,
        "title": "Синтетическая мозаика",
        "description": "Сопоставьте плитки по форме.",
        "genres": ["puzzles"],
        "source_tags": ["logic"],
        "launch_url": "https://play.example.invalid/a",
        "source_url": "https://catalog.example.invalid/a",
        "collected_at": DATE,
        "synthetic": True,
        **changes,
    }


def membership(category_id="dev_logic", **changes):
    return {
        "category_id": category_id,
        "rank": 1,
        "rank_basis": "fixture_order",
        "source_url": "https://catalog.example.invalid/list",
        "collected_at": DATE,
        **changes,
    }


class CatalogImportTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def write_json(self, name, payload):
        file = self.root / name
        file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return file

    def run_cli(self, source, *args):
        return subprocess.run(
            [sys.executable, "-m", "src.ingestion", str(source), *map(str, args)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_fixture_command_matches_committed_exports(self):
        output = self.root / "output"
        source = ROOT / "data/fixtures/dev_catalog.json"
        run = self.run_cli(source, "--output-dir", output)
        self.assertEqual(run.returncode, 0, run.stderr)

        for name in OUTPUT_FILES:
            self.assertEqual((output / name).read_bytes(), (ROOT / "data/processed" / name).read_bytes())
        report = json.loads((output / "quality_report.json").read_text(encoding="utf-8"))
        catalog = json.loads((output / "catalog.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(catalog), 30)
        self.assertEqual(len({item["game_id"] for item in catalog}), len(catalog))
        self.assertTrue(all(item["synthetic"] and isinstance(item["game_id"], str) for item in catalog))
        self.assertTrue(all(item["launch_url"].endswith(f".invalid/{item['game_id']}") for item in catalog))
        self.assertFalse(report["matrix"]["top_20_verified"])
        for name, checksum in report["sha256"].items():
            self.assertEqual(sha256((output / name).read_bytes()).hexdigest(), checksum)

    def test_csv_catalog_and_separate_memberships(self):
        catalog = self.root / "input.csv"
        fields = {
            "game_id": "dev-a",
            "title": "Два, три",
            "description": "Тест поля с запятой и переводом строки.\nВторая строка.",
            "genres": '["puzzles","puzzles","strategy"]',
            "source_tags": '["logic"]',
            "launch_url": "https://play.example.invalid/a",
            "source_url": "https://catalog.example.invalid/a",
            "collected_at": "2026-12-12T03:00:00+03:00",
            "synthetic": "true",
            "image_url": "",
        }
        with catalog.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(fields))
            writer.writeheader()
            writer.writerow(fields)
        member = self.root / "observations.csv"
        member.write_text(
            "game_id,genre_id,category_id,rank,rank_basis,source_url,collected_at,region\n"
            "dev-a,strategy,dev_logic,2,fixture_order,https://catalog.example.invalid/list,2026-12-12,\n",
            encoding="utf-8",
        )
        result = import_catalog(catalog, member)
        self.assertEqual(result.catalog[0]["genres"], ["puzzles", "strategy"])
        self.assertEqual(result.catalog[0]["description"], fields["description"])
        self.assertEqual(result.catalog[0]["collected_at"], "2026-12-12T00:00:00Z")
        self.assertIsNone(result.catalog[0]["image_url"])
        self.assertEqual(result.memberships[0]["rank"], 2)
        cells = {row["genre_id"]: row for row in result.matrix}
        self.assertEqual(cells["puzzles"]["status"], "unobserved")
        self.assertEqual(cells["strategy"]["game_ids"], ["dev-a"])

    def test_normalizes_duplicate_ids_and_keeps_first_seen_order(self):
        first = game(7, memberships=[membership()])
        second = game("dev-b", genres=["race"], memberships=[membership("dev_quick")])
        duplicate = game(
            "7",
            title="Заголовок дубля",
            genres=["puzzles", "strategy"],
            source_tags=["logic", "resources"],
            how_to_play="Расставьте плитки.",
            memberships=[membership(), membership("dev_build")],
        )
        result = import_catalog(self.write_json("input.json", [first, second, duplicate]))
        self.assertEqual([item["game_id"] for item in result.catalog], ["7", "dev-b"])
        combined = result.catalog[0]
        self.assertEqual(combined["title"], first["title"])
        self.assertEqual(combined["genres"], ["puzzles", "strategy"])
        self.assertEqual(combined["source_tags"], ["logic", "resources"])
        self.assertEqual(combined["how_to_play"], duplicate["how_to_play"])
        self.assertEqual(result.report["duplicate_game_ids"], {"7": 1})
        self.assertEqual(result.report["scalar_conflicts"][0]["fields"], ["title"])
        rows = {(row["game_id"], row["genre_id"], row["category_id"]) for row in result.memberships}
        self.assertEqual(len(rows), len(result.memberships))
        self.assertIn(("7", "strategy", "dev_logic"), rows)
        self.assertIn(("7", "puzzles", "dev_build"), rows)

    def test_matrix_uses_memberships_and_preserves_independent_observations(self):
        data = [game(memberships=[membership(), membership(rank=5, region="sample-a")])]
        data.append(game("dev-b", memberships=[membership(rank=3, rank_basis="second_observation")]))
        data.append(game("dev-c", genres=["race"], source_tags=["dev_logic"]))
        result = import_catalog(self.write_json("input.json", data))
        self.assertEqual(len(result.memberships), 3)
        cells = {row["genre_id"]: row for row in result.matrix}
        self.assertEqual(cells["puzzles"]["collected_count"], 2)
        self.assertEqual(cells["puzzles"]["game_ids"], ["dev-a", "dev-b"])
        self.assertEqual(cells["puzzles"]["rank_basis"], "mixed")
        self.assertIsNone(cells["puzzles"]["candidate_count"])
        self.assertEqual(cells["race"]["status"], "unobserved")
        self.assertEqual(cells["race"]["game_ids"], [])

    def test_keeps_memberships_without_genre_out_of_the_matrix(self):
        source = self.write_json("input.json", [game(genres=[], memberships=[membership()])])
        result = import_catalog(source)
        self.assertIsNone(result.memberships[0]["genre_id"])
        self.assertEqual(result.matrix, [])
        self.assertEqual(result.report["membership_rows_without_genre"], 1)

    def test_rejects_orphan_and_wrong_genre_memberships(self):
        source = self.write_json("input.json", [game()])
        for observation, message in [
            (membership(game_id="missing"), "unknown game_id"),
            (membership(game_id="dev-a", genre_id="race"), "absent from the game's genres"),
        ]:
            with self.subTest(observation=observation):
                member = self.write_json("member.json", [observation])
                with self.assertRaisesRegex(CatalogError, message):
                    import_catalog(source, member)

    def test_rejects_invalid_fields(self):
        for changes, field in [
            ({"game_id": True}, "game_id"),
            ({"description": None}, "description"),
            ({"genres": "puzzles"}, "genres"),
            ({"source_tags": False}, "source_tags"),
            ({"launch_url": "file:///tmp/a"}, "launch_url"),
            ({"launch_url": "https://user:secret@example.invalid/a"}, "launch_url"),
            ({"collected_at": "2026-12-12T12:00:00"}, "collected_at"),
            ({"memberships": False}, "memberships"),
            ({"memberships": [membership(rank=0)]}, "rank"),
        ]:
            with self.subTest(field=field, changes=changes):
                source = self.write_json("input.json", [game(**changes)])
                with self.assertRaisesRegex(CatalogError, field):
                    import_catalog(source)

    def test_rejects_switching_a_duplicate_between_synthetic_and_other_data(self):
        source = self.write_json("input.json", [game(), game(synthetic=False)])
        with self.assertRaisesRegex(CatalogError, "conflicting values"):
            import_catalog(source)

    def test_ignores_unspecified_fields_and_does_not_export_review_content(self):
        source = self.write_json("input.json", [game(reviews=[{"text": "Test author text"}], rating=4.5)])
        result = import_catalog(source)
        self.assertNotIn("reviews", result.catalog[0])

    def test_failed_validation_leaves_existing_output_untouched(self):
        source = self.write_json("input.json", [game()])
        output = self.root / "output"
        successful = self.run_cli(source, "--output-dir", output)
        self.assertEqual(successful.returncode, 0, successful.stderr)
        original = {name: (output / name).read_bytes() for name in OUTPUT_FILES}
        invalid = self.write_json("invalid.json", [game(description=None)])
        failed = self.run_cli(invalid, "--output-dir", output)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("record 1: description", failed.stderr)
        self.assertEqual({name: (output / name).read_bytes() for name in OUTPUT_FILES}, original)

    def test_failed_publish_restores_previous_artifacts(self):
        output = self.root / "output"
        source = self.write_json("input.json", [game()])
        export_catalog(import_catalog(source), output)
        original = {name: (output / name).read_bytes() for name in OUTPUT_FILES}
        other = self.write_json("other.json", [game("dev-b", memberships=[membership()])])
        replace = os.replace

        def fail_during_publish(src, dst):
            if src.name == "matrix.csv" and src.parent.name.startswith(".catalog-"):
                raise OSError("test publish failure")
            return replace(src, dst)

        with patch("src.ingestion.export.os.replace", side_effect=fail_during_publish):
            with self.assertRaisesRegex(OSError, "test publish failure"):
                export_catalog(import_catalog(other), output)
        self.assertEqual({name: (output / name).read_bytes() for name in OUTPUT_FILES}, original)
        self.assertFalse((output / ".import-catalog.lock").exists())

    def test_exports_empty_catalog_and_preserves_other_workstreams_files(self):
        source = self.write_json("input.json", [])
        output = self.root / "output"
        output.mkdir()
        features = output / "game_features.jsonl"
        features.write_text("test\n", encoding="utf-8")
        export_catalog(import_catalog(source), output)
        self.assertEqual(json.loads((output / "catalog.json").read_text(encoding="utf-8")), [])
        self.assertEqual(features.read_text(encoding="utf-8"), "test\n")


if __name__ == "__main__":
    unittest.main()
