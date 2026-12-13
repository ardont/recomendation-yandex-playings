"""Apply a local catalog or evidence update using the CPU MiniLM encoder."""

import argparse
import csv
import json
import sys
from pathlib import Path

from filelock import Timeout
from huggingface_hub.errors import LocalEntryNotFoundError

from src.ingestion.catalog import CatalogError
from src.taxonomy.embeddings import MiniLMEncoder

from .evidence import ASPECT_METHODS
from .pipeline import update_snapshot


TAXONOMY = Path("data/fixtures/taxonomy_induction/taxonomy.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, help="Local catalog v0 package to upsert")
    parser.add_argument("--reviews", type=Path, help="Local array of new review records")
    parser.add_argument("--session-annotations", type=Path, help="Local array of session properties")
    parser.add_argument("--output-dir", type=Path, default=Path("data/raw/enrichment"))
    parser.add_argument("--taxonomy", type=Path, default=TAXONOMY)
    parser.add_argument("--aspect-method", choices=ASPECT_METHODS, default="minilm")
    parser.add_argument("--cache", type=Path, default=Path(".cache/taxonomy/embeddings.sqlite"))
    parser.add_argument("--download-model", action="store_true", help="Allow downloading only the pinned MiniLM files")
    args = parser.parse_args()
    if not (args.package or args.reviews or args.session_annotations):
        parser.error("Provide --package, --reviews or --session-annotations")
    try:
        result = update_snapshot(
            args.output_dir, taxonomy_path=args.taxonomy,
            encoder_factory=lambda: MiniLMEncoder(args.cache, offline=not args.download_model),
            package=args.package, reviews_path=args.reviews, sessions_path=args.session_annotations,
            aspect_method=args.aspect_method,
        )
    except LocalEntryNotFoundError:
        print("Pinned MiniLM weights are unavailable locally. Prepare them with --download-model.", file=sys.stderr)
        return 1
    except (CatalogError, ValueError, OSError, csv.Error, Timeout) as error:
        print(f"Enrichment failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps({
        "snapshot": str(result.snapshot), "changed_game_ids": result.changed_game_ids,
        "duplicate_reviews": result.duplicate_reviews, "ignored_reviews": result.ignored_reviews,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
