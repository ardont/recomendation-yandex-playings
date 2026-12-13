"""Extract Steam vocabulary evidence, weak mentions and bundle co-occurrence locally."""

import argparse
import ast
import gzip
import json
import re
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import chain, combinations
from pathlib import Path

from scripts.stage7_protocol import create_json, digest
from src.recommender.io import read_json


MIN_METADATA_GAMES = 3
MIN_REVIEWS_PER_ASPECT = 2
MIN_BUNDLES = 3
NEGATION = {"no", "not", "never", "without", "none", "нет", "не", "без", "никаких"}


def words(text):
    return tuple(re.findall(r"[^\W_]+", text.casefold().replace("ё", "е")))


def steam_id(value):
    match = re.fullmatch(r"(?:steam:)?([1-9]\d*)", str(value))
    return "steam:" + match[1] if match else None


def read_lines(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig") as file:
        for line in file:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                # UCSD's older export is a stream of Python dict literals.
                row = ast.literal_eval(line.strip())
            if not isinstance(row, dict):
                raise ValueError("Expected one metadata/bundle/review record per line")
            yield row


def metadata_rows(path):
    if path.suffix != ".json":
        yield from read_lines(path)
        return
    rows = read_json(path)
    if isinstance(rows, list):
        yield from rows
    elif "rows" in rows:
        yield from rows["rows"]
    else:
        for app_id, row in rows.items():
            yield {**row, "item_id": app_id}


def _terms(row):
    for kind in ("tags", "genres", "categories", "Tags", "Genres", "Categories"):
        entries = row.get(kind) or ()
        if isinstance(entries, str):
            try:
                entries = json.loads(entries) if entries.startswith(("[", "{")) else entries.split(",")
            except json.JSONDecodeError:
                entries = entries.split(",")
        for value in entries:
            term = value.get("description") if isinstance(value, dict) else value
            if isinstance(term, str) and (parts := words(term)):
                yield parts


def _review_matches(tokens, pattern):
    length = len(pattern)
    return any(tokens[index:index + length] == pattern
               and NEGATION.isdisjoint(tokens[max(0, index - 3):index])
               for index in range(len(tokens) - length + 1))


def analyze_steam(metadata, reviews, bundles, vocabulary):
    lexicon = {}
    for tag, aliases in vocabulary.items():
        if not isinstance(aliases, list) or not aliases:
            raise ValueError(f"{tag}: expected reviewed aliases")
        for alias in aliases:
            phrase = words(alias)
            if not phrase or lexicon.setdefault(phrase, tag) != tag:
                raise ValueError(f"Ambiguous or empty alias: {alias!r}")

    term_support = defaultdict(set)
    app_aspects = defaultdict(set)
    metadata_apps = set()
    skipped = Counter()
    for row in metadata:
        raw_id = row.get("item_id") or row.get("appid") or row.get("steam_appid") or row.get("id") or row.get("AppID")
        app_id = steam_id(raw_id)
        if app_id is None:
            skipped["metadata_without_app_id"] += 1
            continue
        metadata_apps.add(app_id)
        for term in _terms(row):
            term_support[term].add(app_id)
            if term in lexicon:
                app_aspects[app_id].add(lexicon[term])

    review_support = defaultdict(set)
    seen_reviews = set()
    for row in reviews:
        app_id = steam_id(row["item_id"])
        if app_id is None:
            skipped["review_without_app_id"] += 1
            continue
        text = row.get("text") or ""
        if not isinstance(text, str) or not text.strip():
            continue
        signature = app_id, sha256(" ".join(text.casefold().split()).encode()).digest()
        if signature in seen_reviews:
            continue
        seen_reviews.add(signature)
        tokens = words(text)
        for tag in {tag for phrase, tag in lexicon.items() if _review_matches(tokens, phrase)}:
            review_support[app_id, tag].add(signature[1])
    weak_labels = []
    for (app_id, tag), mentions in sorted(review_support.items()):
        if len(mentions) >= MIN_REVIEWS_PER_ASPECT:
            app_aspects[app_id].add(tag)
            weak_labels.append({"item_id": app_id, "aspect_id": tag, "distinct_mentions": len(mentions)})

    seen_bundles = set()
    pairs = Counter()
    bundle_count = 0
    with_aspects = 0
    for row in bundles:
        bundle_id = row.get("bundle_id")
        members = {steam_id(entry.get("item_id", entry.get("appid")) if isinstance(entry, dict) else entry)
                   for entry in row.get("items") or ()}
        members.discard(None)
        signature = str(bundle_id) if bundle_id is not None else tuple(sorted(members))
        if signature in seen_bundles:
            continue
        seen_bundles.add(signature)
        if len(members) < 2:
            continue
        bundle_count += 1
        support = defaultdict(set)
        for app_id in members:
            for tag in app_aspects.get(app_id, ()):
                support[tag].add(app_id)
        with_aspects += bool(support)
        pairs.update((left, right) for left, right in combinations(sorted(support), 2)
                     if len(support[left] | support[right]) >= 2)

    terms = [{"term": " ".join(term), "games": len(app_ids), "reviewed_mapping": lexicon.get(term)}
             for term, app_ids in sorted(term_support.items(), key=lambda row: (-len(row[1]), row[0]))
             if len(app_ids) >= MIN_METADATA_GAMES]
    return {
        "namespace": "steam",
        "metadata_apps_distinct": len(metadata_apps), "skipped": dict(skipped),
        "review_records_distinct": len(seen_reviews), "considered_bundles": bundle_count,
        "bundles_with_mapped_aspects": with_aspects, "aspect_pairs_seen": len(pairs),
        "largest_aspect_pair_support": max(pairs.values(), default=0),
        "term_support": terms,
        "weak_labels": weak_labels,
        "bundle_cooccurrence": [{"aspects": pair, "bundles": count}
                                for pair, count in sorted(pairs.items(), key=lambda row: (-row[1], row[0]))
                                if count >= MIN_BUNDLES],
    }


def prepared_sources(directory):
    import duckdb

    manifest_path = directory / "manifest.json"
    manifest = read_json(manifest_path)
    if manifest["schema_version"] not in (1, 2):
        raise ValueError("Unsupported Agent D research manifest version")

    def entries(table, columns):
        path = directory / table
        record = manifest["files"][table]
        if digest(path) != record["sha256"]:
            raise ValueError(f"{table}: research handoff checksum differs")
        query = duckdb.read_parquet(str(path)).project(", ".join(columns))
        rows = query.fetchall()
        if len(rows) != record["rows"]:
            raise ValueError(f"{table}: research handoff row count differs")
        return (dict(zip(columns, values, strict=True)) for values in rows)

    metadata = chain(
        entries("steam_metadata.parquet", ("item_id", "genres", "tags", "categories")),
        entries("steam_ucsd_metadata.parquet", ("item_id", "genres", "tags")),
    )
    reviews = entries("steam_reviews.parquet", ("item_id", "text"))
    members = defaultdict(list)
    for row in entries("steam_bundle_members.parquet", ("bundle_id", "item_id")):
        members[row["bundle_id"]].append(row["item_id"])
    bundles = ({"bundle_id": bundle, "items": ids} for bundle, ids in sorted(members.items()))
    vocabulary = list(entries("steam_vocabulary.parquet", ("kind", "term_key")))
    return (metadata, reviews, bundles), {"prepared_manifest_sha256": digest(manifest_path),
                                         "prepared_vocabulary_rows": len(vocabulary)}


def receipt_sources(receipt_path):
    sources = read_json(receipt_path)["sources"]
    if not sources or set(sources) - {"metadata", "reviews", "bundles"}:
        raise ValueError("Provide one or more local Steam sources")
    streams = {}
    for kind, records in sources.items():
        sources_for_kind = records if isinstance(records, list) else [records]
        paths = []
        for source in sources_for_kind:
            path = receipt_path.parent / source["path"]
            if (not source.get("source") or not source.get("license_record") or digest(path) != source.get("sha256")):
                raise ValueError(f"{kind}: check the provenance, license record and checksum")
            paths.append(path)
        reader = metadata_rows if kind == "metadata" else read_lines
        streams[kind] = chain.from_iterable(map(reader, paths))
    return tuple(streams.get(key, ()) for key in ("metadata", "reviews", "bundles")), {
        "source_receipt_sha256": digest(receipt_path)
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--prepared", type=Path)
    source.add_argument("--receipt", type=Path)
    parser.add_argument("--vocabulary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        streams, provenance = prepared_sources(args.prepared) if args.prepared else receipt_sources(args.receipt)
        result = analyze_steam(*streams, read_json(args.vocabulary))
        result.update(provenance, vocabulary_sha256=digest(args.vocabulary), weak_labels_only=True)
        create_json(args.output, result)
    except (OSError, KeyError, ValueError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
