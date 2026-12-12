import unittest

from src.taxonomy.refinement import Evidence, VARIANTS, calibrate, compare, fuse_fields
from src.taxonomy.scoring import Match


class RefinementTests(unittest.TestCase):
    def test_calibration_uses_development_and_preserves_the_frozen_threshold(self):
        tags = {"resources", "rare"}
        evidence = {
            "a": {"resources": Evidence(.4, ())},
            "b": {"resources": Evidence(.45, ())},
            "c": {"resources": Evidence(.2, ())},
            "d": {"resources": Evidence(.25, ())},
            "holdout": {"resources": Evidence(.9, ())},
        }
        gold = {"a": ["resources"], "b": ["resources", "rare"], "c": [], "d": []}
        settings = {"old_threshold": .5, "grid": [.25, .4, .5],
                    "min_dev_positives": 2, "min_dev_negatives": 2}
        scores = dict.fromkeys(VARIANTS, evidence)
        thresholds = calibrate(scores, gold, tags, settings)
        self.assertEqual(thresholds["stage3"], {"shared": .5, "per_tag": {}})
        self.assertEqual(thresholds["global_dev"]["shared"], .4)
        self.assertEqual(thresholds["per_tag_dev"]["per_tag"], {"resources": .4})
        evidence["holdout"]["resources"] = Evidence(.1, ())
        self.assertEqual(calibrate(scores, gold, tags, settings), thresholds)
        audit = compare(evidence, gold, tags, .4, {})
        self.assertEqual((audit["micro"]["tp"], audit["micro"]["fn"]), (2, 1))

    def test_fusion_keeps_separate_sources_and_records_a_matching_lexical_rule(self):
        def match(field, text, score):
            return Match(score, field, text, "пример", False, .5, .5, .1, "исключение")

        rules = {"tags": {"resources": {"lexical": ["ограниченный запас"]}},
                 "lexical_bonus": .16, "lexical_penalty": .12,
                 "field_confirmation_floor": .35, "field_confirmation_weight": .14}
        by_field = {
            "description": {"game": {"resources": match("description", "Мало материалов.", .36)}},
            "how_to_play": {"game": {"resources": match("how_to_play", "Поделите ограниченный запас воды.", .39)}},
        }
        names = [{"id": "resources"}]
        bare = fuse_fields(by_field, names, rules)["game"]["resources"]
        lexical = fuse_fields(by_field, names, rules, lexical=True)["game"]["resources"]
        self.assertAlmostEqual(bare.score, .39 + .14 * .36)
        self.assertAlmostEqual(lexical.score, .39 + .16 + .14 * .36)
        self.assertEqual(lexical.spans[1]["positive_phrases"], ["ограниченный запас"])
        self.assertEqual([span["field"] for span in lexical.spans], ["description", "how_to_play"])
