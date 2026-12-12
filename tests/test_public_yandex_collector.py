import unittest
from scripts.collect_public_yandex import parse_card, listing_links, public_url

class PublicCollectorTests(unittest.TestCase):
    def test_card(self):
        html='<script type="application/ld+json">{"@type":"VideoGame","name":"Example","description":"Move tiles","genre":["Puzzle"],"url":"https://yandex.ru/games/app/123"}</script>'
        row,ev=parse_card(html,"https://yandex.ru/games/app/123","2026-12-12T00:00:00Z")
        self.assertEqual(row["game_id"],"123")
        self.assertEqual(row["genres"],["puzzles"])
        self.assertIsNone(row["how_to_play"])
        self.assertEqual(ev["genre_basis"],"card_jsonld")
    def test_missing_and_wrong_id(self):
        self.assertIsNone(parse_card("<html>challenge</html>","https://yandex.ru/games/app/123","now"))
        self.assertIsNone(parse_card('<script type="application/ld+json">{"@type":"VideoGame","name":"X","description":"Y","genre":"Puzzle","url":"https://yandex.ru/games/app/999"}</script>',"https://yandex.ru/games/app/123","now"))
    def test_listing(self):
        result=listing_links('<a href="/games/app/my-game-123?x=1">ok</a><a href="https://other.invalid/games/app/5">no</a>',"https://yandex.ru/games/category/puzzles")
        self.assertEqual(result,{"123":"https://yandex.ru/games/app/my-game-123"})
        with self.assertRaises(ValueError): public_url("http://yandex.ru/games/app/1")
if __name__=="__main__": unittest.main()
