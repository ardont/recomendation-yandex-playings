"""Content-only baselines and development-only adaptation of frozen MiniLM."""

from copy import deepcopy
from math import isfinite

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold

from .induction import json_hash, validate_seed
from .scoring import DEFAULT_THRESHOLD, THRESHOLDS, score_catalog


MIN_PER_CLASS = 5


def apply_reviewed_terms(taxonomy, patch):
    """Apply reviewed lexical changes on existing aspect IDs."""
    if not patch:
        return taxonomy
    if patch.get("base_sha256") != json_hash(taxonomy) or not patch.get("sources") or not patch.get("edits"):
        raise ValueError("A taxonomy edit must name the exact base and its source receipts")
    if any(not isinstance(value, str) or not value.strip() for value in patch["sources"]):
        raise ValueError("Use source receipt references for the reviewed edits")
    result = deepcopy(taxonomy)
    tags = {tag["id"]: tag for tag in result["tags"]}
    for tag_id, change in patch["edits"].items():
        if tag_id not in tags or set(change) - {"definition", "synonyms", "positive_examples"}:
            raise ValueError(f"{tag_id}: expected reviewed edits to an existing aspect")
        tag = tags[tag_id]
        if "definition" in change:
            tag["definition"] = change["definition"]
        for field in ("synonyms", "positive_examples"):
            added = change.get(field, [])
            if not isinstance(added, list) or any(not isinstance(value, str) or not value.strip() for value in added):
                raise ValueError(f"{tag_id}: expected a list of reviewed phrases")
            tag[field] = list(dict.fromkeys([*tag.get(field, ()), *added]))
        for synonym in change.get("synonyms", ()):
            example = f"{tag['label']}. {synonym}."
            if example not in tag["positive_examples"]:
                tag["positive_examples"].append(example)
    validate_seed(result)
    return result


def cosine_scores(catalog, taxonomy, tags, encoder):
    relevant = [tag for tag in taxonomy["tags"] if tag["id"] in tags]
    matches = score_catalog(catalog, relevant, encoder)
    return {game_id: {tag: match.score for tag, match in row.items() if not match.exclusion_wins}
            for game_id, row in matches.items()}


def _present(value):
    return isinstance(value, (float, int)) and type(value) is not bool and isfinite(value)


def frozen_scores(features, tags):
    return {
        row["game_id"]: {tag: score for tag, score in (row.get("scores") or {}).items()
                         if tag in tags and tag not in (row.get("unknowns") or ())
                         and _present(score) and score > 0}
        for row in features
    }


def vectors_from(features):
    vectors = {}
    for row in features:
        if row.get("semantic_embedding") is None:
            continue
        vector = np.asarray(row["semantic_embedding"], dtype=float)
        if vector.ndim != 1 or not np.isfinite(vector).all():
            raise ValueError("Expected finite one-dimensional MiniLM embeddings")
        norm = np.linalg.norm(vector)
        if norm:
            vectors[row["game_id"]] = vector / norm
    return vectors


def counts_metrics(tp, fp, fn):
    return {"precision": tp / (tp + fp) if tp + fp else 0.0,
            "recall": tp / (tp + fn) if tp + fn else 0.0,
            "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else 0.0,
            "tp": tp, "fp": fp, "fn": fn}


def _sufficient(ids, labels, families, tag):
    by_label = {value: [game_id for game_id in ids if labels[game_id][tag] == value] for value in (0, 1)}
    return all(len(rows) >= MIN_PER_CLASS and len({families[game_id] for game_id in rows}) >= 2
               for rows in by_label.values())


def _threshold(ids, labels, scores, tag):
    def quality(cutoff):
        truth = [labels[game_id][tag] for game_id in ids]
        guesses = [scores[game_id].get(tag, -1) >= cutoff for game_id in ids]
        tp = sum(target == pick == 1 for target, pick in zip(truth, guesses, strict=True))
        fp = sum(target == 0 and pick for target, pick in zip(truth, guesses, strict=True))
        fn = sum(target == 1 and not pick for target, pick in zip(truth, guesses, strict=True))
        return counts_metrics(tp, fp, fn)["f1"], -abs(cutoff - DEFAULT_THRESHOLD)

    return max(THRESHOLDS, key=quality)


def fit_aspects(labels, scores, vectors, families, tags):
    """Fit scalar cuts and small binary heads on the supplied development subset."""
    thresholds, heads = {}, {}
    for tag in tags:
        judged = [game_id for game_id, row in labels.items() if row[tag] is not None]
        scored = [game_id for game_id in judged if scores[game_id]]
        if _sufficient(scored, labels, families, tag):
            thresholds[tag] = _threshold(scored, labels, scores, tag)
        embedded = [game_id for game_id in judged if game_id in vectors]
        if _sufficient(embedded, labels, families, tag):
            model = LogisticRegression(class_weight="balanced", max_iter=500, random_state=0)
            model.fit([vectors[game_id] for game_id in embedded], [labels[game_id][tag] for game_id in embedded])
            heads[tag] = {"coef": model.coef_[0].tolist(), "intercept": float(model.intercept_[0]),
                          "examples": len(embedded)}
    return {"thresholds": thresholds, "heads": heads}


def predict_aspects(ids, scores, vectors, state, tags):
    result = {"calibrated_cosine": {}, "minilm_ovr": {}}
    for game_id in ids:
        cosine = {tag: score for tag, score in scores[game_id].items()
                  if score >= state["thresholds"].get(tag, DEFAULT_THRESHOLD)}
        learned = dict(cosine)
        for tag, head in state["heads"].items():
            if tag not in tags or game_id not in vectors:
                continue
            margin = float(vectors[game_id] @ head["coef"] + head["intercept"])
            learned.pop(tag, None)
            if margin >= 0:
                learned[tag] = 1.0
        result["calibrated_cosine"][game_id] = cosine
        result["minilm_ovr"][game_id] = learned
    return result


def development_predictions(labels, scores, vectors, families, tags):
    """Issue development predictions from family-held-out folds before selecting a classifier."""
    predictions = {"calibrated_cosine": {}, "minilm_ovr": {}}
    ids = list(labels)
    groups = [families[game_id] for game_id in ids]
    folds = min(3, len(set(groups)))
    support = {"threshold_folds": 0, "linear_folds": 0}
    if folds < 2:
        return {}, support
    for train, validation in GroupKFold(n_splits=folds).split(ids, groups=groups):
        subset = {ids[i]: labels[ids[i]] for i in train}
        state = fit_aspects(subset, scores, vectors, families, tags)
        support["threshold_folds"] += bool(state["thresholds"])
        support["linear_folds"] += bool(state["heads"])
        fold = predict_aspects([ids[i] for i in validation], scores, vectors, state, tags)
        for model in predictions:
            predictions[model].update(fold[model])
    return predictions, support


def evaluate_aspects(labels, predictions, tags):
    per_tag = {}
    for tag in tags:
        pairs = [(row[tag], tag in predictions.get(game_id, {}))
                 for game_id, row in labels.items() if row[tag] is not None]
        tp = sum(truth and predicted for truth, predicted in pairs)
        fp = sum(not truth and predicted for truth, predicted in pairs)
        fn = sum(truth and not predicted for truth, predicted in pairs)
        per_tag[tag] = {"judged": len(pairs), "positives": tp + fn, **counts_metrics(tp, fp, fn)}
    micro = counts_metrics(*(sum(values[key] for values in per_tag.values()) for key in ("tp", "fp", "fn")))
    supported = [values["f1"] for values in per_tag.values() if values["judged"]]
    judged = sum(values["judged"] for values in per_tag.values())
    return {"micro_f1": micro["f1"], "micro_precision": micro["precision"], "micro_recall": micro["recall"],
            "macro_f1": sum(supported) / len(supported) if supported else None, "macro_tags": len(supported),
            "judged_pairs": judged, "predicted_positive_share": (micro["tp"] + micro["fp"]) / judged if judged else None,
            "per_tag": per_tag}
