"""Use the pinned taxonomy for aspects and local rules for explicit language."""

import re
from collections import defaultdict

from src.taxonomy.scoring import DEFAULT_THRESHOLD, score_catalog


_CONTRAST = re.compile(r";|,\s*(?:но|зато|однако)\s+", re.IGNORECASE)
_TONE = re.compile(
    r"\b(?P<negated>не\s+)?(?:"
    r"(?P<positive>понрав\w*|удобн\w*|отличн\w*|приятн\w*|классн\w*)"
    r"|(?P<negative>раздраж\w*|бесит|неудобн\w*|скучн\w*|ужасн\w*))\b"
)
_DENIALS = {
    "sessions.pause_resume": (
        r"\bнет\s+(?:паузы|сохранени\w*)\b|\bбез\s+сохранени\w*\b"
        r"|\b(?:нельзя|невозможно|не\s+могу)\s+(?:сохран\w*|продолж\w*|поставить\s+на\s+паузу)\b"
        r"|\bне\s+сохраня\w*\b"
    ),
    "actions.driving": r"\b(?:нет|без)\s+вождени\w*\b|\bне\s+(?:вожу|водим)\b",
    "actions.navigation": r"\bбез\s+выбора\s+маршрута\b|\bнельзя\s+выбрать\s+маршрут\b",
    "actions.jumping": r"\b(?:нет|без)\s+прыжк\w*\b|\b(?:нельзя|не нужно)\s+прыгать\b",
    "mechanics.matching": r"\bнет\s+(?:пар|сопоставлени\w*)\b|\bне\s+нужно\s+(?:искать|собирать)\s+пары\b",
    "motivation.collection": r"\b(?:нет|без)\s+коллекци\w*\b|\bне\s+нужно\s+собирать\s+коллекци\w*\b",
    "motivation.competition": r"\b(?:нет|без)\s+соревновани\w*\b",
    "skills.logic": r"\b(?:нет|без)\s+логическ\w*\s+вывод\w*\b|\bне\s+нужно\s+искать\s+закономерност\w*\b",
}
_UNRESOLVED_DENIAL = re.compile(
    r"\b(?:нет|нельзя|невозможно|отсутствуют?|не\s+(?:нужно|надо|требуется|приходится))\b"
)


def _normalized(text):
    return text.casefold().replace("ё", "е")


def _combine_tones(values):
    tones = set(values) - {None}
    if "mixed" in tones or {"positive", "negative"} <= tones:
        return "mixed"
    for tone in ("positive", "negative", "neutral"):
        if tone in tones:
            return tone
    return None


def _tone(text):
    verdicts = []
    for match in _TONE.finditer(text):
        if match["positive"]:
            verdicts.append("negative" if match["negated"] else "positive")
        elif not match["negated"]:
            verdicts.append("negative")
    return _combine_tones(verdicts) or "neutral"


def _source_mentions(sources, tags, encoder):
    spans = [
        (ref, fragment.strip())
        for ref, row in sources.items()
        for chunk in encoder.chunks(row["text"])
        for fragment in _CONTRAST.split(chunk)
        if fragment.strip()
    ]
    documents = [{"game_id": str(index), "text": text} for index, (_, text) in enumerate(spans)]
    scored = score_catalog(documents, tags, encoder, text_fields=("text",))
    mentions = defaultdict(list)
    review_tones = defaultdict(list)
    for index, (ref, quote) in enumerate(spans):
        source = sources[ref]["kind"]
        normalized = _normalized(quote)
        tone = _tone(normalized) if source == "reviews" else None
        if tone is not None:
            review_tones[ref].append(tone)
        denied = {tag for tag, pattern in _DENIALS.items() if re.search(pattern, normalized)}
        suppress_positive = denied or _UNRESOLVED_DENIAL.search(normalized)
        for tag_id, match in scored[str(index)].items():
            if tag_id in denied:
                polarity, method = "denies", "explicit_negation"
            elif not suppress_positive and not match.exclusion_wins and match.score >= DEFAULT_THRESHOLD:
                polarity, method = "supports", "taxonomy"
            else:
                continue
            mentions[tag_id].append({
                "ref": ref, "kind": source, "quote": quote, "polarity": polarity,
                "sentiment": tone, "method": method, "similarity": match.score,
                "prototype": match.example if method == "taxonomy" else None,
            })
    return dict(mentions), {ref: _combine_tones(tones) for ref, tones in review_tones.items()}


def _summarize(tag_id, mentions):
    support = [item for item in mentions if item["polarity"] == "supports"]
    if not support:
        return None, None
    catalog = [item for item in support if item["kind"] != "reviews"]
    reviews = [item for item in support if item["kind"] == "reviews"]
    opposition = [item for item in mentions if item["polarity"] == "denies"]
    kinds = {item["kind"] for item in mentions}
    best = max(catalog or reviews, key=lambda item: item["similarity"])
    if catalog:
        bonus = min(0.10, 0.15 * max((item["similarity"] for item in reviews), default=0))
        score = best["similarity"] + bonus
        strength = 0.70 + min(0.15, 0.05 * (len({item["kind"] for item in catalog}) - 1))
        strength += 0.10 if reviews else 0
    else:
        score, strength = 0.78 * best["similarity"], 0.50
    if opposition:
        score -= 0.18 if any(item["kind"] != "reviews" for item in opposition) else 0.12
        strength -= 0.20
    return {
        "tag_id": tag_id, "score": round(min(1.0, score), 6),
        "evidence_strength": round(strength, 2),
        "source_kind": next(iter(kinds)) if len(kinds) == 1 else "mixed",
        "evidence_refs": list(dict.fromkeys(item["ref"] for item in mentions)),
        "sentiment": _combine_tones(item["sentiment"] for item in mentions),
    }, {"field": best["kind"], "text": best["quote"], "example": best["prototype"]}


def build_aspects(game, taxonomy, encoder, model_version, sources):
    mentions, review_tones = _source_mentions(sources, taxonomy["tags"], encoder)
    scores, evidence, aspects, unknowns = {}, {}, [], []
    groups = {group: {} for group in taxonomy["facets"]}
    for tag in taxonomy["tags"]:
        tag_id = tag["id"]
        aspect, reason = _summarize(tag_id, mentions.get(tag_id, []))
        if aspect is None:
            unknowns.append(tag_id)
            continue
        groups[tag["group"]][tag_id] = scores[tag_id] = aspect["score"]
        aspects.append(aspect)
        evidence[tag_id] = reason
    features = {
        "game_id": game["game_id"], "synthetic": game["synthetic"], "taxonomy_version": taxonomy["version"],
        "model_version": model_version, "threshold": DEFAULT_THRESHOLD, "scores": scores,
        "scores_by_group": groups, "evidence": evidence, "unknowns": unknowns,
    }
    return features, aspects, mentions, review_tones
