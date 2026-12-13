"""Normalize the bounded Steam and Yambda research inputs into separate Parquet files."""

import argparse
import ast
import gzip
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

from scripts.fetch_external_research import digest


def input_record(path):
    report_path = path.with_name(f"{path.name}.manifest.json")
    if path.suffix == ".jsonl":
        report_path = path.with_suffix(".report.json")
    record = json.loads(report_path.read_text(encoding="utf-8"))
    if record.get("sha256") != digest(path):
        raise ValueError(f"input checksum mismatch: {path.name}")
    return record


def text(value):
    return " ".join(value.split()) if isinstance(value, str) and value.strip() else None


def terms(value):
    values = value.split(",") if isinstance(value, str) else value if isinstance(value, list) else []
    return list(dict.fromkeys(label for term in values if (label := text(term))))


def steam_id(value):
    return f"steam:{value}" if re.fullmatch(r"[1-9][0-9]*", str(value)) else None


def legacy_rows(path):
    with gzip.open(path, "rt", encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                yield ast.literal_eval(line)


def prepare_metadata(connection, path):
    sample = json.loads(path.read_text(encoding="utf-8"))
    games = {}
    for row in sample["rows"]:
        game_id, title = steam_id(row["AppID"]), text(row["Name"])
        if game_id and title:
            games.setdefault(game_id, (
                game_id, title, text(row["About the game"]), text(row["Release date"]), terms(row["Genres"]),
                terms(row["Categories"]), terms(row["Tags"]), row["row_index"], row["source_split"], sample["revision"],
            ))
    connection.execute("""
        CREATE TABLE steam_metadata (
            item_id VARCHAR PRIMARY KEY, title VARCHAR, description VARCHAR, release_date_source VARCHAR,
            genres VARCHAR[], categories VARCHAR[], tags VARCHAR[], source_row BIGINT, source_split VARCHAR,
            source_revision VARCHAR
        )
    """)
    connection.executemany("INSERT INTO steam_metadata VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", list(games.values()))
    connection.execute("""
        CREATE TABLE steam_vocabulary AS
        WITH vocabulary AS (
            SELECT item_id, 'tag' AS kind, unnest(tags) AS term FROM steam_metadata
            UNION ALL SELECT item_id, 'genre', unnest(genres) FROM steam_metadata
            UNION ALL SELECT item_id, 'category', unnest(categories) FROM steam_metadata
        )
        SELECT kind, lower(term) AS term_key, min(term) AS source_label, count(DISTINCT item_id) AS games
        FROM vocabulary GROUP BY kind, term_key
    """)
    return {
        "viewer_rows": len(sample["rows"]), "unique_games": len(games),
        "games_with_description": sum(row[2] is not None for row in games.values()),
        "games_with_tags": sum(bool(row[6]) for row in games.values()),
        "viewer_bytes": sample["downloaded_bytes"],
    }


def prepare_bundles(connection, path):
    members = {}
    for bundle in legacy_rows(path):
        bundle_id = str(bundle.get("bundle_id", ""))
        if not re.fullmatch(r"[1-9][0-9]*", bundle_id):
            continue
        for item in bundle.get("items", ()):
            item_id = steam_id(item.get("item_id"))
            if item_id:
                bundle_key = f"steam:bundle:{bundle_id}"
                members.setdefault((bundle_key, item_id), (
                    bundle_key, item_id, text(bundle.get("bundle_name")), text(item.get("item_name")), terms(item.get("genre")),
                ))
    connection.execute("""
        CREATE TABLE steam_bundle_members (
            bundle_id VARCHAR, item_id VARCHAR, bundle_title VARCHAR, item_title VARCHAR, source_genres VARCHAR[],
            PRIMARY KEY (bundle_id, item_id)
        )
    """)
    connection.executemany("INSERT INTO steam_bundle_members VALUES (?, ?, ?, ?, ?)", list(members.values()))
    return len({bundle for bundle, _ in members})


def prepare_reviews(connection, path):
    connection.execute("""
        CREATE TABLE steam_reviews AS
        SELECT item_id, source, source_url, review_ref, text, language,
               try_cast(posted_on AS DATE) AS posted_on, overall_sentiment, weak_label
        FROM read_ndjson(?, columns = {
            item_id: 'VARCHAR', source: 'VARCHAR', source_url: 'VARCHAR', review_ref: 'VARCHAR', text: 'VARCHAR',
            language: 'VARCHAR', posted_on: 'VARCHAR', overall_sentiment: 'VARCHAR', weak_label: 'BOOLEAN'
        })
    """, [str(path)])
    return dict(connection.execute("SELECT overall_sentiment, count(*) FROM steam_reviews GROUP BY overall_sentiment").fetchall())


def prepare_legacy_metadata(connection, path):
    targets = {row[0] for row in connection.execute("""
        SELECT item_id FROM steam_reviews UNION SELECT item_id FROM steam_bundle_members
    """).fetchall()}
    games = {}
    for row in legacy_rows(path):
        item_id = steam_id(row.get("id"))
        title = text(row.get("title")) or text(row.get("app_name"))
        if item_id in targets and title:
            games.setdefault(item_id, (item_id, title, text(row.get("release_date")), terms(row.get("genres")), terms(row.get("tags"))))
    connection.execute("""
        CREATE TABLE steam_ucsd_metadata (
            item_id VARCHAR PRIMARY KEY, title VARCHAR, release_date_source VARCHAR, genres VARCHAR[], tags VARCHAR[]
        )
    """)
    connection.executemany("INSERT INTO steam_ucsd_metadata VALUES (?, ?, ?, ?, ?)", list(games.values()))
    return {"requested_item_ids": len(targets), "matched_item_ids": len(games)}


def prepare_yambda(connection, path, users):
    connection.read_parquet(str(path)).create_view("yambda_source")
    total, events, invalid = connection.execute("""
        SELECT count(*), sum(len(item_id)), count(*) FILTER (
            WHERE uid IS NULL OR item_id IS NULL OR timestamp IS NULL OR is_organic IS NULL
            OR len(item_id) <> len(timestamp) OR len(timestamp) <> len(is_organic)
        ) FROM yambda_source
    """).fetchone()
    if invalid:
        raise ValueError(f"Yambda has {invalid} invalid user sequences")
    connection.execute("""
        CREATE TABLE yambda_like_sequences AS
        WITH sampled AS (
            SELECT uid, md5('stage7-v1-' || uid::VARCHAR) AS sampling_order, item_id, timestamp, is_organic
            FROM yambda_source WHERE len(item_id) > 0 ORDER BY sampling_order, uid LIMIT ?
        ), anonymous AS (
            SELECT row_number() OVER (ORDER BY sampling_order, uid) AS user_index, item_id, timestamp, is_organic
            FROM sampled
        )
        SELECT 'yambda:sample-user:' || user_index AS sample_user_id,
               'yambda:track:' || unnest(item_id) AS item_id,
               generate_subscripts(item_id, 1) AS event_index, unnest(timestamp) AS source_timestamp,
               unnest(is_organic)::BOOLEAN AS is_organic, 'like' AS event_type
        FROM anonymous
    """, [users])
    sampled_users, sampled_events, organic = connection.execute("""
        SELECT count(DISTINCT sample_user_id), count(*), count(*) FILTER (WHERE is_organic) FROM yambda_like_sequences
    """).fetchone()
    backwards = connection.execute("""
        SELECT count(*) FROM (
            SELECT source_timestamp, lag(source_timestamp) OVER(PARTITION BY sample_user_id ORDER BY event_index) AS previous
            FROM yambda_like_sequences
        ) WHERE source_timestamp < previous
    """).fetchone()[0]
    if backwards:
        raise ValueError("a selected Yambda sequence is not in chronological order")
    return {
        "source_users": total, "source_events": events, "sampled_users": sampled_users,
        "sampled_events": sampled_events, "organic_events": organic,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--bundles", type=Path, required=True)
    parser.add_argument("--ucsd-games", type=Path, required=True)
    parser.add_argument("--reviews", type=Path, required=True)
    parser.add_argument("--yambda", type=Path, required=True)
    parser.add_argument("--yambda-users", type=int, default=200)
    parser.add_argument("--out", type=Path, default=Path("data/raw/external/prepared-v2"))
    args = parser.parse_args()
    if not 1 <= args.yambda_users <= 1000 or not args.out.resolve().is_relative_to((Path.cwd() / "data/raw").resolve()):
        parser.error("choose 1–1000 Yambda users and an output path inside data/raw")
    files = {
        "steam-metadata": args.metadata, "ucsd-bundles": args.bundles, "ucsd-games": args.ucsd_games,
        "steam-reviews": args.reviews, "yambda": args.yambda,
    }
    inputs = {source: input_record(path) for source, path in files.items()}
    args.out.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as connection, TemporaryDirectory(prefix=".prepare-", dir=args.out) as temp:
        staging = Path(temp)
        details = {
            "steam_metadata": prepare_metadata(connection, args.metadata),
            "steam_bundles": {"bundles": prepare_bundles(connection, args.bundles)},
            "steam_reviews": {"polarity": prepare_reviews(connection, args.reviews)},
            "steam_ucsd_metadata": prepare_legacy_metadata(connection, args.ucsd_games),
            "yambda": prepare_yambda(connection, args.yambda, args.yambda_users),
        }
        orderings = {
            "steam_metadata": "item_id", "steam_vocabulary": "kind, games DESC, term_key",
            "steam_bundle_members": "bundle_id, item_id", "steam_reviews": "item_id, review_ref",
            "steam_ucsd_metadata": "item_id", "yambda_like_sequences": "sample_user_id, event_index",
        }
        outputs = {}
        for table, ordering in orderings.items():
            path = staging / f"{table}.parquet"
            connection.table(table).order(ordering).write_parquet(str(path), compression="zstd")
            outputs[path.name] = {
                "rows": connection.table(table).count("*").fetchone()[0], "sha256": digest(path), "bytes": path.stat().st_size,
            }
        manifest = {"schema_version": 2, "duckdb_version": duckdb.__version__, "inputs": inputs, "files": outputs, "quality": details}
        manifest_path = staging / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for filename in [*outputs, manifest_path.name]:
            (staging / filename).replace(args.out / filename)
    print(json.dumps({"files": outputs, "quality": details}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
