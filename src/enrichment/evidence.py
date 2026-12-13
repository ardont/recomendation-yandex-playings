"""Use the pinned taxonomy for aspects and local rules for explicit language."""

import re
from collections import defaultdict

from src.taxonomy.scoring import DEFAULT_THRESHOLD, score_catalog


_CONTRAST = re.compile(r";|,\s*(?:но|зато|однако)\s+", re.IGNORECASE)
_CLAUSES = re.compile(r";|,\s*(?:(?:но|зато|однако)\s+(?!и\b)|а\s+)", re.IGNORECASE)
ASPECT_METHODS = {"minilm": "enrichment-v1", "grounded": "enrichment-v2"}
PHRASE_SCORE = 0.65
_TONE = re.compile(
    r"\b(?P<negated>не\s+)?(?:"
    r"(?P<positive>понрав\w*|удобн\w*|отличн\w*|приятн\w*|классн\w*)"
    r"|(?P<negative>раздраж\w*|бесит|неудобн\w*|скучн\w*|ужасн\w*))\b"
)
_GROUNDED_TONE = re.compile(_TONE.pattern.replace("понрав", r"нрав\w*|понрав"))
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


def _tone(text, pattern=_TONE):
    verdicts = []
    for match in pattern.finditer(text):
        if match["positive"]:
            verdicts.append("negative" if match["negated"] else "positive")
        elif not match["negated"]:
            verdicts.append("negative")
    return _combine_tones(verdicts) or "neutral"


def source_mentions(sources, tags, encoder, *, prototypes=None, phrases=None):
    clauses = _CLAUSES if phrases is not None else _CONTRAST
    tones = _GROUNDED_TONE if phrases is not None else _TONE
    spans = [
        (ref, fragment.strip())
        for ref, row in sources.items()
        for chunk in encoder.chunks(row["text"])
        for fragment in clauses.split(chunk)
        if fragment.strip()
    ]
    documents = [{"game_id": str(index), "text": text} for index, (_, text) in enumerate(spans)]
    scored = score_catalog(documents, tags, encoder, text_fields=("text",), prototypes=prototypes)
    mentions = defaultdict(list)
    review_tones = defaultdict(list)
    for index, (ref, quote) in enumerate(spans):
        source = sources[ref]["kind"]
        normalized = _normalized(quote)
        tone = _tone(normalized, tones) if source == "reviews" else None
        if tone is not None:
            review_tones[ref].append(tone)
        denied = {tag for tag, pattern in _DENIALS.items() if re.search(pattern, normalized)}
        aliases, negated_aliases = phrases.classify(quote, source) if phrases is not None else ({}, set())
        denied.update(negated_aliases)
        suppress_positive = denied or _UNRESOLVED_DENIAL.search(normalized)
        exact_source_tag = source == "source_tags" and bool(aliases)
        for tag_id, match in scored[str(index)].items():
            if tag_id in denied:
                polarity, method, similarity, prototype = "denies", "explicit_negation", match.score, None
            elif (
                not suppress_positive and (not exact_source_tag or tag_id in aliases)
                and not match.exclusion_wins and match.score >= DEFAULT_THRESHOLD
            ):
                polarity, method, similarity, prototype = "supports", "taxonomy", match.score, match.example
            elif tag_id in aliases:
                method = "source_tag" if source == "source_tags" else "taxonomy_phrase"
                polarity, similarity, prototype = "supports", PHRASE_SCORE, aliases[tag_id]
            else:
                continue
            mentions[tag_id].append({
                "ref": ref, "kind": source, "quote": quote, "polarity": polarity,
                "sentiment": tone, "method": method, "similarity": similarity, "prototype": prototype,
            })
    return dict(mentions), {ref: _combine_tones(tones) for ref, tones in review_tones.items()}


def _summarize(tag_id, mentions, *, grounded=False):
    support = [item for item in mentions if item["polarity"] == "supports"]
    if not support:
        return None, None
    catalog = [item for item in support if item["kind"] != "reviews"]
    reviews = [item for item in support if item["kind"] == "reviews"]
    opposition = [item for item in mentions if item["polarity"] == "denies"]
    if grounded:
        authoritative_fields = {"description", "how_to_play"}
        catalog_denies = any(item["kind"] in authoritative_fields for item in opposition)
        catalog_affirms = any(item["kind"] in authoritative_fields for item in catalog)
        if catalog_denies and not catalog_affirms:
            return None, None
    kinds = {item["kind"] for item in mentions}
    best = max(catalog or reviews, key=lambda item: item["similarity"])
    if catalog:
        bonus = min(0.10, 0.15 * max((item["similarity"] for item in reviews), default=0))
        score = best["similarity"] + bonus
        if grounded:
            # Identical phrasing copied between fields adds a single corroboration signal.
            witnesses = set()
            kinds_supported = set()
            for item in catalog:
                quote = " ".join(_normalized(item["quote"]).strip(".!?…").split())
                if quote not in witnesses:
                    kinds_supported.add(item["kind"])
                    witnesses.add(quote)
        else:
            kinds_supported = {item["kind"] for item in catalog}
        strength = 0.70 + min(0.15, 0.05 * (len(kinds_supported) - 1))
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


def summarize_aspects(game, taxonomy, model_version, mentions, *, grounded=False):
    scores, evidence, aspects, unknowns = {}, {}, [], []
    groups = {group: {} for group in taxonomy["facets"]}
    for tag in taxonomy["tags"]:
        tag_id = tag["id"]
        aspect, reason = _summarize(tag_id, mentions.get(tag_id, []), grounded=grounded)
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
    return features, aspects


def build_aspects(game, taxonomy, encoder, model_version, sources, *, prototypes=None, phrases=None):
    mentions, review_tones = source_mentions(
        sources, taxonomy["tags"], encoder, prototypes=prototypes, phrases=phrases,
    )
    features, aspects = summarize_aspects(game, taxonomy, model_version, mentions, grounded=phrases is not None)
    return features, aspects, mentions, review_tones
