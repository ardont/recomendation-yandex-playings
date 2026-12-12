"""Export blind review tasks and compare submitted decisions with Stage 4."""

import argparse
import csv
import json
import re
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from scripts.validate_extended_benchmark import BENCHMARK, validate_benchmark


FILES = ("catalog.json", "profiles.json", "splits.json")
COLUMNS = ("case_id", "title", "description", "how_to_play", "relevance", "evidence", "note")


@dataclass(frozen=True)
class Case:
    case_id: str
    game_id: str
    split: str
    reference: str
    title: str
    description: str
    how_to_play: str

    def visible_fields(self) -> dict:
        return {key: getattr(self, key) for key in COLUMNS[:4]}


def review_cases(benchmark: Path, review_id: str) -> tuple[dict, list[dict], dict[str, list[Case]]]:
    protocol, _ = validate_benchmark(benchmark)
    inputs = {name: sha256((benchmark / name).read_bytes()).hexdigest() for name in FILES}
    catalog = json.loads((benchmark / "catalog.json").read_text(encoding="utf-8"))
    by_id = {game["game_id"]: game for game in catalog}
    packet_input = json.dumps([1, protocol["benchmark_id"], inputs, review_id], sort_keys=True)
    packet_id = sha256(packet_input.encode("utf-8")).hexdigest()
    cases = {}
    for profile in protocol["profiles"]:
        profile_id = profile["id"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", profile_id):
            raise ValueError(f"{profile_id!r}: unsafe profile filename")
        decisions = [
            (row["game_id"], "feedback", "1" if row["reaction"] == "like" else "0")
            for row in profile["feedback"]
        ]
        for split in ("development", "holdout"):
            decisions.extend(
                (game_id, split, "1" if game_id in profile["relevant"][split] else "0")
                for game_id in protocol["splits"][split]
            )
        rows = []
        for game_id, split, reference in decisions:
            game = by_id[game_id]
            identifier = sha256(f"{packet_id}/{profile_id}/{game_id}".encode()).hexdigest()[:16]
            rows.append(Case(
                f"r-{identifier}", game_id, split, reference,
                game["title"], game["description"], game["how_to_play"],
            ))
        cases[profile_id] = sorted(rows, key=lambda row: row.case_id)
    manifest = {
        "format_version": 1,
        "review_id": review_id,
        "packet_id": packet_id,
        "files": {f"{profile_id}.csv": len(rows) for profile_id, rows in cases.items()},
    }
    return manifest, protocol["profiles"], cases


def _write_entry(archive: ZipFile, name: str, data: str | bytes) -> None:
    entry = ZipInfo(name)
    entry.compress_type = ZIP_DEFLATED
    archive.writestr(entry, data)


def write_packet(benchmark: Path, review_id: str, output: Path) -> dict:
    if output.suffix.lower() != ".zip":
        raise ValueError("use a .zip path for the blind packet")
    manifest, profiles, cases = review_cases(benchmark, review_id)
    guide = [
        "# Независимая разметка релевантности",
        "",
        "Все карточки вымышлены. Для каждого CSV применяйте только правило указанного профиля.",
        "Читайте описание и инструкцию. Порядок строк произвольный.",
        "До отправки ответов работайте только с файлами этого пакета.",
        "",
        "В relevance укажите 1, если описанное действие отвечает правилу, или 0, если решающего признака нет.",
        "Если текст допускает обе трактовки, укажите ? и объясните сомнение в note.",
        "Для 0 и 1 скопируйте короткий фрагмент из описания или инструкции в evidence.",
        "В note можно указать, какое условие правила выполнено или отсутствует.",
        "Верните заполненные CSV и packet.json. Незавершённые строки можно оставить пустыми.",
        "",
    ]
    for profile in profiles:
        guide.extend([
            f"## {profile['id']}.csv",
            "",
            profile["interest"],
            "",
            f"Подходит. {profile['rules']['include']}",
            "",
            f"Не подходит. {profile['rules']['exclude']}",
            "",
        ])
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / output.name
        with ZipFile(staged, "w", compression=ZIP_DEFLATED) as archive:
            _write_entry(archive, "README.md", "\n".join(guide))
            _write_entry(archive, "packet.json", json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
            for profile_id, rows in cases.items():
                with StringIO(newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=COLUMNS, lineterminator="\n")
                    writer.writeheader()
                    writer.writerows(case.visible_fields() for case in rows)
                    _write_entry(archive, f"{profile_id}.csv", stream.getvalue().encode("utf-8-sig"))
        staged.replace(output)
    return manifest


def _read_answers(path: Path, expected: dict[str, Case]) -> dict[str, dict]:
    if not path.exists():
        return {}
    answers = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != list(COLUMNS):
            raise ValueError(f"{path.name}: unexpected response columns")
        for row in reader:
            case_id = row["case_id"]
            case = expected.get(case_id)
            source = f"{path.name}:{reader.line_num}"
            if None in row or None in row.values() or case is None or case_id in answers:
                raise ValueError(f"{source}: invalid or repeated case ID")
            if any(row[key] != value for key, value in case.visible_fields().items()):
                raise ValueError(f"{source}: card fields differ from the blind packet")
            decision = row["relevance"].strip()
            evidence = row["evidence"].strip()
            note = row["note"].strip()
            if decision not in ("", "0", "1", "?"):
                raise ValueError(f"{source}: use 0, 1, ?, or an empty cell")
            if evidence and all(evidence not in text for text in (case.description, case.how_to_play)):
                raise ValueError(f"{source}: evidence must be copied from description or instructions")
            if decision in ("0", "1") and not evidence:
                raise ValueError(f"{source}: a binary decision requires a text excerpt")
            if decision == "?" and not (evidence or note):
                raise ValueError(f"{source}: explain the uncertainty in a note or excerpt")
            answers[case_id] = {"decision": decision, "evidence": evidence, "note": note}
    return answers


def _agreement(pairs: Counter, expected: int) -> dict:
    binary = sum(pairs[a, b] for a in "01" for b in "01")
    matched = sum(pairs[label, label] for label in "01")
    marginal = sum(
        sum(pairs[label, b] for b in "01") * sum(pairs[a, label] for a in "01")
        for label in "01"
    )
    denominator = binary**2 - marginal
    uncertain = sum(pairs[label, "?"] for label in "01")
    return {
        "expected": expected,
        "binary": binary,
        "uncertain": uncertain,
        "pending": expected - binary - uncertain,
        "agreements": matched,
        "disagreements": binary - matched,
        "raw_agreement": matched / binary if binary else None,
        "cohen_kappa": (matched * binary - marginal) / denominator if denominator else None,
    }


def compare_responses(benchmark: Path, review_id: str, directory: Path) -> dict:
    manifest, _, cases = review_cases(benchmark, review_id)
    if json.loads((directory / "packet.json").read_text(encoding="utf-8")) != manifest:
        raise ValueError("responses do not belong to this version of the review packet")
    overall = Counter()
    grouped = {split: Counter() for split in ("feedback", "development", "holdout")}
    by_profile = {}
    issues = []
    for profile_id, rows in cases.items():
        answers = _read_answers(directory / f"{profile_id}.csv", {row.case_id: row for row in rows})
        counts = Counter()
        for row in rows:
            response = answers.get(row.case_id, {})
            decision = response.get("decision", "")
            key = row.reference, decision
            counts[key] += 1
            grouped[row.split][key] += 1
            if decision and decision != row.reference:
                issues.append({
                    "profile_id": profile_id, "game_id": row.game_id, "split": row.split,
                    "reference": row.reference, **response,
                })
        overall.update(counts)
        by_profile[profile_id] = _agreement(counts, len(rows))
    return {
        "packet_id": manifest["packet_id"],
        "review_id": review_id,
        "overall": _agreement(overall, sum(overall.values())),
        "by_split": {split: _agreement(counts, sum(counts.values())) for split, counts in grouped.items()},
        "by_profile": by_profile,
        "cases_for_adjudication": issues,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", type=Path, default=BENCHMARK)
    parser.add_argument("--review-id", default="r2", help="Pseudonym identifying this packet")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--packet", type=Path, help="Write the blind ZIP packet")
    modes.add_argument("--responses", type=Path, help="Compare a directory of returned CSVs")
    args = parser.parse_args()
    try:
        if args.packet:
            result = write_packet(args.benchmark, args.review_id, args.packet)
        else:
            result = compare_responses(args.benchmark, args.review_id, args.responses)
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as error:
        parser.exit(1, f"Benchmark review failed: {error}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
