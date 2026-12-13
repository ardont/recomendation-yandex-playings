"""Screen candidate aspect phrases in an approved local Steam sample."""

import argparse
import ast
import csv
import gzip
import re
from collections import Counter, defaultdict
from pathlib import Path

from src.enrichment.__main__ import TAXONOMY
from src.enrichment.evidence import source_mentions
from src.ingestion.export import _write_json
from src.recommender.io import iter_jsonl, read_json
from src.taxonomy.embeddings import MODEL_VERSION, MiniLMEncoder
from src.taxonomy.scoring import encode_prototypes
from src.taxonomy.terms import TermNormalizer


ENGLISH_CANDIDATES = {
    "mechanics.matching": ("tile matching", "match three", "match 3"),
    "mechanics.resources": ("resource management", "resource allocation"),
    "mechanics.construction": ("base building", "city building", "city builder"),
    "mechanics.crafting": ("crafting recipes", "recipe crafting"),
    "skills.timing": ("precise timing", "timed inputs"),
    "skills.precision": ("precision aiming", "tight controls"),
    "motivation.collection": ("item collection", "collectible sets", "creature collector", "collectathon"),
    "motivation.narrative": ("story rich",),
    "motivation.progression": ("skill tree", "unlock new areas"),
    "actions.assembly": ("assemble parts", "custom builds"),
    "actions.navigation": ("route planning", "branching paths"),
    "spaces.outer_space": ("outer space", "space station"),
    "spaces.city": ("urban setting", "city streets"),
    "paces.fast": ("fast paced", "high tempo"),
    "paces.deliberate": ("slow paced", "at your own pace"),
    "sessions.turn_based": ("turn based combat", "turn based strategy", "turn based tactics"),
}


def _parquet(path, columns):
    import duckdb

    with duckdb.connect() as connection:
        table = connection.read_parquet(str(path))
        if not columns or set(columns) - set(table.columns):
            raise ValueError(f"{path.name}: choose fields present in the Parquet schema")
        # Quote identifiers separately from the input path passed through DuckDB's API.
        projection = ", ".join('"' + name.replace('"', '""') + '"' for name in columns)
        query = table.project(projection)
        while rows := query.fetchmany(128):
            yield from rows


def _text_fields(values):
    for value in values:
        if isinstance(value, str) and value:
            yield value
        elif isinstance(value, list):
            yield from (item for item in value if isinstance(item, str) and item)


def _metadata(path, columns):
    if path.suffix == ".parquet":
        yield from (_text_fields(row) for row in _parquet(path, columns))
        return
    if path.name.endswith(".json.gz"):
        yield from _ucsd_metadata(path, columns)
        return
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not columns or set(columns) - set(reader.fieldnames or ()):
            raise ValueError("Provide the actual Steam metadata text column names")
        for row in reader:
            yield (row[column] for column in columns if row[column])


def _ucsd_metadata(path, columns):
    seen = set()
    with gzip.open(path, "rt", encoding="utf-8-sig") as file:
        for line in file:
            if len(line) > 262_144:
                raise ValueError("Unexpectedly long UCSD metadata line")
            # The UCSD .json.gz contains Python dict literals, one record per line.
            row = ast.literal_eval(line)
            if not isinstance(row, dict):
                raise ValueError("Expected a mapping per UCSD metadata row")
            seen.update(set(columns) & row.keys())
            yield _text_fields(row.get(name) for name in columns)
    if not columns or set(columns) - seen:
        raise ValueError("Provide the actual UCSD metadata text column names")


def _reviews(path):
    if path.suffix == ".parquet":
        rows = _parquet(path, ("item_id", "text"))
    else:
        rows = ((row.get("item_id"), row.get("text")) for row in iter_jsonl(path))
    for item_id, text in rows:
        if not isinstance(item_id, str) or not item_id.startswith("steam:") or not isinstance(text, str):
            raise ValueError("Expected prepared Steam reviews with steam: item_id and text")
        yield (text,)


def _count_vocabulary(path, normalizer, candidates):
    matched, count = [], 0
    for kind, label, frequency in _parquet(path, ("kind", "source_label", "games")):
        count += 1
        matches = candidates.get(normalizer.lemmas(label), ())
        tag_ids = {tag for tag, _ in matches}
        if len(tag_ids) == 1:
            matched.append({"kind": kind, "phrase": label, "tag_id": next(iter(tag_ids)), "games": frequency})
    return {"terms": count, "matched_candidates": matched}


def _review_aspects(path, taxonomy, encoder):
    tags = taxonomy["tags"]
    prototypes = encode_prototypes(tags, encoder)
    supported, opposed = Counter(), Counter()
    documents, with_support = 0, 0
    for (text,) in _reviews(path):
        documents += 1
        mentions, _ = source_mentions(
            {"review": {"kind": "reviews", "text": text}}, tags, encoder, prototypes=prototypes,
        )
        current = {tag for tag, rows in mentions.items() if any(item["polarity"] == "supports" for item in rows)}
        denied = {tag for tag, rows in mentions.items() if any(item["polarity"] == "denies" for item in rows)}
        supported.update(current)
        opposed.update(denied)
        with_support += bool(current)
    return {
        "model_version": MODEL_VERSION, "documents": documents, "with_supported_aspects": with_support,
        "supporting_documents": dict(sorted(supported.items())), "denying_documents": dict(sorted(opposed.items())),
    }


def count_terms(
    taxonomy, *, metadata=None, metadata_columns=(), reviews=None, vocabulary=None, source_ref, encoder=None,
):
    normalizer = TermNormalizer({})
    candidates = defaultdict(set)
    for tag in taxonomy["tags"]:
        tag_id = tag["id"]
        for phrase in (tag["label"], *tag["synonyms"], *ENGLISH_CANDIDATES.get(tag_id, ())):
            key = normalizer.lemmas(phrase)
            if key:
                candidates[key].add((tag_id, phrase))
    terms = sorted((key for key in candidates if " " in key), key=lambda term: (-len(term), term))
    if not terms:
        raise ValueError("The taxonomy contains no candidate phrases")
    pattern = re.compile(r"(?<!\S)(?:" + "|".join(map(re.escape, terms)) + r")(?!\S)")
    datasets = {}
    if metadata:
        datasets["metadata"] = _metadata(metadata, metadata_columns)
    if reviews:
        datasets["reviews"] = _reviews(reviews)

    report = {}
    for source, documents in datasets.items():
        counts = Counter()
        document_count = 0
        for fields in documents:
            document_count += 1
            found = set()
            for text in fields:
                found.update(pattern.findall(normalizer.lemmas(text)))
            counts.update(found)
        report[source] = {
            "documents": document_count,
            "phrases": [
                {"tag_id": tag_id, "phrase": phrase, "documents": counts[key]}
                for key in terms if counts[key] and len({tag for tag, _ in candidates[key]}) == 1
                for tag_id, phrase in sorted(candidates[key])
            ],
        }
    result = {
        "source_namespace": "steam", "source_ref": source_ref,
        "taxonomy_version": taxonomy["version"], "datasets": report,
    }
    if vocabulary:
        result["vocabulary"] = _count_vocabulary(vocabulary, normalizer, candidates)
    if encoder is not None:
        result["review_aspects"] = _review_aspects(reviews, taxonomy, encoder)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", type=Path, help="Local Steam metadata Parquet, CSV or UCSD .json.gz")
    parser.add_argument("--metadata-column", action="append", default=[], help="Text field in the metadata")
    parser.add_argument("--reviews", type=Path, help="Prepared local Steam review sample Parquet or JSONL")
    parser.add_argument("--vocabulary", type=Path, help="Prepared Steam metadata vocabulary Parquet")
    parser.add_argument("--review-aspects", action="store_true", help="Count MiniLM aspect mentions in reviews locally")
    parser.add_argument("--cache", type=Path, default=Path(".cache/taxonomy/embeddings.sqlite"))
    parser.add_argument("--source-ref", required=True, help="Record of the dataset versions and reuse terms")
    parser.add_argument("--taxonomy", type=Path, default=TAXONOMY)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (args.metadata or args.reviews or args.vocabulary):
        parser.error("Provide metadata, reviews or vocabulary")
    if args.review_aspects and not args.reviews:
        parser.error("--review-aspects requires --reviews")
    report = count_terms(
        read_json(args.taxonomy), metadata=args.metadata, metadata_columns=args.metadata_column,
        reviews=args.reviews, vocabulary=args.vocabulary, source_ref=args.source_ref,
        encoder=MiniLMEncoder(args.cache, offline=True) if args.review_aspects else None,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _write_json(args.output, report)
    print(args.output)


if __name__ == "__main__":
    main()
