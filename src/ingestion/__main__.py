"""Command-line entry point for the offline catalog importer."""

import argparse
import csv
import sys
from pathlib import Path

from .catalog import CatalogError, import_catalog
from .export import export_catalog


def main() -> int:
    parser = argparse.ArgumentParser(description="Import a local game catalog (JSON or CSV).")
    parser.add_argument("input", type=Path, help="Catalog file")
    parser.add_argument("--memberships", type=Path, help="Additional membership observations (JSON or CSV)")
    parser.add_argument("--output-dir", type=Path, default=Path("data/processed"))
    args = parser.parse_args()

    try:
        result = import_catalog(args.input, args.memberships)
        export_catalog(result, args.output_dir)
    except (CatalogError, OSError, UnicodeError, csv.Error) as error:
        print(f"Catalog import failed: {error}", file=sys.stderr)
        return 1

    print(
        f"Imported {result.report['catalog_games']} games "
        f"({result.report['synthetic_games']} synthetic), "
        f"{result.report['membership_rows']} memberships, "
        f"{result.report['matrix']['cells']} matrix cells into {args.output_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
