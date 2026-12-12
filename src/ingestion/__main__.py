"""Command-line entry point for the offline catalog importer."""

import argparse
import csv
import sys
from pathlib import Path

from .catalog import CatalogError, import_catalog
from .export import _write_json, export_catalog
from .source_package import import_source_package
from .validation import check_launch_urls, validate_real_catalog


def main() -> int:
    parser = argparse.ArgumentParser(description="Import a local game catalog (JSON or CSV).")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("input", type=Path, nargs="?", help="Catalog file")
    source.add_argument("--package", type=Path, help="Local package manifest (JSON)")
    parser.add_argument("--memberships", type=Path, help="Additional membership observations (JSON or CSV)")
    parser.add_argument("--prepare-ml", action="store_true", help="Export the NLP catalog and dataset statistics")
    parser.add_argument("--output-dir", type=Path, help="Destination for the exported files")
    parser.add_argument("--validate-real", action="store_true", help="Require a valid authorized catalog of 30+ games")
    parser.add_argument("--validation-report", type=Path, help="JSON validation report for --validate-real")
    parser.add_argument("--check-urls", action="store_true", help="Opt in to rate-limited HEAD requests for launch URLs")
    parser.add_argument("--url-timeout", type=float, default=5, help="Timeout in seconds for each HEAD request")
    args = parser.parse_args()
    if args.package and args.memberships:
        parser.error("set memberships in the package manifest when using --package")
    if args.prepare_ml and not args.package:
        parser.error("--prepare-ml requires --package")
    if args.validate_real and not args.package:
        parser.error("--validate-real requires --package")
    if (args.check_urls or args.validation_report) and not args.validate_real:
        parser.error("--check-urls and --validation-report require --validate-real")
    if not 0 < args.url_timeout <= 60:
        parser.error("--url-timeout must be greater than zero and at most 60")
    output_dir = args.output_dir
    if output_dir is None:
        if args.prepare_ml:
            output_dir = Path("data/raw/ml_ready")
        elif args.package:
            output_dir = Path("data/raw/imported")
        else:
            output_dir = Path("data/processed")

    report_path = args.validation_report or output_dir / "catalog_validation.json"
    validation = None
    try:
        if args.package:
            result = import_source_package(args.package)
        else:
            result = import_catalog(args.input, args.memberships)
        if args.validate_real:
            validation = validate_real_catalog(result)
            if validation["valid"] and args.check_urls:
                validation["launch_url_checks"] = check_launch_urls(result.catalog, timeout=args.url_timeout)
            report_path.parent.mkdir(parents=True, exist_ok=True)
            _write_json(report_path, validation)
            if not validation["valid"]:
                raise CatalogError("; ".join(validation["errors"]))
        export_catalog(result, output_dir, prepare_ml=args.prepare_ml)
    except (CatalogError, OSError, UnicodeError, csv.Error) as error:
        if args.validate_real and validation is None:
            try:
                report_path.parent.mkdir(parents=True, exist_ok=True)
                _write_json(report_path, {"valid": False, "errors": [str(error)], "launch_url_checks": None})
            except OSError as report_error:
                print(f"Could not write validation report: {report_error}", file=sys.stderr)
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
