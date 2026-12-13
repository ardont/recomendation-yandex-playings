"""Select a bounded, family-grouped evaluation cohort before feature scoring."""

import argparse
import re
import unicodedata
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from scripts.stage7_protocol import create_json, load_snapshot, split_games


STRATA = {
    "driving": {"race"},
    "puzzles": {"puzzles", "match3"},
    "building": {"economic", "strategy", "simulator"},
}


def normalized(value):
    value = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    return " ".join(re.findall(r"[^\W\d_]+", value))


def group_families(catalog):
    """Conservatively group duplicate titles and near-duplicate card text."""
    titles = [normalized(game["title"]) for game in catalog]
    cards = [" ".join(normalized(game.get(key)) for key in ("description", "how_to_play")) for game in catalog]
    parents = list(range(len(catalog)))

    def parent(index):
        while parents[index] != index:
            index = parents[index]
        return index

    def join(left, right):
        left, right = sorted((parent(left), parent(right)))
        parents[right] = left

    seen = {}
    for i, title in enumerate(titles):
        if title:
            join(i, seen.setdefault(title, i))
        if len(cards[i]) >= 60:
            key = ("card", cards[i])
            join(i, seen.setdefault(key, i))

    if any(len(text) >= 60 for text in cards):
        extractor = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), dtype=np.float32)
        vectors = extractor.fit_transform(cards)
        similarities = (vectors @ vectors.T).tocoo()
        token_sets = [set(title.split()) for title in titles]
        for i, j, score in zip(similarities.row, similarities.col, similarities.data, strict=True):
            if i >= j or score < .85 or min(len(cards[i]), len(cards[j])) < 60:
                continue
            union = token_sets[i] | token_sets[j]
            if union and len(token_sets[i] & token_sets[j]) / len(union) >= .5:
                join(i, j)
    return {game["game_id"]: f"family-{catalog[parent(i)]['game_id']}" for i, game in enumerate(catalog)}


def select_cohort(catalog, families, seen_ids, limit, seed):
    blocked = {families[game] for game in seen_ids if game in families}
    members = defaultdict(list)
    strata = {}
    for game in catalog:
        family = families[game["game_id"]]
        if family in blocked:
            continue
        members[family].append(game["game_id"])
        genres = set(game.get("genres") or ())
        strata.setdefault(family, next((key for key, labels in STRATA.items() if genres & labels), "other"))

    if sum(map(len, members.values())) < limit:
        raise ValueError("The snapshot has fewer unseen games than requested")
    per_stratum = Counter()
    selected = {}
    for family in sorted(members, key=lambda group: sha256(f"{seed}\0{group}".encode()).digest()):
        group = members[family]
        stratum = strata[family]
        if per_stratum[stratum] + len(group) > limit // 4:
            continue
        selected.update(dict.fromkeys(group, family))
        per_stratum[stratum] += len(group)

    for family in sorted(members, key=lambda group: sha256(f"{seed}\0{group}".encode()).digest()):
        group = members[family]
        if group[0] in selected or len(selected) + len(group) > limit:
            continue
        selected.update(dict.fromkeys(group, family))
        per_stratum[strata[family]] += len(group)
        if len(selected) == limit:
            break
    return selected, {"excluded_families": len(blocked), "selected_by_catalog_genre": dict(per_stratum)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--exclude-snapshot", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=152)
    parser.add_argument("--seed", default="stage7-yandex-500-v1")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.limit < 30:
        parser.error("Select enough cards for all three splits")
    snapshot = load_snapshot(args.snapshot)
    previous = load_snapshot(args.exclude_snapshot)
    families = group_families(snapshot.catalog)
    cohort, report = select_cohort(snapshot.catalog, families,
                                   {row["game_id"] for row in previous.catalog}, args.limit, args.seed)
    splits = split_games(snapshot.catalog, cohort, args.seed)
    counts = Counter(families.values())
    create_json(args.output / "families.json", cohort)
    create_json(args.output / "cohort.json", {
        **report, "snapshot_id": snapshot.snapshot_id, "excluded_snapshot_id": previous.snapshot_id,
        "snapshot_family_count": len(counts), "snapshot_families_with_repeats": sum(count > 1 for count in counts.values()),
        "selected_families": len(set(cohort.values())), "split_counts": {key: len(rows) for key, rows in splits.items()},
    })
    create_json(args.output / "splits.json", splits)


if __name__ == "__main__":
    main()
