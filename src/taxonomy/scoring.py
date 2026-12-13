"""Score each characteristic independently, with a supporting text span."""

from dataclasses import dataclass

import numpy as np

from .terms import TEXT_FIELDS


DEFAULT_THRESHOLD = 0.55
THRESHOLDS = tuple(value / 100 for value in range(30, 76, 5))
DEFINITION_WEIGHT = 0.4
EXCLUSION_MARGIN = 0.07


@dataclass(frozen=True)
class Match:
    score: float
    field: str
    text: str
    example: str
    exclusion_wins: bool
    definition_cosine: float
    example_cosine: float
    exclusion_cosine: float
    exclusion: str


def encode_prototypes(tags, encoder):
    return encoder.encode([
        source
        for tag in tags
        for source in [
            f"{tag['label']}. {tag['definition']}",
            *tag["positive_examples"],
            *tag["exclusions"],
        ]
    ])


def score_catalog(
    catalog, tags, encoder, *, text_fields=TEXT_FIELDS, definition_weight=DEFINITION_WEIGHT, prototypes=None,
):
    if prototypes is None:
        prototypes = encode_prototypes(tags, encoder)
    games = [
        [(field, part) for field in text_fields
         for part in encoder.chunks(game.get(field) or "")]
        for game in catalog
    ]
    all_vectors = encoder.encode([text for fields in games for _, text in fields])

    offset = 0
    results = {}
    for game, spans in zip(catalog, games, strict=True):
        game_results = {}
        results[game["game_id"]] = game_results
        if not spans:
            continue
        similarity = np.clip(all_vectors[offset:offset + len(spans)] @ prototypes.T, -1, 1)
        offset += len(spans)
        position = 0
        for tag in tags:
            examples = tag["positive_examples"]
            end_of_examples = position + 1 + len(examples)
            end_of_exclusions = end_of_examples + len(tag["exclusions"])
            example_scores = similarity[:, position + 1:end_of_examples]
            scores = (
                definition_weight * similarity[:, position]
                + (1 - definition_weight) * example_scores.max(axis=1)
            )
            exclusion_scores = similarity[:, end_of_examples:end_of_exclusions].max(axis=1)
            eligible = exclusion_scores <= scores + EXCLUSION_MARGIN
            index = int(np.where(eligible, scores, -np.inf).argmax()) if eligible.any() else int(scores.argmax())
            field, fragment = spans[index]
            example_index = int(example_scores[index].argmax())
            exclusion_index = int(similarity[index, end_of_examples:end_of_exclusions].argmax())
            game_results[tag["id"]] = Match(
                score=round(float(scores[index]), 6),
                field=field,
                text=fragment,
                example=examples[example_index],
                exclusion_wins=not bool(eligible[index]),
                definition_cosine=round(float(similarity[index, position]), 6),
                example_cosine=round(float(example_scores[index, example_index]), 6),
                exclusion_cosine=round(float(exclusion_scores[index]), 6),
                exclusion=tag["exclusions"][exclusion_index],
            )
            position = end_of_exclusions
    return results


def feature_rows(catalog, taxonomy, matches, threshold, model_version):
    for game in catalog:
        game_id = game["game_id"]
        groups = {group: {} for group in taxonomy["facets"]}
        scores, evidence, unknowns = {}, {}, []
        for tag in taxonomy["tags"]:
            tag_id = tag["id"]
            match = matches[game_id].get(tag_id)
            if match is None or match.exclusion_wins or match.score < threshold:
                unknowns.append(tag_id)
                continue
            scores[tag_id] = match.score
            groups[tag["group"]][tag_id] = match.score
            evidence[tag_id] = {"field": match.field, "text": match.text, "example": match.example}
        yield {
            "game_id": game_id,
            "synthetic": game.get("synthetic"),
            "taxonomy_version": taxonomy["version"],
            "model_version": model_version,
            "threshold": threshold,
            "scores": scores,
            "scores_by_group": groups,
            "evidence": evidence,
            "unknowns": unknowns,
        }


def validate_labels(labels, catalog, tags):
    if not isinstance(labels, dict):
        raise ValueError("Файл разметки должен содержать JSON-объект")
    tags_by_id = {tag["id"] for tag in tags}
    game_ids = {game["game_id"] for game in catalog}
    reviewed = labels.get("reviewed_tags")
    if (not isinstance(reviewed, list) or not reviewed
        or any(not isinstance(tag, str) or tag not in tags_by_id for tag in reviewed)):
        raise ValueError("reviewed_tags должен содержать известные id тегов")
    if len(set(reviewed)) != len(reviewed):
        raise ValueError("В reviewed_tags есть дубли")

    seen = set()
    for split in ("dev", "test"):
        rows = labels.get(split)
        if not isinstance(rows, dict) or not rows:
            raise ValueError(f"Разметка должна содержать непустой раздел {split}")
        for game_id, confirmed in rows.items():
            if game_id in seen or game_id not in game_ids:
                raise ValueError(f"{game_id}: неизвестная игра или пересечение dev и test")
            if (not isinstance(confirmed, list)
                or any(not isinstance(tag, str) or tag not in reviewed for tag in confirmed)
                or len(set(confirmed)) != len(confirmed)):
                raise ValueError(f"{game_id}: ожидался список проверенных тегов без дублей")
            seen.add(game_id)


def evaluate_split(rows, reviewed, matches, threshold):
    true_positives = 0
    false_positives, false_negatives = [], []
    for game_id, confirmed in rows.items():
        confirmed = reviewed.intersection(confirmed)
        predicted = {
            tag_id for tag_id, result in matches[game_id].items()
            if tag_id in reviewed and not result.exclusion_wins and result.score >= threshold
        }
        true_positives += len(predicted & confirmed)
        false_positives.extend((game_id, tag_id) for tag_id in sorted(predicted - confirmed))
        false_negatives.extend((game_id, tag_id) for tag_id in sorted(confirmed - predicted))

    def diagnostic(error):
        game_id, tag_id = error
        match = matches[game_id].get(tag_id)
        return match.score if match else -1.0

    fp, fn = len(false_positives), len(false_negatives)
    precision = true_positives / (true_positives + fp) if true_positives + fp else 0.0
    recall = true_positives / (true_positives + fn) if true_positives + fn else 0.0
    return {
        "games": len(rows),
        "tp": true_positives,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
        "false_positives": sorted(false_positives, key=diagnostic, reverse=True),
        "false_negatives": sorted(false_negatives, key=diagnostic, reverse=True),
    }


def choose_threshold(labels, matches, fixed):
    if fixed is not None:
        return fixed
    if labels is None:
        return DEFAULT_THRESHOLD
    reviewed = set(labels["reviewed_tags"])
    return max(THRESHOLDS, key=lambda threshold: (
        evaluate_split(labels["dev"], reviewed, matches, threshold)["f1"], threshold,
    ))
