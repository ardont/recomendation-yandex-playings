import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from src.ingestion.__main__ import main
from src.ingestion.source_package import import_source_package
from src.ingestion.validation import check_launch_urls, validate_real_catalog


class RealCatalogValidationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.manifest = self.directory / "package.json"
        # Reserved example URLs and mock permission exercise the real-mode predicate offline.
        self.game = {
            "title": "Validation fixture", "description": "A card for a schema test.",
            "genres": ["puzzles"], "launch_url": "https://example.com/play",
            "source_url": "https://example.com/catalog", "collected_at": "2026-12-12", "synthetic": False,
        }

    def _package(self, games, *, permission_ref="fixture:mock-permission"):
        (self.directory / "catalog.json").write_text(json.dumps(games), encoding="utf-8")
        self.manifest.write_text(json.dumps({
            "catalog": "catalog.json",
            "source": {
                "kind": "authorized", "source_url": "https://example.com/catalog",
                "collected_at": "2026-12-12", "permission_ref": permission_ref,
            },
        }), encoding="utf-8")

    def _games(self):
        return [{**self.game, "game_id": f"probe-{i}"} for i in range(30)]

    def _cli(self, *options):
        with patch("sys.argv", [
            "src.ingestion", "--package", str(self.manifest), "--prepare-ml",
            "--validate-real", "--output-dir", str(self.directory / "export"), *options,
        ]):
            return main()

    def test_valid_package_exports_ml_without_requesting_urls(self):
        self._package(self._games())
        with patch("src.ingestion.__main__.check_launch_urls", side_effect=AssertionError("unexpected network")):
            self.assertEqual(self._cli(), 0)
        output = self.directory / "export"
        report = json.loads((output / "catalog_validation.json").read_bytes())
        self.assertTrue(report["valid"])
        self.assertIsNone(report["launch_url_checks"])
        self.assertEqual(report["real_games"], 30)
        self.assertEqual(report["missing_optional_fields"]["how_to_play"], 30)
        self.assertEqual(len(json.loads((output / "catalog_ml.json").read_bytes())), 30)

    def test_real_validation_catches_duplicates_minimum_and_placeholders(self):
        games = self._games()[:2]
        games[0]["launch_url"] = "https://fixture.INVALID./play"
        games[1]["genres"] = []
        self._package([*games, games[0]])
        report = validate_real_catalog(import_source_package(self.manifest))
        errors = " ".join(report["errors"])
        self.assertFalse(report["valid"])
        for error in ("at least 30", "Duplicate game IDs", "at least one genre", ".invalid"):
            self.assertIn(error, errors)

    def test_failed_real_validation_preserves_existing_export(self):
        self._package(self._games())
        self.assertEqual(self._cli(), 0)
        catalog = self.directory / "export/catalog.json"
        before = catalog.read_bytes()
        for games, permission, error in (
            (self._games(), "", "permission_ref"),
            ([{**self.game, "game_id": "bad", "description": ""}], "fixture", "description"),
            ([{**self.game, "game_id": "bad", "launch_url": "javascript:alert(0)"}], "fixture", "HTTP(S)"),
        ):
            with self.subTest(error=error):
                self._package(games, permission_ref=permission)
                self.assertEqual(self._cli("--check-urls"), 1)
                report = json.loads((catalog.parent / "catalog_validation.json").read_bytes())
                self.assertIn(error, " ".join(report["errors"]))
                self.assertIsNone(report["launch_url_checks"])
                self.assertEqual(catalog.read_bytes(), before)

    def test_url_check_is_deduplicated_rate_limited_and_reports_errors(self):
        opener, response = MagicMock(), MagicMock()
        response.__enter__.return_value.status = 200
        opener.open.side_effect = [response, URLError("timeout")]
        games = self._games()[:3]
        games[2]["launch_url"] = "https://example.com/other"
        with (
            patch("src.ingestion.validation.build_opener", return_value=opener) as factory,
            patch("src.ingestion.validation.time.monotonic", side_effect=[100, 100.25, 101]),
            patch("src.ingestion.validation.time.sleep") as sleep,
        ):
            result = check_launch_urls(games, timeout=2, interval=1)
        self.assertEqual(opener.open.call_count, 2)
        for request in opener.open.call_args_list:
            self.assertEqual(request.args[0].method, "HEAD")
            self.assertEqual(request.kwargs["timeout"], 2)
        self.assertIsNone(factory.call_args.args[0].redirect_request(None, None, 301, "", {}, ""))
        sleep.assert_called_once_with(0.75)
        self.assertEqual(result[0]["game_ids"], ["probe-0", "probe-1"])
        self.assertEqual(result[0]["status"], 200)
        self.assertIn("timeout", result[1]["error"])
