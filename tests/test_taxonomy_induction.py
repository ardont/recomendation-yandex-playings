import unittest

import numpy as np

from src.taxonomy.induction import apply_review, cluster_terms, cosine_matrix, validate_catalog
from src.taxonomy.scoring import choose_threshold, evaluate_split, feature_rows, score_catalog, validate_labels
from src.taxonomy.terms import extract_terms


class TaxonomyTests(unittest.TestCase):
    def test_source_aliases_and_literal_text_evidence(self):
        game = {
            "game_id": "x",
            "description": "Поверните стеклянные плитки. Соедините детали.",
            "how_to_play": "Поставьте шестерни в пазы.",
            "source_tags": ["КОРОТКИЕ СЕССИИ", "short round"],
        }
        terms = extract_terms([game], {"короткая партия": ["короткая сессия", "short round"]})
        source = [term for term in terms if "source_tags" in term["sources"]]
        self.assertEqual(len(source), 1)
        self.assertEqual(source[0]["embedding_text"], "короткая партия")
        self.assertEqual(set(source[0]["forms"]), set(game["source_tags"]))
        for term in terms:
            for evidence in term["evidence"]:
                self.assertIn(evidence["text"], game[evidence["field"]])
        self.assertTrue(any("how_to_play" in term["sources"] for term in terms))
        with self.assertRaisesRegex(ValueError, "Повторяющийся"):
            validate_catalog([game, game])

    def test_clusters_and_reviewed_parent_links(self):
        terms = [{"term": value} for value in ("деталь", "монтаж", "сад")]
        vectors = np.array([[1, 0], [.96, .28], [0, 1]])
        similarities = cosine_matrix(vectors)
        np.testing.assert_allclose(similarities, similarities.T)
        np.testing.assert_allclose(np.diag(similarities), 1.0)
        tags = [
            {"id": "actions.assembly", "group": "actions", "synonyms": []},
            {"id": "actions.manipulation", "group": "actions", "synonyms": []},
        ]
        clusters = cluster_terms(terms, similarities, vectors, tags, .28)
        self.assertEqual([cluster["terms"] for cluster in clusters], [["деталь", "монтаж"], ["сад"]])
        cluster_id = clusters[0]["id"]
        seed = {"version": "test", "facets": {"actions": "Действия"}, "tags": tags}
        review = {
            "clusters": {cluster_id: {"status": "accepted", "tag_id": "actions.assembly",
                                      "synonyms": ["монтаж"], "note": "Проверено"}},
            "parents": {"actions.assembly": "actions.manipulation"},
        }
        taxonomy = apply_review(seed, clusters, review)
        self.assertEqual(taxonomy["tags"][0]["cluster_ids"], [cluster_id])
        self.assertEqual(taxonomy["tags"][0]["parent_id"], "actions.manipulation")
        self.assertEqual(taxonomy["tags"][0]["synonyms"], ["монтаж"])
        self.assertEqual(clusters[1]["review"]["status"], "pending")
        review["parents"]["actions.manipulation"] = "actions.assembly"
        with self.assertRaisesRegex(ValueError, "цикл"):
            apply_review(seed, clusters, review)

    def test_multi_label_evidence_unknowns_and_dev_threshold(self):
        class Encoder:
            @staticmethod
            def chunks(text):
                return [text] if text else []

            @staticmethod
            def encode(texts):
                vectors = {
                    "Match. Match colors": [1, 0], "Match by color": [1, 0],
                    "Blank scene": [0, 1], "Colored tiles": [.8, .6],
                    "Sort. Sort tiles": [.8, .6], "Sort by color": [.8, .6],
                    "Empty slot": [-1, 0], "No objects": [0, 1],
                }
                return np.asarray([vectors[text] for text in texts])

        tags = [
            {"id": "match", "group": "mechanics", "label": "Match", "definition": "Match colors",
             "positive_examples": ["Match by color"], "exclusions": ["Blank scene"]},
            {"id": "sort", "group": "actions", "label": "Sort", "definition": "Sort tiles",
             "positive_examples": ["Sort by color"], "exclusions": ["Empty slot"]},
        ]
        catalog = [
            {"game_id": "x", "description": "Colored tiles", "synthetic": True},
            {"game_id": "y", "how_to_play": None},
            {"game_id": "z", "description": "No objects"},
        ]
        matches = score_catalog(catalog, tags, Encoder())
        taxonomy = {"version": "test", "facets": {"mechanics": "", "actions": ""}, "tags": tags}
        confirmed, missing, rejected = feature_rows(catalog, taxonomy, matches, .5, "test-model")
        self.assertEqual(confirmed["scores"], {"match": .8, "sort": 1.0})
        self.assertEqual(confirmed["scores_by_group"], {"mechanics": {"match": .8}, "actions": {"sort": 1.0}})
        self.assertEqual(confirmed["evidence"]["match"]["field"], "description")
        self.assertTrue(confirmed["synthetic"])
        self.assertEqual(missing["unknowns"], ["match", "sort"])
        self.assertIn("match", rejected["unknowns"])
        self.assertTrue(matches["z"]["match"].exclusion_wins)

        per_tag = evaluate_split({"x": ["match", "sort"]}, {"match"}, matches, .5)
        self.assertEqual((per_tag["tp"], per_tag["fp"], per_tag["fn"], per_tag["f1"]), (1, 0, 0, 1.0))
        labels = {"reviewed_tags": ["match"], "dev": {"x": ["match"]}, "test": {"z": ["match"]}}
        validate_labels(labels, catalog, tags)
        self.assertEqual(choose_threshold(labels, matches, None), .75)
        labels["test"] = {"z": []}
        self.assertEqual(choose_threshold(labels, matches, None), .75)
        labels["test"] = {"x": ["match"]}
        with self.assertRaisesRegex(ValueError, "пересечение"):
            validate_labels(labels, catalog, tags)
