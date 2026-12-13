import gzip
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.fetch_external_research import digest, download, manifest_path, steam_viewer_sample
from scripts.sample_external_steam_reviews import clean, sentiment, ucsd_games


class ExternalResearchAcquisitionTests(unittest.TestCase):
    def test_digest_and_revision_bind_reused_download(self):
        with tempfile.TemporaryDirectory() as temporary, patch("scripts.fetch_external_research.open_https") as fetch:
            path = Path(temporary) / "sample.parquet"
            path.write_bytes(b"first revision")
            record = {"sha256": digest(path), "revision": "first"}
            manifest_path(path).write_text(json.dumps(record))
            download("https://example.test/data", path, 100, revision="first")
            with self.assertRaisesRegex(ValueError, "revision"):
                download("https://example.test/data", path, 100, revision="second")
            path.write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "checksum"):
                download("https://example.test/data", path, 100, revision="first")
            fetch.assert_not_called()

    @patch("scripts.fetch_external_research.time.sleep")
    @patch("scripts.fetch_external_research.read_json_url")
    def test_rejects_viewer_from_unpinned_revision(self, request, sleep):
        info = {"sha": "pinned", "cardData": {"license": "mit"}}
        split = {"size": {"splits": [{"config": "default", "split": "train", "num_rows": 10}]}}
        request.side_effect = [(info, 10, None), (split, 10, None), ({"rows": []}, 10, "different")]
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "sample.json"
            with self.assertRaisesRegex(ValueError, "pinned dataset revision"):
                steam_viewer_sample("publisher/dataset", output, "pinned", 2, 2, 1024)
            self.assertFalse(output.exists())

    def test_steam_review_normalization_drops_structured_author_fields(self):
        text = clean("Reach me at fake@example.test, @fixture_handle or https://example.test.")
        self.assertIn("[redacted]", text)
        for marker in ("fake@example.test", "@fixture_handle", "https://"):
            self.assertNotIn(marker, text)
        self.assertEqual(sentiment(False), "negative")
        self.assertEqual(sentiment(None), "unknown")
        self.assertEqual(sentiment(True), "positive")

        review_rows = [
            {"item_id": "123", "review": f"The controls exercise hand-eye coordination in test {n}. Fixture_author",
             "recommend": n != 0, "posted": "Posted January 10, 2016."}
            for n in range(5)
        ]
        compressed = gzip.compress(repr({"user_id": "FIXTURE_AUTHOR", "reviews": review_rows}).encode())
        response = io.BytesIO(compressed)
        response.headers = {"Content-Length": str(len(compressed))}
        args = SimpleNamespace(max_mib=1, max_games=1, per_game=3, seed="test")
        report = {"errors": []}
        with patch("scripts.sample_external_steam_reviews.open_https", return_value=response):
            ((item_id, game),) = ucsd_games(args, report, "https://example.test/reviews")
        sample = game.select(3)
        self.assertEqual(item_id, "123")
        self.assertEqual(len(sample), 3)
        self.assertEqual({row[4] for row in sample}, {"positive", "negative"})
        self.assertTrue(all(row[5] == "2016-01-10" for row in sample))
        self.assertNotIn("fixture_author", repr(sample).casefold())

    @unittest.skipUnless(importlib.util.find_spec("duckdb"), "optional DuckDB installation")
    def test_yambda_keeps_source_time_and_drops_uid_in_export(self):
        import duckdb
        from scripts.prepare_external_research import prepare_yambda

        with duckdb.connect() as database, tempfile.TemporaryDirectory() as temporary:
            raw = Path(temporary) / "yambda.parquet"
            database.sql("""
                SELECT 715883 AS uid, [330, 440] AS item_id, [290, 330] AS timestamp, [0, 1] AS is_organic
            """).write_parquet(str(raw))
            result = prepare_yambda(database, raw, 1)
            self.assertEqual(result["sampled_events"], 2)
            self.assertEqual(database.table("yambda_like_sequences").columns, [
                "sample_user_id", "item_id", "event_index", "source_timestamp", "is_organic", "event_type",
            ])
            self.assertEqual(database.table("yambda_like_sequences").order("event_index").fetchall(), [
                ("yambda:sample-user:1", "yambda:track:330", 1, 290, False, "like"),
                ("yambda:sample-user:1", "yambda:track:440", 2, 330, True, "like"),
            ])


if __name__ == "__main__":
    unittest.main()
