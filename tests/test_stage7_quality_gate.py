import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from scripts import evaluate_stage7
from scripts.prepare_stage7_target import group_families, select_cohort
from scripts.stage7_protocol import (
    Snapshot, annotation_template, create_json, freeze, locked_annotations, seal, split_games, yandex_app,
)
from scripts.steam_aspects import analyze_steam
from src.recommender.carousels import CarouselRanker
from src.recommender.constrained_carousels import ConstrainedCarouselRanker
from src.recommender.engine import RecommendationEngine
from src.taxonomy.induction import json_hash
from src.taxonomy.target_adaptation import (
    apply_reviewed_terms, development_predictions, evaluate_aspects, fit_aspects, predict_aspects,
)


ROOT = Path(__file__).resolve().parents[1]
TAXONOMY = json.loads((ROOT / "data/fixtures/taxonomy_induction/taxonomy.json").read_text(encoding="utf-8"))
TAG = "mechanics.matching"


def game(number, genre="puzzles", tags=("логика",)):
    return {"game_id": f"game-{number}", "title": f"Игра {number}", "description": "Сопоставьте пары фигур.",
            "genres": [genre], "source_tags": list(tags)}


def test_anchor_and_evidence_gated_goal_preserve_contract():
    catalog = [game(i) for i in range(3)] + [game(3, "race", ("реакция",))]
    engine = RecommendationEngine(catalog)
    frozen = CarouselRanker(engine)
    candidate = ConstrainedCarouselRanker(engine)
    assert frozen.rank({}, {}, [])[0]["feed_id"] == "think"
    assert candidate.rank({}, {}, [])[0]["feed_id"] == "for-you"
    assert candidate.rank({}, {}, [], {"goal": "solve"})[0]["feed_id"] == "today"
    assert candidate.rank({}, {}, ["game-2"], {"goal": "solve"})[0]["feed_id"] == "for-you"
    assert candidate.rank({}, {}, [], {"mood": "dynamic"})[0]["feed_id"] == "for-you"
    assert candidate.rank({}, {}, [], {"goal": "solve", "time_minutes": 5})[0]["feed_id"] == "for-you"
    assert candidate.rank_feed("think", {}, {}, []) == frozen.rank_feed("think", {}, {}, [])
    for row in ConstrainedCarouselRanker(engine, calibrate_rows=True).rank({}, {}, []):
        parts = row["diagnostics"]["contributions"]
        assert row["score"] == pytest.approx(sum(part["value"] for part in parts))
        assert "common_candidate_quality" in {part["block"] for part in parts}


def test_item_shrinkage_uses_numeric_support_within_feed():
    ranker = ConstrainedCarouselRanker(RecommendationEngine([game(0)]), shrink_items=True)
    high = {"game_id": "high", "score": .9, "_index": 0, "diagnostics": {"active_weight": .2},
            "contributions": [{"block": "theme", "value": .9, "label": "Тема", "feature": None}]}
    complete = {**high, "game_id": "complete", "score": .75, "_index": 1,
                "diagnostics": {"active_weight": .8},
                "contributions": [{**high["contributions"][0], "value": .75}]}
    adjusted = ranker._apply_strategy(None, None, [high, complete])
    assert [row["game_id"] for row in adjusted] == ["complete", "high"]
    assert adjusted[-1]["contributions"][-1]["value"] == pytest.approx(-.3375)
    assert adjusted[-1]["score"] == pytest.approx(sum(part["value"] for part in adjusted[-1]["contributions"]))


def test_family_selection_removes_all_variants_of_previously_seen_games():
    catalog = [game(i) for i in range(8)]
    for i, row in enumerate(catalog):
        row["title"] = "Башня 2" if i < 2 else "Пять " + chr(ord("а") + i)
        row["description"] = ""
    catalog[1]["title"] = "Башня 3"
    groups = group_families(catalog)
    assert groups["game-0"] == groups["game-1"]
    cohort, report = select_cohort(catalog, groups, {"game-0"}, 4, "test")
    assert len(cohort) == 4 and report["excluded_families"] == 1
    assert not cohort.keys() & {"game-0", "game-1"}


@pytest.fixture
def protocol(tmp_path):
    catalog = [game(i) for i in range(60)]
    families = {row["game_id"]: f"family-{i // 3}" for i, row in enumerate(catalog)}
    splits = split_games(catalog, families, "test")
    cases = [{"id": name, "profile_id": name, "intent": "Сопоставить предметы.", "reference_genres": ["puzzles"],
              "profile": {"likes": splits["feedback"][:1]}, "context": {"goal": "solve"} if name == "session" else {}}
             for name in ("cold", "puzzles", "session")]
    snapshot = Snapshot("manifest-hash", "fixture", True, catalog, [], [], json_hash(TAXONOMY))
    plan = freeze(snapshot, families, cases, [TAG], TAXONOMY, "test")
    plan_path = tmp_path / "plan.json"
    create_json(plan_path, plan)
    annotations = tmp_path / "labels"
    for split in ("development", "holdout"):
        ranking = annotation_template(plan, split, "ranking")
        for case in ranking["labels"].values():
            case.update({game_id: i % 2 for i, game_id in enumerate(case)})
        aspects = annotation_template(plan, split, "aspects")
        for i, values in enumerate(aspects["labels"].values()):
            values[TAG] = i % 2
        create_json(annotations / f"ranking-{split}.json", ranking)
        create_json(annotations / f"aspects-{split}.json", aspects)
    receipt = tmp_path / "seal.json"
    create_json(receipt, seal(plan_path, annotations))
    return snapshot, plan, plan_path, annotations, receipt


def test_protocol_canonical_urls_family_lock_and_foreign_labels(protocol):
    _, plan, plan_path, annotations, receipt = protocol
    families = plan["families"]
    groups = [{families[game] for game in games} for games in plan["splits"].values()]
    assert all(not left & right for left, right in zip(groups, groups[1:] + groups[:1], strict=True))
    assert yandex_app("https://yandex.ru/games/app/a-slug-354517?foo=bar") == "354517"
    assert yandex_app("https://yandex.com/games/app/354517") == "354517"
    assert yandex_app("https://unrelated.example/games/app/354517") is None
    holdout = annotations / "ranking-holdout.json"
    holdout.rename(annotations / "hidden.json")
    parsed, _ = locked_annotations(plan_path, receipt, annotations, "development")
    assert parsed == plan
    saved = annotations / "hidden.json"
    saved.rename(holdout)
    holdout.write_text(holdout.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Locked labels changed"):
        locked_annotations(plan_path, receipt, annotations, "holdout")


def test_development_selection_precedes_holdout_and_fixture_cannot_promote(protocol, tmp_path, monkeypatch):
    snapshot, plan, plan_path, annotations, receipt = protocol
    inspected = []

    def snapshot_subset(path, *, fixture, split_only):
        inspected.append(set(split_only))
        return Snapshot(snapshot.manifest_hash, snapshot.snapshot_id, fixture,
                        [row for row in snapshot.catalog if row["game_id"] in split_only],
                        [], [], snapshot.taxonomy_hash)

    def fake_aspect_scores(catalog, taxonomy, tags, encoder):
        return {row["game_id"]: {TAG: .82 if i % 2 else .21} for i, row in enumerate(catalog)}

    monkeypatch.setattr(evaluate_stage7, "load_snapshot", snapshot_subset)
    monkeypatch.setattr(evaluate_stage7, "MiniLMEncoder", lambda cache, offline: None)
    monkeypatch.setattr(evaluate_stage7, "cosine_scores", fake_aspect_scores)
    options = dict(snapshot=tmp_path, plan=plan_path, seal=receipt, annotations=annotations,
                   taxonomy=ROOT / "data/fixtures/taxonomy_induction/taxonomy.json", taxonomy_patch=None,
                   decision=tmp_path / "decision.json", fixture=True, cache=tmp_path, latency_repeats=1)
    with pytest.raises(FileNotFoundError):
        evaluate_stage7.study_run(SimpleNamespace(**options, command="holdout", output=tmp_path / "holdout"))
    assert not inspected
    evaluate_stage7.study_run(SimpleNamespace(**options, command="fit", output=tmp_path / "development"))
    assert not (inspected[0] & set(plan["splits"]["holdout"]))
    evaluate_stage7.study_run(SimpleNamespace(**options, command="holdout", output=tmp_path / "holdout"))
    result = json.loads((tmp_path / "holdout/metrics.json").read_text(encoding="utf-8"))
    assert not (inspected[1] & set(plan["splits"]["development"]))
    assert result["ranking"]["candidate_count"] == len(plan["splits"]["holdout"])
    assert result["evaluation"] == "fixture"
    assert not result["ranking_eligible_for_review"] and not result["classification_eligible_for_review"]
    assert {row["model"] for row in result["ranking"]["cases"]} == {"product_v1", *evaluate_stage7.RANK_POLICY}


def test_individual_cuts_and_frozen_embedding_heads_use_family_validation():
    families = {str(i): f"g{i // 4}" for i in range(32)}
    labels = {game_id: {TAG: int(game_id) % 2} for game_id in families}
    scores = {game_id: {TAG: .49 if row[TAG] else .25} for game_id, row in labels.items()}
    vectors = {game_id: np.array([2 * row[TAG] - 1., 0.]) for game_id, row in labels.items()}
    state = fit_aspects(labels, scores, vectors, families, [TAG])
    assert state["thresholds"][TAG] == .45
    assert len(state["heads"][TAG]["coef"]) == 2
    fold_predictions, support = development_predictions(labels, scores, vectors, families, [TAG])
    assert support == {"threshold_folds": 3, "linear_folds": 3}
    assert evaluate_aspects(labels, fold_predictions["minilm_ovr"], [TAG])["micro_f1"] == 1
    heldout = predict_aspects(["new"], {"new": {TAG: .33}}, {"new": np.array([1., 0.])}, state, [TAG])
    assert TAG in heldout["minilm_ovr"]["new"] and not heldout["calibrated_cosine"]["new"]
    unclear = evaluate_aspects({"new": {TAG: None}, "seen": {TAG: 1}},
                               {"new": {TAG: 1}, "seen": {TAG: 1}}, [TAG])
    assert unclear["judged_pairs"] == 1 and unclear["per_tag"][TAG]["fp"] == 0


def test_steam_uses_text_for_weak_aspects_and_withholds_raw_reviews():
    vocab = {TAG: ["matching pairs"], "actions.driving": ["driving"]}
    metadata = [{"item_id": str(i), "tags": ["Matching Pairs"]} for i in (1, 2, 3)]
    reviews = [{"item_id": "steam:4", "text": text, "overall_sentiment": "negative", "author": "private"}
               for text in ("I like driving here", "driving is smooth", "driving is smooth", "no driving in the menu")]
    reviews.extend([{"item_id": "steam:5", "text": "No driving at all"},
                    {"item_id": "steam:5", "text": "No driving allowed"}])
    bundles = [{"bundle_id": i, "items": [{"item_id": "1"}, {"item_id": "4"}]} for i in (20, 21, 22)]
    output = analyze_steam(metadata, reviews, bundles, vocab)
    assert output["weak_labels"] == [{"item_id": "steam:4", "aspect_id": "actions.driving", "distinct_mentions": 2}]
    assert output["bundle_cooccurrence"] == [{"aspects": ("actions.driving", TAG), "bundles": 3}]
    assert output["term_support"][0]["games"] == 3
    assert "private" not in repr(output)
    assert "driving is smooth" not in repr(output)
    updated = apply_reviewed_terms(TAXONOMY, {"base_sha256": json_hash(TAXONOMY),
                                   "sources": ["source:revision"], "edits": {TAG: {"synonyms": ["matching pairs"]}}})
    before = next(row for row in TAXONOMY["tags"] if row["id"] == TAG)
    after = next(row for row in updated["tags"] if row["id"] == TAG)
    assert "matching pairs" not in before["synonyms"]
    assert after["positive_examples"][-1].endswith("matching pairs.")
