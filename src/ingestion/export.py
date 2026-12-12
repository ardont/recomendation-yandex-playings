"""Write deterministic catalog artifacts after validation."""

import csv
import json
import os
import shutil
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .catalog import CatalogError, ImportResult
from .dataset_stats import catalog_for_ml, dataset_statistics, render_dataset_report


MEMBERSHIP_FIELDS = (
    "game_id", "genre_id", "category_id", "rank", "rank_basis", "source_url",
    "collected_at", "region",
)
MATRIX_FIELDS = (
    "genre_id", "category_id", "status", "candidate_count", "collected_count",
    "rank_basis", "source_url", "collected_at", "game_ids",
)


def _write_json(path: Path, data) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as output:
        json.dump(data, output, ensure_ascii=False, indent=2)
        output.write("\n")


def _write_csv(path: Path, fields: tuple[str, ...], rows) -> None:
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _publish(staging: Path, output_dir: Path, filenames: tuple[str, ...]) -> None:
    lock = output_dir / ".import-catalog.lock"
    try:
        lock.mkdir()
    except FileExistsError as error:
        raise OSError(f"{output_dir}: another export holds .import-catalog.lock") from error

    try:
        previous = staging / "previous"
        previous.mkdir()
        for name in filenames:
            target = output_dir / name
            if target.exists():
                shutil.copy2(target, previous / name)
        published = []
        try:
            for name in filenames:
                os.replace(staging / name, output_dir / name)
                published.append(name)
        except (OSError, KeyboardInterrupt):
            for name in reversed(published):
                backup, target = previous / name, output_dir / name
                if backup.exists():
                    os.replace(backup, target)
                else:
                    target.unlink()
            raise
    finally:
        lock.rmdir()


def _write_ml_artifacts(staging: Path, result: ImportResult, input_sha256: dict[str, str]) -> tuple[str, ...]:
    tags = {tag["tag_id"]: tag for tag in result.source_tags or ()}
    stats = dataset_statistics(result, tags, input_sha256)
    _write_json(staging / "catalog_ml.json", catalog_for_ml(result.catalog, tags))
    _write_json(staging / "dataset_stats.json", stats)
    (staging / "dataset_report.md").write_text(render_dataset_report(stats), encoding="utf-8", newline="\n")
    return "catalog_ml.json", "dataset_stats.json", "dataset_report.md"


def export_catalog(result: ImportResult, output_dir: Path, *, prepare_ml: bool = False) -> None:
    if prepare_ml and result.source_tags is None:
        raise CatalogError("ML preparation requires a source package")
    filenames = ["catalog.json", "memberships.csv", "matrix.csv"]
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".catalog-", dir=output_dir) as temporary:
        staging = Path(temporary)
        _write_json(staging / "catalog.json", result.catalog)
        _write_csv(staging / "memberships.csv", MEMBERSHIP_FIELDS, result.memberships)
        _write_csv(
            staging / "matrix.csv",
            MATRIX_FIELDS,
            (
                {**cell, "game_ids": json.dumps(cell["game_ids"], ensure_ascii=False, separators=(",", ":"))}
                for cell in result.matrix
            ),
        )
        if result.source_tags is not None:
            _write_json(staging / "source_tags.json", result.source_tags)
            filenames.append("source_tags.json")
        hashes = {name: sha256((staging / name).read_bytes()).hexdigest() for name in filenames}
        if prepare_ml:
            ml_files = _write_ml_artifacts(staging, result, hashes)
            filenames.extend(ml_files)
            hashes.update({name: sha256((staging / name).read_bytes()).hexdigest() for name in ml_files})
        _write_json(staging / "quality_report.json", {**result.report, "sha256": hashes})
        _publish(staging, output_dir, (*filenames, "quality_report.json"))
