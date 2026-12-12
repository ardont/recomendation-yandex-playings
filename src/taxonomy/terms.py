"""Extract traceable term candidates from catalog text and platform tags."""

import math
import re
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache

import pymorphy3
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS


TEXT_FIELDS = ("description", "how_to_play")
WORDS = re.compile(r"[^\W_]+", re.UNICODE)
CYRILLIC = re.compile(r"[а-я]+")
BOUNDARY = re.compile(r"[^\w\s-]|[\n\r]")
PARTS_OF_SPEECH = {"NOUN", "INFN", "VERB", "ADJF", "PRTF", "GRND"}
MAIN_PARTS_OF_SPEECH = {"NOUN", "INFN", "VERB"}
STOP_WORDS = ENGLISH_STOP_WORDS | frozenset(
    "игра игрок игровой новый нужный чтобы который такой каждый данный свой "
    "раз мочь хотеть наш ваш этот тот какой надо словно весь один "
    "вы ты я он она они мы это тут здесь как так".split()
)


class TermNormalizer:
    def __init__(self, aliases):
        self.morph = pymorphy3.MorphAnalyzer()
        self.aliases = {}
        self.preferred_forms = {}
        for name, synonyms in aliases.items():
            canonical = self.lemmas(name)
            self.preferred_forms[canonical] = name
            for synonym in [name, *synonyms]:
                key = self.lemmas(synonym)
                if not key or self.aliases.get(key, canonical) != canonical:
                    raise ValueError(f"Неоднозначный синоним: {synonym}")
                self.aliases[key] = canonical

    @lru_cache(maxsize=8192)
    def word(self, token):
        value = unicodedata.normalize("NFKC", token).casefold().replace("ё", "е")
        if CYRILLIC.fullmatch(value):
            parse = self.morph.parse(value)[0]
            return parse.normal_form.replace("ё", "е"), parse.tag.POS
        return value, "NOUN" if value.isalpha() else None

    def lemmas(self, text):
        return " ".join(self.word(word)[0] for word in WORDS.findall(
            unicodedata.normalize("NFKC", text)
        ))

    def normalize(self, text):
        term = self.lemmas(text)
        return self.aliases.get(term, term)


def _field_candidates(text, normalizer):
    tokens = list(WORDS.finditer(text))
    parsed = [normalizer.word(token.group()) for token in tokens]
    for start in range(len(tokens)):
        has_main_word = False
        for end in range(start, min(start + 3, len(tokens))):
            lemma, part_of_speech = parsed[end]
            if lemma in STOP_WORDS or len(lemma) < 2 or part_of_speech not in PARTS_OF_SPEECH:
                break
            if end > start and BOUNDARY.search(text[tokens[end - 1].end():tokens[end].start()]):
                break
            has_main_word |= part_of_speech in MAIN_PARTS_OF_SPEECH
            if has_main_word and (end == start or part_of_speech == "NOUN"):
                fragment = text[tokens[start].start():tokens[end].end()]
                yield normalizer.normalize(fragment), fragment, end - start + 1


def extract_terms(catalog, aliases, keywords_per_field=2, phrases_per_field=2):
    """Keep all source tags and a bounded set of text terms with literal evidence."""
    normalizer = TermNormalizer(aliases)
    fields = []
    document_frequency = Counter()
    evidence = defaultdict(dict)

    def observe(term, game_id, field, fragment):
        if term:
            evidence[term][game_id, field, fragment] = {
                "game_id": game_id, "field": field, "text": fragment,
            }

    for game in catalog:
        game_id = game["game_id"]
        for tag in game.get("source_tags") or ():
            observe(normalizer.normalize(tag), game_id, "source_tags", tag)
        game_terms = set()
        for field in TEXT_FIELDS:
            terms = list(_field_candidates(game.get(field) or "", normalizer))
            fields.append((game_id, field, terms))
            game_terms.update(term for term, _, _ in terms)
        document_frequency.update(game_terms)

    source_terms = set(evidence)
    for game_id, field, terms in fields:
        counts = Counter(term for term, _, _ in terms)
        for is_phrase, limit in ((False, keywords_per_field), (True, phrases_per_field)):
            eligible = {
                term: (position, fragment)
                for position, (term, fragment, size) in reversed(list(enumerate(terms)))
                if (size > 1) == is_phrase
            }
            ranked = sorted(eligible, key=lambda term: (
                term not in source_terms,
                -(1 + math.log(counts[term]))
                * (1 + math.log((1 + len(catalog)) / (1 + document_frequency[term]))),
                eligible[term][0],
                term,
            ))
            selected = []
            for term in ranked:
                if len(selected) >= limit:
                    break
                if any(f" {term} " in f" {item} " or f" {item} " in f" {term} " for item in selected):
                    continue
                selected.append(term)
                observe(term, game_id, field, eligible[term][1])

    rows = []
    for term, occurrences in sorted(evidence.items()):
        forms = Counter(item["text"] for item in occurrences.values())
        source_forms = Counter(
            item["text"] for item in occurrences.values() if item["field"] == "source_tags"
        )
        rows.append({
            "term": term,
            "embedding_text": normalizer.preferred_forms.get(term)
            or max(sorted(source_forms or forms), key=(source_forms or forms).__getitem__),
            "game_count": len({item["game_id"] for item in occurrences.values()}),
            "forms": sorted(forms),
            "sources": dict(sorted(Counter(item["field"] for item in occurrences.values()).items())),
            "evidence": list(occurrences.values()),
        })
    return rows
