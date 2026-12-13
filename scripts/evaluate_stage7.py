"""Freeze, fit and evaluate Stage 7 on a new, family-grouped Yandex benchmark."""

import argparse
from dataclasses import replace
from pathlib import Path
from statistics import mean
from time import perf_counter_ns
from types import SimpleNamespace

import numpy as np

from scripts.evaluate_carousels import flatten, save_csv
from scripts.stage7_protocol import (
    CARD_BUDGET, SPLITS, annotation_template, create_json, digest, freeze, load_snapshot, locked_annotations,
    reviewer_packet, seal, split_games, verify_plan,
)
from src.api.carousel_ranking import Context, ShelfRanker
from src.recommender.carousels import CarouselRanker
from src.recommender.constrained_carousels import ConstrainedCarouselRanker
from src.recommender.engine import RecommendationEngine
from src.recommender.io import read_json
from src.recommender.metrics import CatalogMeasures
from src.taxonomy.embeddings import MiniLMEncoder
from src.taxonomy.target_adaptation import (
    apply_reviewed_terms, cosine_scores, development_predictions, evaluate_aspects, fit_aspects,
    frozen_scores, predict_aspects, vectors_from,
)
from src.taxonomy.scoring import DEFAULT_THRESHOLD


ROOT = Path(__file__).resolve().parents[1]
RANK_POLICY = {
    "M3": None,
    "M4": None,
    "M4_item_coverage": {"first": "free", "shrink_items": True},
    "M4_anchor": {"first": "anchor"},
    "M4_anchor_intent": {"first": "intent"},
    "M4_anchor_intent_percentile": {"first": "intent", "calibrate_rows": True},
}
MIN_GAIN = .01
ROW_LIMIT, ITEM_LIMIT = 6, 5
METRICS = (
    "precision_at_5", "recall_at_5", "ndcg_at_5", "success_at_5", "success_at_10",
    "intra_list_diversity", "relevant_cross_genre", "position_or_budget",
)
RESEARCH_CODE = (
    "scripts/evaluate_stage7.py", "scripts/stage7_protocol.py", "scripts/evaluate_carousels.py",
    "src/taxonomy/target_adaptation.py", "src/taxonomy/scoring.py",
    "src/api/carousel_ranking.py", "src/recommender/engine.py", "src/recommender/features.py",
    "src/recommender/metrics.py", "src/recommender/carousel_evidence.py",
    "src/recommender/carousels.py", "src/recommender/constrained_carousels.py",
    "src/recommender/carousel_definitions.json", "src/recommender/models.json",
)


def code_hashes():
    return {path: digest(ROOT / path) for path in RESEARCH_CODE}


def explicit_intent(case):
    context = case.get("context", {})
    return bool(context.get("goal") or context.get("theme"))


def ranking_metrics(measures, ranked, candidates, grades, case):
    if len(ranked) != CARD_BUDGET or len(set(ranked)) != CARD_BUDGET:
        raise ValueError("Ranking needs the same ten distinct cards for every comparison")
    values = measures.metrics(ranked, candidates, grades, case["reference_genres"], ())
    first = next((index for index, game_id in enumerate(ranked, 1) if grades[game_id] > 0), None)
    return {**values, "first_relevant_impression": first, "censored": first is None,
            "success_at_5": int(first is not None and first <= 5), "success_at_10": int(first is not None),
            "position_or_budget": first if first is not None else CARD_BUDGET}


def _row_models(engine, evidence):
    return {
        model: (ConstrainedCarouselRanker(engine, game_evidence=evidence, **options) if options
                else CarouselRanker(engine, game_evidence=evidence))
        for model, options in RANK_POLICY.items()
    }


def _product_ranking(engine, evidence):
    # ShelfRanker only requires the engine and the catalog genre vocabulary.
    modes = SimpleNamespace(engine=engine, catalog=SimpleNamespace(genres=engine.catalog_genres))
    return ShelfRanker(modes, {row["game_id"]: row for row in evidence})


def compare_rankers(snapshot, plan, split, annotations, repeats, *, models=None):
    candidates = plan["splits"][split]
    engine = RecommendationEngine(snapshot.catalog, snapshot.features)
    measures = CatalogMeasures(engine, snapshot.catalog, snapshot.features)
    rankers = _row_models(engine, snapshot.evidence)
    rankers["product_v1"] = _product_ranking(engine, snapshot.evidence)
    if models is not None:
        rankers = {name: rankers[name] for name in models}
    excluded = set(engine.game_ids) - set(candidates)
    genre_models = {}
    rows = []
    for case in plan["cases"]:
        profile, session = case.get("profile", {}), case.get("session", {})
        context = case.get("context", {})
        parsed_context = Context.model_validate(context)
        for name, ranker in rankers.items():
            trial, context_values = ranker, context
            if name != "product_v1" and parsed_context.theme in engine.catalog_genres:
                context_values = {key: value for key, value in context.items() if key != "theme" and value is not None}
                theme = parsed_context.theme
                key = name, theme, bool(context_values)
                if key not in genre_models:
                    definitions = [
                        replace(feed, filters={**feed.filters, "genres": [theme], "require_context": bool(context_values)})
                        if feed.feed_id == "today" else feed for feed in ranker.definitions
                    ]
                    genre_models[key] = type(ranker)(engine, definitions=definitions, game_evidence=snapshot.evidence,
                                                      **(RANK_POLICY[name] or {}))
                trial = genre_models[key]

            def recommendation():
                if name == "product_v1":
                    feeds = trial.rank(profile, session, excluded, parsed_context,
                                        limit_rows=ROW_LIMIT, limit_items=ITEM_LIMIT)
                    if parsed_context.theme:
                        feeds.sort(key=lambda row: row["feed_id"] != "today")
                elif name == "M3":
                    feeds = trial._rank(profile, session, excluded, context_values, None, ROW_LIMIT, ITEM_LIMIT,
                                         independent=True, personalize_rows=False)
                else:
                    feeds = trial.rank(profile, session, excluded, context_values, limit_rows=ROW_LIMIT, limit_items=ITEM_LIMIT)
                cards, origins, fallback = flatten(feeds, candidates)
                return feeds, cards, origins, fallback

            feeds, ranking, sources, fallback = recommendation()
            timings = []
            for _ in range(repeats):
                start = perf_counter_ns()
                recommendation()
                timings.append((perf_counter_ns() - start) / 1e6)
            if annotations is None:
                # ILD depends on features alone. Relevance fields require actual judgments.
                diagnostic = measures.metrics(ranking, candidates, {}, case["reference_genres"], ())
                metrics = {"intra_list_diversity": diagnostic["intra_list_diversity"]}
            else:
                metrics = ranking_metrics(measures, ranking, candidates, annotations[case["id"]], case)
            rows.append({"model": name, "case": case["id"], "profile_id": case["profile_id"],
                         "explicit_intent": explicit_intent(case), "first_feed": feeds[0]["feed_id"] if feeds else None,
                         "first_row_rule": feeds[0].get("diagnostics", {}).get("first_row_rule") if feeds else None,
                         "top_10": ranking, "source_feeds": sources, "catalog_fallback_cards": fallback,
                         "latency_p50_ms": float(np.percentile(timings, 50)),
                         "latency_p95_ms": float(np.percentile(timings, 95)), **metrics})
    summary = {}
    for name in rankers:
        matches = [row for row in rows if row["model"] == name]
        summary[name] = {key: _rank_summary(selected, len(candidates)) for key, selected in {
            "all": matches,
            "ordinary": [row for row in matches if not row["explicit_intent"]],
            "intent": [row for row in matches if row["explicit_intent"]],
        }.items() if selected}
    return {"summary": summary, "cases": rows, "candidate_count": len(candidates)}


def _rank_summary(rows, candidates):
    metrics = {}
    for key in (*METRICS, "latency_p50_ms", "latency_p95_ms"):
        if key in rows[0]:
            values = [row[key] for row in rows if row[key] is not None]
            metrics[key] = mean(values) if values else None
    return {**metrics, "catalog_coverage": len({game for row in rows for game in row["top_10"]}) / candidates,
            "censored_cases": sum(row["censored"] for row in rows) if "censored" in rows[0] else None,
            "case_count": len(rows)}


def ranking_gate(summary, candidate):
    # Pre-registered protections for both common relevance and a deliberate goal switch.
    current = summary[candidate]
    if not {"all", "ordinary", "intent"} <= current.keys() or candidate == "product_v1":
        return False
    primary = max(summary[name]["all"]["ndcg_at_5"] for name in ("product_v1", "M3"))
    return (
        current["all"]["ndcg_at_5"] >= primary + MIN_GAIN - 1e-12
        and current["ordinary"]["precision_at_5"] + 1e-12 >= summary["M3"]["ordinary"]["precision_at_5"]
        and current["intent"]["ndcg_at_5"] + 1e-12 >= summary["product_v1"]["intent"]["ndcg_at_5"]
        and current["all"]["success_at_10"] + 1e-12 >= summary["product_v1"]["all"]["success_at_10"]
    )


def aspect_predictions(snapshot, plan, split, labels, taxonomy, patch, cache, fit=None):
    ids = plan["splits"][split]
    catalog = [game for game in snapshot.catalog if game["game_id"] in labels]
    features = [row for row in snapshot.features if row["game_id"] in labels]
    start = perf_counter_ns()
    reference = frozen_scores(features, plan["tags"])
    reference_ms = (perf_counter_ns() - start) / 1e6
    encoder = MiniLMEncoder(cache, offline=True)

    def score(current):
        begin = perf_counter_ns()
        scores = cosine_scores(catalog, current, plan["tags"], encoder)
        return scores, (perf_counter_ns() - begin) / 1e6

    def global_cutoff(scores):
        return {key: {tag: value for tag, value in row.items() if value >= DEFAULT_THRESHOLD}
                for key, row in scores.items()}

    base, base_ms = score(taxonomy)
    source, source_ms = base, base_ms
    predictions = {"frozen_snapshot": reference, "cosine_frozen_definitions": global_cutoff(base)}
    timings = {"frozen_snapshot": reference_ms, "cosine_frozen_definitions": base_ms}
    if patch:
        source, source_ms = score(apply_reviewed_terms(taxonomy, patch))
        predictions["cosine_expanded_definitions"] = global_cutoff(source)
        timings["cosine_expanded_definitions"] = source_ms
    vectors = vectors_from(features)
    start = perf_counter_ns()
    if fit is None:
        cross_predictions, support = development_predictions(labels, source, vectors, plan["families"], plan["tags"])
        state = fit_aspects(labels, source, vectors, plan["families"], plan["tags"])
        available = {"calibrated_cosine": bool(state["thresholds"] and support["threshold_folds"] >= 2),
                     "minilm_ovr": bool(state["heads"] and support["linear_folds"] >= 2)}
        predictions.update({model: rows for model, rows in cross_predictions.items() if available[model]})
        fit = {"state": state, "available_in_dev": available, "fold_support": support}
    else:
        computed = predict_aspects(ids, source, vectors, fit["state"], plan["tags"])
        predictions.update({model: rows for model, rows in computed.items() if fit["available_in_dev"][model]})
    adaptation_ms = (perf_counter_ns() - start) / 1e6
    report = {}
    for model, rows in predictions.items():
        report[model] = evaluate_aspects(labels, rows, plan["tags"])
        report[model]["batch_latency_ms"] = timings.get(model, source_ms + adaptation_ms)
    return report, fit, predictions


def ranking_with_aspects(snapshot, plan, split, labels, taxonomy, predictions, repeats):
    """Keep feedback frozen and compare predicted aspect presence on the same candidates."""
    tags = set(plan["tags"])
    groups = {tag["id"]: tag["group"] for tag in taxonomy["tags"] if tag["id"] in tags}
    titles = {tag["id"]: tag["label"] for tag in taxonomy["tags"] if tag["id"] in tags}
    result = {}
    for model, aspects in predictions.items():
        features, evidence = [], []
        for row in snapshot.features:
            game = row["game_id"]
            if game not in aspects:
                features.append(row)
                continue
            present = dict.fromkeys(aspects[game], 1.0)
            scores = {key: value for key, value in row["scores"].items() if key not in tags}
            grouped = {group: {key: value for key, value in members.items() if key not in tags}
                       for group, members in row.get("scores_by_group", {}).items()}
            for tag in present:
                grouped.setdefault(groups[tag], {})[tag] = 1.0
            features.append({**row, "scores": {**scores, **present}, "scores_by_group": grouped,
                             "tag_titles": {**row.get("tag_titles", {}), **titles},
                             "unknowns": sorted((set(row.get("unknowns") or ()) | tags) - present.keys())})
        for row in snapshot.evidence:
            if row["game_id"] in aspects:
                # The ablation uses predicted presence for the evaluated aspects.
                row = {**row, "aspects": [item for item in row.get("aspects", ()) if item["tag_id"] not in tags]}
            evidence.append(row)
        trial = replace(snapshot, features=features, evidence=evidence)
        run = compare_rankers(trial, plan, split, labels, repeats, models=("M4",))
        result[model] = run
    return result


def classification_gate(summary, candidate):
    if candidate == "frozen_snapshot":
        return False
    base, trial = summary["frozen_snapshot"], summary[candidate]
    return (trial["micro_f1"] >= base["micro_f1"] + MIN_GAIN - 1e-12
            and trial["macro_f1"] is not None and base["macro_f1"] is not None
            and trial["macro_f1"] + 1e-12 >= base["macro_f1"])


def write_report(output, report):
    output.mkdir(parents=True, exist_ok=True)
    create_json(output / "metrics.json", report)
    rows = report["ranking"]["cases"]
    save_csv(output / "ranking.csv", [{key: value for key, value in row.items() if not isinstance(value, list)}
                                      for row in rows])
    aspects = [{"model": model, "aspect_id": tag, **values}
               for model, metrics in report["classification"].items() for tag, values in metrics["per_tag"].items()]
    save_csv(output / "classification.csv", aspects)
    adaptation = [{"classifier": model, **run["summary"]["M4"]["all"]}
                  for model, run in report["ranking_aspect_ablation"].items()]
    save_csv(output / "ranking_aspect_ablation.csv", adaptation)


def study_run(args):
    split = "development" if args.command == "fit" else "holdout"
    fingerprint = {"seal_sha256": digest(args.seal), "plan_sha256": digest(args.plan), "code": code_hashes(),
                   "taxonomy_patch_sha256": digest(args.taxonomy_patch) if args.taxonomy_patch else None}
    decision = read_json(args.decision) if split == "holdout" else None
    if split == "holdout" and (decision["fingerprint"] != fingerprint or decision["selected_on"] != "development"):
        raise ValueError("Holdout needs the development decision for these exact inputs and code")
    plan, annotations = locked_annotations(args.plan, args.seal, args.annotations, split)
    taxonomy = read_json(args.taxonomy)
    patch = read_json(args.taxonomy_patch) if args.taxonomy_patch else None
    selected_ids = (*plan["splits"]["feedback"], *plan["splits"][split])
    snapshot = load_snapshot(args.snapshot, fixture=args.fixture, split_only=selected_ids)
    verify_plan(plan, snapshot, taxonomy)
    ranking = compare_rankers(snapshot, plan, split, annotations["ranking"], args.latency_repeats)
    classification, fit, aspects = aspect_predictions(snapshot, plan, split, annotations["aspects"], taxonomy, patch,
                                                      args.cache, decision["fit"] if decision else None)
    transferred = ranking_with_aspects(snapshot, plan, split, annotations["ranking"], taxonomy,
                                      aspects, args.latency_repeats)
    if decision is None:
        rank_choices = [name for name in RANK_POLICY if ranking_gate(ranking["summary"], name)]
        choices = [name for name in classification if classification_gate(classification, name)]
        decision = {
            "selected_on": "development", "fingerprint": fingerprint, "fit": fit,
            "ranker": max(rank_choices, key=lambda key: ranking["summary"][key]["all"]["ndcg_at_5"],
                          default="product_v1"),
            "classifier": max(choices, key=lambda key: classification[key]["micro_f1"], default="frozen_snapshot"),
        }
        create_json(args.decision, decision)

    passed_ranking = split == "holdout" and ranking_gate(ranking["summary"], decision["ranker"])
    passed_classification = split == "holdout" and classification_gate(classification, decision["classifier"])
    write_report(args.output, {"evaluation": "fixture" if snapshot.synthetic else "human_blinded_target",
                              "split": split, "snapshot_id": snapshot.snapshot_id, "inputs": fingerprint,
                              "ranking": ranking, "classification": classification, "ranking_aspect_ablation": transferred,
                              "development_selection": {"ranking": decision["ranker"],
                                                        "classification": decision["classifier"]},
                              "fit_support": fit["fold_support"], "card_budget": CARD_BUDGET,
                              "ranking_eligible_for_review": bool(passed_ranking and not snapshot.synthetic),
                              "classification_eligible_for_review": bool(passed_classification and not snapshot.synthetic)})


def unlabelled_probe(args):
    plan = read_json(args.plan)
    split = "development"
    ids = set(plan["splits"][split])
    snapshot = load_snapshot(args.snapshot, fixture=args.fixture, split_only=ids | set(plan["splits"]["feedback"]))
    taxonomy = read_json(args.taxonomy)
    verify_plan(plan, snapshot, taxonomy)
    rankings = compare_rankers(snapshot, plan, split, None, args.latency_repeats)
    catalog = [game for game in snapshot.catalog if game["game_id"] in ids]
    features = [row for row in snapshot.features if row["game_id"] in ids]
    stored = frozen_scores(features, plan["tags"])
    encoder = MiniLMEncoder(args.cache, offline=True)
    start = perf_counter_ns()
    scored = cosine_scores(catalog, taxonomy, plan["tags"], encoder)
    elapsed = (perf_counter_ns() - start) / 1e6
    expanded = None
    if args.taxonomy_patch:
        expanded = cosine_scores(catalog, apply_reviewed_terms(taxonomy, read_json(args.taxonomy_patch)),
                                 plan["tags"], encoder)
    counts = {
        tag: {"snapshot_positive": sum(tag in row for row in stored.values()),
              "frozen_cosine_positive": sum(row.get(tag, -1) >= DEFAULT_THRESHOLD for row in scored.values()),
              **({"expanded_cosine_positive": sum(row.get(tag, -1) >= DEFAULT_THRESHOLD for row in expanded.values())}
                 if expanded is not None else {})}
        for tag in plan["tags"]
    }
    create_json(args.output, {"evaluation": "unlabelled_development_probe", "fixture": snapshot.synthetic,
                              "snapshot_id": snapshot.snapshot_id, "plan_sha256": digest(args.plan),
                              "ranking_summary": rankings["summary"],
                              "first_rows": [{key: value for key, value in row.items()
                                              if key in ("model", "case", "first_feed", "first_row_rule")}
                                             for row in rankings["cases"]],
                              "development_games": len(ids), "ranking_latency_repeats": args.latency_repeats,
                              "frozen_cosine_batch_ms": elapsed, "aspect_positive_counts": counts,
                              "taxonomy_patch_sha256": digest(args.taxonomy_patch) if args.taxonomy_patch else None})


def write_reviewer_material(output, snapshot, plan, taxonomy):
    for split in SPLITS[1:]:
        for kind in ("ranking", "aspects"):
            create_json(output / f"{kind}-{split}.json", annotation_template(plan, split, kind))
        create_json(output / f"review-{split}.json", reviewer_packet(snapshot, plan, split, taxonomy))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("split", "freeze", "packet", "probe", "fit", "holdout"):
        command = commands.add_parser(name)
        command.add_argument("--snapshot", type=Path, required=True)
        command.add_argument("--fixture", action="store_true", help="explicit synthetic-only evaluation")
        command.add_argument("--output", type=Path, required=True)
        if name in ("split", "freeze"):
            command.add_argument("--families", type=Path, required=True)
            command.add_argument("--seed", default="stage7-yandex-v1")
        if name == "freeze":
            command.add_argument("--cases", type=Path, required=True)
            command.add_argument("--tags", type=Path, required=True)
        if name != "split":
            command.add_argument("--taxonomy", type=Path, default=ROOT / "data/fixtures/taxonomy_induction/taxonomy.json")
        if name in ("packet", "probe", "fit", "holdout"):
            command.add_argument("--plan", type=Path, required=True)
        if name in ("probe", "fit", "holdout"):
            command.add_argument("--cache", type=Path, default=Path(".cache/stage7/minilm.sqlite"))
            command.add_argument("--taxonomy-patch", type=Path)
            command.add_argument("--latency-repeats", type=int, default=10)
        if name in ("fit", "holdout"):
            for key in ("seal", "annotations", "decision"):
                command.add_argument(f"--{key}", type=Path, required=True)
    command = commands.add_parser("seal")
    for key in ("plan", "annotations", "output"):
        command.add_argument(f"--{key}", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "seal":
            create_json(args.output, seal(args.plan, args.annotations))
        elif args.command in ("split", "freeze"):
            snapshot = load_snapshot(args.snapshot, fixture=args.fixture)
            families = read_json(args.families)
            if args.command == "split":
                create_json(args.output, split_games(snapshot.catalog, families, args.seed))
            else:
                args.output.mkdir(parents=True, exist_ok=True)
                taxonomy = read_json(args.taxonomy)
                plan = freeze(snapshot, families, read_json(args.cases), read_json(args.tags), taxonomy, args.seed)
                create_json(args.output / "plan.json", plan)
                write_reviewer_material(args.output, snapshot, plan, taxonomy)
        elif args.command == "packet":
            snapshot, taxonomy, plan = (load_snapshot(args.snapshot, fixture=args.fixture),
                                        read_json(args.taxonomy), read_json(args.plan))
            verify_plan(plan, snapshot, taxonomy)
            write_reviewer_material(args.output, snapshot, plan, taxonomy)
        else:
            if args.latency_repeats < 1:
                raise ValueError("Latency repeats must be at least one")
            if args.command == "probe":
                unlabelled_probe(args)
            else:
                study_run(args)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
