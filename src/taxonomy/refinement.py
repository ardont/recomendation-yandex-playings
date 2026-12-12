"""Development-only calibration and experimental evidence fusion for taxonomy tags."""

from dataclasses import asdict, dataclass

from .scoring import EXCLUSION_MARGIN, score_catalog
from .terms import TEXT_FIELDS, TermNormalizer


VARIANTS = (
    "stage3", "global_dev", "per_tag_dev", "definitions", "positive_examples", "contrastive",
    "description", "instructions", "two_fields", "lexical_hybrid",
)


@dataclass(frozen=True)
class Evidence:
    score: float | None
    spans: tuple[dict, ...]


def revised_tags(tags, recipes, level):
    edited = []
    for tag in tags:
        rule = recipes.get(tag["id"], {})
        update = {"definition": rule.get("definition", tag["definition"])}
        if level in ("positive_examples", "contrastive"):
            update["positive_examples"] = [*tag["positive_examples"], *rule.get("positives", ())]
        if level == "contrastive":
            update["exclusions"] = [*tag["exclusions"], *rule.get("negatives", ())]
        edited.append({**tag, **update})
    return edited


def _wrap(matches):
    return {
        game_id: {tag_id: Evidence(None if match.exclusion_wins else match.score, (asdict(match),))
                  for tag_id, match in game.items()}
        for game_id, game in matches.items()
    }


def _rule_phrases(recipes, normalizer):
    return {
        tag_id: tuple(
            {phrase: f" {normalizer.lemmas(phrase)} " for phrase in row.get(key, ())}
            for key in ("lexical", "lexical_negative")
        )
        for tag_id, row in recipes.items()
    }


def fuse_fields(by_field, tags, settings, lexical=False):
    normalizer = TermNormalizer({}) if lexical else None
    rules = _rule_phrases(settings["tags"], normalizer) if lexical else {}
    tagged = {}
    for game_id in by_field["description"]:
        game = {}
        tagged[game_id] = game
        for tag in tags:
            tag_id = tag["id"]
            spans = []
            eligible = []
            for field in TEXT_FIELDS:
                match = by_field[field][game_id].get(tag_id)
                if match is None:
                    continue
                positive, negative = rules.get(tag_id, ({}, {}))
                normalized = f" {normalizer.lemmas(match.text)} " if lexical else ""
                positives = [name for name, pattern in positive.items() if pattern in normalized]
                negatives = [name for name, pattern in negative.items() if pattern in normalized]
                bonus = settings["lexical_bonus"] if positives else 0.0
                penalty = settings["lexical_penalty"] if negatives else 0.0
                value = round(max(-1.0, min(1.0, match.score + bonus - penalty)), 6)
                accepted = not match.exclusion_wins or (bool(positives) and
                           match.exclusion_cosine <= value + EXCLUSION_MARGIN)
                spans.append({
                    **asdict(match), "adjusted_score": value, "eligible": accepted,
                    "positive_phrases": positives, "negative_phrases": negatives,
                })
                if accepted:
                    eligible.append(value)
            if not spans:
                continue
            value = max(eligible) if eligible else None
            if len(eligible) == 2 and min(eligible) >= settings["field_confirmation_floor"]:
                value = round(min(1.0, value + settings["field_confirmation_weight"] * min(eligible)), 6)
            game[tag_id] = Evidence(value, tuple(spans))
    return tagged


def score_variants(catalog, tags, encoder, settings):
    recipes = settings["tags"]
    original = _wrap(score_catalog(catalog, tags, encoder))
    results = dict.fromkeys(("stage3", "global_dev", "per_tag_dev"), original)
    prototypes = {variant: revised_tags(tags, recipes, variant)
                  for variant in ("definitions", "positive_examples", "contrastive")}
    for variant, updated in prototypes.items():
        results[variant] = _wrap(score_catalog(catalog, updated, encoder))
    # Preserve the separate source passages through both fusion variants.
    by_field = {
        field: score_catalog(catalog, prototypes["contrastive"], encoder, text_fields=(field,))
        for field in TEXT_FIELDS
    }
    results["description"] = _wrap(by_field["description"])
    results["instructions"] = _wrap(by_field["how_to_play"])
    results["two_fields"] = fuse_fields(by_field, tags, settings)
    results["lexical_hybrid"] = fuse_fields(by_field, tags, settings, lexical=True)
    return results


def predict(scores, shared, offsets):
    return {tag_id for tag_id, evidence in scores.items()
            if evidence.score is not None and evidence.score >= offsets.get(tag_id, shared)}


def estimates(tp, fp, fn):
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": precision, "recall": recall,
            "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else 0.0}


def compare(scores, labels, tags, shared, offsets):
    tags = sorted(tags)
    by_tag = dict.fromkeys(tags)
    positive = {tag_id: 0 for tag_id in tags}
    fp, fn = [], []
    for game_id, gold in labels.items():
        truth = set(gold)
        predicted = predict(scores[game_id], shared, offsets) & by_tag.keys()
        fp.extend((game_id, tag_id) for tag_id in sorted(predicted - truth))
        fn.extend((game_id, tag_id) for tag_id in sorted(truth - predicted))
        for tag_id in truth:
            positive[tag_id] += 1
    for tag_id in tags:
        tag_fp, tag_fn = (sum(item[1] == tag_id for item in rows) for rows in (fp, fn))
        by_tag[tag_id] = {
            "positives": positive[tag_id], "negatives": len(labels) - positive[tag_id],
            **estimates(positive[tag_id] - tag_fn, tag_fp, tag_fn),
        }
    return {
        "micro": estimates(sum(positive.values()) - len(fn), len(fp), len(fn)),
        "per_tag": by_tag, "false_positives": fp, "false_negatives": fn,
    }


def calibrate(scores, development, checked, settings):
    original = settings["old_threshold"]
    result = {}
    for variant in VARIANTS:
        available = scores[variant]
        grid = settings["grid"]
        if variant == "stage3":
            shared = original
        else:
            shared = max(grid, key=lambda threshold: (
                compare(available, development, checked, threshold, {})["micro"]["f1"],
                threshold,
            ))
        per_tag = {}
        if variant == "per_tag_dev":
            shared_scores = compare(available, development, checked, shared, {})["per_tag"]
            for tag_id, metrics in shared_scores.items():
                if (metrics["positives"] < settings["min_dev_positives"]
                    or metrics["negatives"] < settings["min_dev_negatives"]):
                    continue
                shared_truth = {game_id: [tag_id] if tag_id in tags else [] for game_id, tags in development.items()}
                per_tag[tag_id] = max(grid, key=lambda threshold: (
                    compare(available, shared_truth, [tag_id], threshold, {})["micro"]["f1"],
                    -round(abs(threshold - shared), 6), threshold,
                ))
        result[variant] = {"shared": shared, "per_tag": per_tag}
    return result
