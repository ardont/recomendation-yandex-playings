import csv
import json
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from src.ingestion.catalog import CatalogError
from src.ingestion.source_package import import_source_package


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "data/fixtures"
CATALOG = FIXTURES / "dev_catalog.json"
DEV_PACKAGE = FIXTURES / "dev_catalog_package.json"
DATE = "2026-12-12"


class SourcePackageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.game = json.loads(CATALOG.read_text(encoding="utf-8"))[0]

    def write_json(self, name, payload):
        file = self.root / name
        file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return file

    def write_package(self, **changes):
        catalog = self.write_json("catalog.json", [self.game])
        return self.write_json("package.json", {
            "catalog": catalog.name,
            "source": {
                "kind": "synthetic",
                "source_url": "https://catalog.example.invalid/",
                "collected_at": DATE,
            },
            **changes,
        })

    def run_cli(self, package, output, *flags):
        return subprocess.run(
            [sys.executable, "-m", "src.ingestion", "--package", str(package), "--output-dir", str(output), *flags],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_dev_package_preserves_catalog_and_exports_dictionary(self):
        output = self.root / "output"
        run = self.run_cli(DEV_PACKAGE, output)
        self.assertEqual(run.returncode, 0, run.stderr)
        for name in ("catalog.json", "memberships.csv", "matrix.csv"):
            self.assertEqual((output / name).read_bytes(), (ROOT / "data/processed" / name).read_bytes())

        tags = json.loads((output / "source_tags.json").read_text(encoding="utf-8"))
        report = json.loads((output / "quality_report.json").read_text(encoding="utf-8"))
        saved_report = json.loads((FIXTURES / "dev_catalog_package_report.json").read_text(encoding="utf-8"))
        self.assertEqual(len(tags), 36)
        self.assertEqual(report, saved_report)
        self.assertEqual(report["source"]["kind"], "synthetic")
        self.assertEqual(report["tag_dictionary"]["resolved_ids"], 36)
        self.assertEqual(report["tag_dictionary"]["unresolved_ids"], [])
        self.assertEqual(report["sha256"]["source_tags.json"], sha256((output / "source_tags.json").read_bytes()).hexdigest())
        self.assertFalse(report["matrix"]["top_20_verified"])

    def test_imports_approved_delivery_shape_with_csv_catalog_and_json_dictionary(self):
        game = {
            **self.game,
            "synthetic": False,
            "source_tags": ["47", "b", "unresolved"],
            "genres": ["puzzles", "casual"],
        }
        game.pop("memberships")
        catalog = self.root / "delivered.csv"
        with catalog.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(game))
            writer.writeheader()
            writer.writerow({
                field: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, bool)) else value
                for field, value in game.items()
            })
        first_tag = {"tag_id": 47, "title": "Узор", "source_url": "https://catalog.example.invalid/tag/47"}
        dictionary = self.write_json("tags.json", [
            first_tag,
            {**first_tag, "tag_id": "47"},
            {**first_tag, "tag_id": "b", "source_url": "https://catalog.example.invalid/tag/b"},
        ])
        membership = self.root / "memberships.csv"
        membership.write_text(
            "game_id,genre_id,category_id,rank,rank_basis,source_url,collected_at,region\n"
            f"{game['game_id']},puzzles,logic,8,observed_list_position,https://catalog.example.invalid/list,{DATE},sample-a\n",
            encoding="utf-8",
        )
        package = self.write_package(
            catalog=catalog.name,
            source_tags=dictionary.name,
            memberships=membership.name,
            source={
                "kind": "authorized",
                "source_url": "https://catalog.example.invalid/delivery",
                "collected_at": DATE,
                "permission_ref": "test-permission-ref",
            },
        )
        result = import_source_package(package)
        for field in ("description", "how_to_play", "genres", "source_tags", "source_url"):
            self.assertEqual(result.catalog[0][field], game[field])
        self.assertIsNone(result.catalog[0]["image_url"])
        self.assertEqual(result.report["source"]["permission_ref"], "test-permission-ref")
        self.assertEqual([tag["tag_id"] for tag in result.source_tags], ["47", "b"])
        self.assertEqual(result.report["tag_dictionary"]["duplicate_rows"], 1)
        self.assertEqual(result.report["tag_dictionary"]["unresolved_ids"], ["unresolved"])
        self.assertEqual(result.report["tag_dictionary"]["games_with_unresolved_tags"], 1)
        self.assertEqual(result.memberships[0]["rank"], 8)
        self.assertEqual(result.memberships[0]["region"], "sample-a")
        self.assertEqual([cell["status"] for cell in result.matrix], ["sample_confirmed", "unobserved"])

    def test_optional_dictionary_reports_unresolved_ids_without_dropping_games(self):
        result = import_source_package(self.write_package())
        self.assertEqual(len(result.catalog), 1)
        self.assertEqual(result.source_tags, [])
        self.assertFalse(result.report["tag_dictionary"]["provided"])
        self.assertCountEqual(result.report["tag_dictionary"]["unresolved_ids"], self.game["source_tags"])

    def test_conflicting_tag_rows_preserve_previous_export(self):
        first_tag = {"tag_id": "tag-a", "title": "Пазлы", "source_url": "https://catalog.example.invalid/tag/a"}
        dictionary = self.write_json("tags.json", [first_tag])
        package = self.write_package(source_tags=dictionary.name)
        output = self.root / "output"
        run = self.run_cli(package, output)
        self.assertEqual(run.returncode, 0, run.stderr)
        original = {file.name: file.read_bytes() for file in output.iterdir()}

        self.write_json(dictionary.name, [first_tag, {**first_tag, "title": "Гонки"}])
        failed = self.run_cli(package, output)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("conflicting dictionary entries", failed.stderr)
        self.assertEqual({file.name: file.read_bytes() for file in output.iterdir()}, original)

    def test_checks_permission_reference_and_synthetic_status(self):
        source = {
            "kind": "authorized",
            "source_url": "https://catalog.example.invalid/delivery",
            "collected_at": DATE,
        }
        with self.assertRaisesRegex(CatalogError, "source.permission_ref"):
            import_source_package(self.write_package(source=source))
        with self.assertRaisesRegex(CatalogError, "synthetic flags"):
            import_source_package(self.write_package(source={**source, "permission_ref": "test-ref"}))

    def test_package_reads_local_files_only(self):
        with self.assertRaisesRegex(CatalogError, "local JSON or CSV file"):
            import_source_package(self.write_package(catalog="https://catalog.example.invalid/catalog.json"))

    def test_research_references_are_not_a_delivered_dictionary(self):
        package = self.write_package(source_tags=str(FIXTURES / "source_tag_references.json"))
        with self.assertRaisesRegex(CatalogError, "expected a JSON array of records"):
            import_source_package(package)

    def test_prepare_ml_reproduces_fixture_reports_and_preserves_exports(self):
        output = self.root / "output"
        run = self.run_cli(DEV_PACKAGE, output, "--prepare-ml")
        self.assertEqual(run.returncode, 0, run.stderr)
        for name in ("catalog.json", "memberships.csv", "matrix.csv"):
            self.assertEqual((output / name).read_bytes(), (ROOT / "data/processed" / name).read_bytes())

        for name in ("dataset_stats.json", "dataset_report.md"):
            self.assertEqual(
                (output / name).read_text(encoding="utf-8"),
                (FIXTURES / "ml_preparation" / name).read_text(encoding="utf-8"),
            )
        quality = json.loads((output / "quality_report.json").read_text(encoding="utf-8"))
        self.assertEqual(len(quality["sha256"]), 7)
        for name, digest in quality["sha256"].items():
            self.assertEqual(sha256((output / name).read_bytes()).hexdigest(), digest)

    def test_prepare_ml_maps_source_ids_to_labels_and_counts_per_game(self):
        tags = self.write_json("tags.json", [
            {"tag_id": tag_id, "title": title, "source_url": f"https://catalog.example.invalid/tag/{tag_id}"}
            for tag_id, title in (("12", "Вращение плиток"), ("20", "Вращение плиток"), ("33", "Контуры"))
        ])
        package = self.write_package(source_tags=tags.name)
        game = {**self.game, "source_tags": ["12", "12", "20", "999"]}
        self.write_json("catalog.json", [game, game, {**game, "game_id": "dev-other", "source_tags": ["12"]}])
        output = self.root / "output"
        run = self.run_cli(package, output, "--prepare-ml")
        self.assertEqual(run.returncode, 0, run.stderr)

        canonical = json.loads((output / "catalog.json").read_text(encoding="utf-8"))
        projected = json.loads((output / "catalog_ml.json").read_text(encoding="utf-8"))
        self.assertEqual([game["game_id"] for game in projected], [game["game_id"] for game in canonical])
        self.assertEqual(canonical[0]["source_tags"], ["12", "20", "999"])
        self.assertEqual(projected[0]["source_tag_ids"], canonical[0]["source_tags"])
        self.assertEqual(projected[0]["source_tags"], ["Вращение плиток"])
        for field in ("description", "how_to_play", "genres", "source_url"):
            self.assertEqual(projected[0][field], canonical[0][field])

        stats = json.loads((output / "dataset_stats.json").read_text(encoding="utf-8"))
        counts = {row["tag_id"]: row["games"] for row in stats["tag_frequency"]}
        self.assertEqual(counts, {"12": 2, "20": 1, "999": 1, "33": 0})
        self.assertEqual(stats["tag_coverage"]["unresolved_ids"], ["999"])
        self.assertEqual(stats["tag_cooccurrence"], [
            {"tag_ids": pair, "games": 1} for pair in (["12", "20"], ["12", "999"], ["20", "999"])
        ])
        original_id = game["game_id"]
        self.assertEqual(stats["duplicates"]["game_ids"], {original_id: 1})
        self.assertEqual(stats["duplicates"]["same_title_and_description"], [[original_id, "dev-other"]])

    def test_prepare_ml_keeps_unused_entries_from_a_570_tag_dictionary(self):
        tags = self.write_json("tags.json", [
            {"tag_id": str(i), "title": f"Тестовый тег {i}", "source_url": f"https://catalog.example.invalid/tag/{i}"}
            for i in range(570)
        ])
        self.game["source_tags"] = ["1"]
        package = self.write_package(source_tags=tags.name)
        output = self.root / "output"
        run = self.run_cli(package, output, "--prepare-ml")
        self.assertEqual(run.returncode, 0, run.stderr)
        stats = json.loads((output / "dataset_stats.json").read_text(encoding="utf-8"))
        self.assertEqual(len(stats["tag_frequency"]), 570)
        self.assertEqual(sum(row["games"] == 0 for row in stats["tag_frequency"]), 569)
