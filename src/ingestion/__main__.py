"""Command-line entry point for the offline catalog importer."""

import argparse
import csv
import sys
from pathlib import Path

from .catalog import CatalogError, import_catalog
from .export import export_catalog
from .source_package import import_source_package


def main() -> int:
    parser = argparse.ArgumentParser(description="Import a local game catalog (JSON or CSV).")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("input", type=Path, nargs="?", help="Catalog file")
    source.add_argument("--package", type=Path, help="Local package manifest (JSON)")
    parser.add_argument("--memberships", type=Path, help="Additional membership observations (JSON or CSV)")
    parser.add_argument("--prepare-ml", action="store_true", help="Export the NLP catalog and dataset statistics")
    parser.add_argument("--output-dir", type=Path, help="Destination for the exported files")
    args = parser.parse_args()
    if args.package and args.memberships:
        parser.error("set memberships in the package manifest when using --package")
    if args.prepare_ml and not args.package:
        parser.error("--prepare-ml requires --package")
    output_dir = args.output_dir
    if output_dir is None:
        if args.prepare_ml:
            output_dir = Path("data/raw/ml_ready")
        elif args.package:
            output_dir = Path("data/raw/imported")
        else:
            output_dir = Path("data/processed")

    try:
        if args.package:
            result = import_source_package(args.package)
        else:
            result = import_catalog(args.input, args.memberships)
        export_catalog(result, output_dir, prepare_ml=args.prepare_ml)
    except (CatalogError, OSError, UnicodeError, csv.Error) as error:
        print(f"Catalog import failed: {error}", file=sys.stderr)
        return 1

    print(
        f"Imported {result.report['catalog_games']} games "
        f"({result.report['synthetic_games']} synthetic), "
        f"{result.report['membership_rows']} memberships, "
        f"{result.report['matrix']['cells']} matrix cells into {output_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
