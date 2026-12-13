import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import Mock

from scripts.collect_public_yandex import Collector, listing_links, parse_card, project_html, public_url

STAMP = "2026-12-12T00:00:00Z"
CARD = "https://yandex.ru/games/app/test-game-123"
FIXTURE = Path(__file__).resolve().parents[1] / "data/fixtures/acquisition/yandex_card_anonymized.html"


class PublicCollectorTests(unittest.TestCase):
    def test_jsonld_card(self):
        html = ('<script type="application/ld+json">{"@type":"VideoGame","name":"Example",'
                '"description":"Move tiles","genre":["Puzzle"],"url":"https://yandex.ru/games/app/123"}</script>')
        row, evidence = parse_card(html, "https://yandex.ru/games/app/123", STAMP)
        self.assertEqual(row["game_id"], "123")
        self.assertEqual(row["genres"], ["puzzles"])
        self.assertIsNone(row["how_to_play"])
        self.assertIsNone(row["cloud_saves"])
        self.assertEqual(evidence["genre_basis"], "card_jsonld")

    def test_live_schema_projection(self):
        result = project_html(FIXTURE.read_text(), CARD, STAMP)
        row = result["row"]
        self.assertEqual(row["how_to_play"], "Use the arrow keys.")
        self.assertEqual(row["genres"], ["race", "simulator"])
        self.assertEqual(row["category_ids"], ["14", "16"])
        self.assertEqual(row["source_tags"], ["44", "77"])
        self.assertEqual([tag["tag_id"] for tag in result["tags"]], ["44"])
        self.assertEqual(row["languages"], ["ru", "en"])
        self.assertIs(row["cloud_saves"], False)
        self.assertIs(row["in_app_purchases"], False)
        self.assertEqual(row["player_rating"], 4.4)
        self.assertEqual(row["player_rating_count"], 120)
        self.assertEqual(row["platform_rating"], 73)
        self.assertEqual(row["review_count"], 120)
        self.assertIsNone(row["text_review_count"])
        self.assertNotIn("EXCLUDED_", json.dumps(result))

    def test_missing_and_wrong_id(self):
        self.assertIsNone(parse_card("<html>challenge</html>", CARD, STAMP))
        other = FIXTURE.read_text().replace('"appID":123,"title"', '"appID":999,"title"')
        self.assertIsNone(parse_card(other, CARD, STAMP))
        other = FIXTURE.read_text().replace("test-game-123", "different-game-999")
        self.assertIsNone(parse_card(other, CARD, STAMP))

    def test_observed_genre_is_explicit_fallback(self):
        html = (f'<script type="application/ld+json">{{"@type":"VideoGame","name":"Example",'
                f'"description":"Move tiles","url":"{CARD}"}}</script>')
        self.assertIsNone(parse_card(html, CARD, STAMP))
        row, evidence = parse_card(html, CARD, STAMP, ("puzzles", "new"))
        self.assertEqual(row["genres"], ["puzzles"])
        self.assertEqual(evidence["genre_basis"], "observed_listing")

    def test_category_ranks_only_from_associated_item_list(self):
        category = "https://yandex.ru/games/category/puzzles"
        graph = [
            {"@type": "CollectionPage", "url": category, "mainEntity": {"@id": "#chosen-list"}},
            {"@type": "ItemList", "@id": "#other-list", "itemListElement": [
                {"position": 1, "item": {"url": "/games/app/999"}},
            ]},
            {"@type": "ItemList", "@id": "#chosen-list", "itemListElement": [
                {"position": 7, "item": {"url": CARD}},
            ]},
        ]
        html = f'<script type="application/ld+json">{json.dumps(graph)}</script><a href="/games/app/456">Unrelated</a>'
        self.assertEqual(project_html(html, category, STAMP), {
            "candidates": [{"game_id": "123", "url": CARD, "position": 7}], "next": None,
        })

    def test_listing_and_public_pagination(self):
        html = ('<a href="/games/app/my-game-123?x=1">ok</a>'
                '<a href="https://other.invalid/games/app/5">no</a>'
                '<a href="/games/all-games?page=3">next</a>')
        index = "https://yandex.ru/games/all-games?page=2"
        self.assertEqual(listing_links(html, index), {"123": "https://yandex.ru/games/app/my-game-123"})
        self.assertEqual(project_html(html, index, STAMP)["next"], "https://yandex.ru/games/all-games?page=3")
        self.assertIsNone(project_html(html, "https://yandex.ru/games/all-games", STAMP)["next"])
        for forbidden in ("http://yandex.ru/games/app/1", "https://yandex.ru/games/api/catalogue"):
            with self.assertRaises(ValueError):
                public_url(forbidden)

    def test_http_restriction_stops_subsequent_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            collector = Collector(Path(directory), 1, 2, 5, False)
            collector.opener = Mock()
            collector.opener.open.side_effect = HTTPError(CARD, 429, "rate limited", {"Retry-After": "120"}, None)
            self.assertIsNone(collector.get(CARD))
            self.assertIsNone(collector.get("https://yandex.ru/games/app/456"))
            self.assertEqual(collector.opener.open.call_count, 1)
            self.assertEqual(collector.restriction["retry_after"], "120")
            self.assertEqual(collector.restriction["status"], 429)


if __name__ == "__main__":
    unittest.main()
