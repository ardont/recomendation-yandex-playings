"""Run the complete ranker on a local catalog."""

import argparse
import json
from pathlib import Path

from .engine import RecommendationEngine
from .io import read_json, read_jsonl, read_source_tags
from .modes import MODE_FIELDS


def main():
    parser = argparse.ArgumentParser(description="Рекомендации по локальному каталогу")
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--features", type=Path)
    parser.add_argument("--source-tags", type=Path)
    parser.add_argument("--genre", action="append", default=[])
    parser.add_argument("--like", action="append", default=[])
    parser.add_argument("--dislike", action="append", default=[])
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--session-like", action="append", default=[])
    parser.add_argument("--session-dislike", action="append", default=[])
    parser.add_argument("--mode", choices=MODE_FIELDS, default="general")
    parser.add_argument("--filter", metavar="FIELD=VALUE", action="append", default=[])
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()
    if any("=" not in value for value in args.filter):
        parser.error("Передайте фильтры как --filter FIELD=VALUE")
    catalog = read_json(args.catalog)
    features = read_jsonl(args.features) if args.features else None
    sources = read_source_tags(args.source_tags) if args.source_tags else None
    engine = RecommendationEngine(catalog, features, source_tags=sources)
    rows = engine.rank_details(
        {"genres": args.genre, "likes": args.like, "dislikes": args.dislike},
        args.exclude, args.limit, mode=args.mode, filters=dict(value.split("=", 1) for value in args.filter),
        session={"likes": args.session_like, "dislikes": args.session_dislike},
    )
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
