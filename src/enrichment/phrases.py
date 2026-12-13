"""Ground aspect mentions in unambiguous phrases from the frozen taxonomy."""

import re
from collections import defaultdict

from src.taxonomy.terms import TermNormalizer


_BEFORE = re.compile(
    r"(?:^| )(?:нет|без|нельзя|невозможно|отсутствие|не (?:быть|требоваться|нужный|нужно|поддерживаться)) $"
)
_AFTER = re.compile(r"^ (?:нет|отсутствовать|не (?:быть|требоваться|нужный|поддерживаться))(?: |$)")


class AspectPhrases:
    def __init__(self, tags):
        self.normalizer = TermNormalizer({})
        phrases = defaultdict(dict)
        for tag in tags:
            for phrase in (tag["label"], *tag["synonyms"]):
                if key := self.normalizer.lemmas(phrase):
                    phrases[key].setdefault(tag["id"], phrase)
        self.unique = {
            key: next(iter(matches.items())) for key, matches in phrases.items() if len(matches) == 1
        }
        alternatives = sorted(self.unique, key=lambda phrase: (-len(phrase), phrase))
        multiword = [re.escape(phrase) for phrase in alternatives if " " in phrase]
        self.pattern = re.compile(r"(?<!\S)(?:" + "|".join(multiword) + r")(?!\S)") if multiword else None

    def classify(self, text, kind):
        """Return {aspect: phrase} and the set of locally negated aspects."""
        if kind == "title":
            return {}, set()
        key = self.normalizer.lemmas(text)
        if kind == "source_tags":
            if key in self.unique:
                tag_id, phrase = self.unique[key]
                return {tag_id: phrase}, set()
            return {}, set()
        if not self.pattern:
            return {}, set()

        supported, denied = {}, set()
        for match in self.pattern.finditer(key):
            tag_id, phrase = self.unique[match.group()]
            if _BEFORE.search(key[:match.start()]) or _AFTER.match(key[match.end():]):
                denied.add(tag_id)
            else:
                supported.setdefault(tag_id, phrase)
        return supported, denied
