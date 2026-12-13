"""Create bounded Steam review samples from per-app CSVs or the UCSD research stream."""

import argparse
import ast
import csv
import gzip
import hashlib
import heapq
import io
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from scripts.fetch_external_research import REGISTRY, digest, open_https

UCSD_SOURCE = "ucsd-reviews"
CSV_SOURCE = "mendeley-steam-2020-24"
POLARITIES = ("positive", "negative", "unknown")
MAX_UNCOMPRESSED = 64 * 1024 * 1024
MAX_RECORD = 2 * 1024 * 1024


def key(text):
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")


def clean(text):
    text = re.sub(r"https?://\S+|www\.\S+|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[redacted]", text)
    text = re.sub(r"(?<!\w)@[\w.-]{2,}|(?<!\w)\+?\d[\d.() -]{6,}\d(?!\w)", "[redacted]", text)
    return " ".join(text.split())[:1500]


def remove_author_mention(text, author):
    if not isinstance(author, str) or not author.strip():
        return text
    pattern = rf"(?<!\w){re.escape(author.strip())}(?!\w)"
    return re.sub(pattern, "[redacted]", text, flags=re.IGNORECASE)


def sentiment(value):
    label = str(value or "").strip().casefold()
    if label in {"true", "1", "positive", "recommended", "yes"}:
        return "positive"
    if value is False or value == 0 or label in {"false", "0", "negative", "not recommended", "no"}:
        return "negative"
    return "unknown"


def posted_on(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.removeprefix("Posted ").rstrip("."), "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


class GameSample:
    def __init__(self):
        self.seen = set()
        self.groups = {label: [] for label in POLARITIES}

    def add(self, text, label, language, date, seed, capacity):
        text = clean(text)
        if len(text) < 20:
            return
        signature = key(text.casefold())
        if signature in self.seen:
            return
        self.seen.add(signature)
        item = (-key(f"{seed}:{signature}"), signature, text, language, label, date)
        bucket = self.groups[label]
        if len(bucket) < capacity:
            heapq.heappush(bucket, item)
        elif item > bucket[0]:
            heapq.heapreplace(bucket, item)

    def select(self, limit):
        ranked = {label: sorted(items) for label, items in self.groups.items() if items}
        selected = []
        while ranked and len(selected) < limit:
            for label in list(ranked):
                if len(selected) >= limit:
                    break
                selected.append(ranked[label].pop())
                if not ranked[label]:
                    del ranked[label]
        return selected


def csv_games(args, report):
    files = [path for path in args.input.rglob("*.csv") if re.fullmatch(r"[0-9]+(?:_[0-9]+)?", path.stem)]
    files.sort(key=lambda path: (key(args.seed + path.stem), str(path)))
    selected = {}
    for path in files:
        selected.setdefault(path.stem.split("_")[0], path)
        if len(selected) >= args.max_games:
            break
    for game_id, path in selected.items():
        game = GameSample()
        try:
            with path.open(encoding="utf-8-sig", errors="replace", newline="") as source:
                rows = csv.DictReader(source)
                for name in (args.review_column, args.rating_column, args.language_column):
                    if name and name not in (rows.fieldnames or []):
                        raise ValueError(f"missing column: {name}")
                for index, row in enumerate(rows):
                    if index >= args.max_rows_per_file:
                        break
                    language = (row.get(args.language_column) or "").casefold() if args.language_column else ""
                    if not args.languages or language in args.languages:
                        game.add(row.get(args.review_column) or "", sentiment(row.get(args.rating_column)),
                                 language or None, None, args.seed, args.per_game)
        except (OSError, ValueError, csv.Error) as error:
            report["errors"].append({"game_id": game_id, "error": str(error)})
            continue
        report["eligible_rows"] += len(game.seen)
        yield game_id, game


def ucsd_games(args, report, url):
    budget = args.max_mib * 1024 * 1024
    with open_https(url) as response:
        length = response.headers.get("Content-Length")
        if length and int(length) > budget:
            raise ValueError("review archive exceeds download budget")
        raw = response.read(budget + 1)
    if len(raw) > budget or (length and len(raw) != int(length)):
        raise ValueError("review archive exceeds budget or transfer is incomplete")

    # The gzip includes public account fields. Only anonymous review fields reach the output.
    report["download"] = {"url": url, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    games = defaultdict(GameSample)
    consumed = 0
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as archive:
        for line_no, line in enumerate(iter(lambda: archive.readline(MAX_RECORD + 1), b""), 1):
            consumed += len(line)
            if consumed > MAX_UNCOMPRESSED or len(line) > MAX_RECORD:
                raise ValueError("decompressed review input exceeds budget")
            try:
                entry = ast.literal_eval(line.decode("utf-8"))
                author = entry.get("user_id")
                for row in entry.get("reviews", ()):
                    game_id = str(row.get("item_id", ""))
                    text = row.get("review")
                    if isinstance(text, str) and re.fullmatch(r"[1-9][0-9]*", game_id):
                        games[game_id].add(remove_author_mention(text, author), sentiment(row.get("recommend")),
                                           None, posted_on(row.get("posted")), args.seed, args.per_game)
            except (ValueError, SyntaxError, UnicodeError, AttributeError, RecursionError) as error:
                report["errors"].append({"line": line_no, "error": type(error).__name__})
    report["eligible_rows"] = sum(len(game.seen) for game in games.values())
    report["eligible_games"] = sum(bool(game.seen) for game in games.values())
    balanced = [game_id for game_id, game in games.items()
                if len(game.seen) >= args.per_game and game.groups["positive"] and game.groups["negative"]]
    balanced.sort(key=lambda game_id: (key(f"{args.seed}:{game_id}"), game_id))
    return ((game_id, games[game_id]) for game_id in balanced[:args.max_games])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, nargs="?", help="Directory with selected per-app Mendeley CSV files")
    parser.add_argument("--stream-source", choices=(UCSD_SOURCE,))
    parser.add_argument("--license-note", help="Reviewed UCSD terms and citation for local research")
    parser.add_argument("--max-mib", type=int, default=8, help="Compressed transfer limit for the UCSD stream")
    parser.add_argument("--out", type=Path, default=Path("data/raw/external/steam_review_sample.jsonl"))
    parser.add_argument("--review-column")
    parser.add_argument("--rating-column")
    parser.add_argument("--language-column")
    parser.add_argument("--languages", nargs="*", default=[])
    parser.add_argument("--max-games", type=int, default=300)
    parser.add_argument("--per-game", type=int, default=20)
    parser.add_argument("--max-rows-per-file", type=int, default=50000)
    parser.add_argument("--seed", default="stage7")
    args = parser.parse_args()
    if (args.input is None) == (args.stream_source is None):
        parser.error("choose a CSV directory or --stream-source")
    if args.input and (not args.input.is_dir() or not args.review_column or (args.languages and not args.language_column)):
        parser.error("CSV mode requires an input directory, --review-column and a language column when filtering")
    if args.stream_source and (not args.license_note or args.languages):
        parser.error("stream mode requires a license note and has no language labels")
    if min(args.max_games, args.max_rows_per_file, args.max_mib) < 1 or args.per_game < 3:
        parser.error("positive bounds and at least three review slots per game required")
    if not args.out.resolve().is_relative_to((Path.cwd() / "data/raw").resolve()):
        parser.error("output must be in data/raw")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    source_id = args.stream_source or CSV_SOURCE
    source = json.loads(REGISTRY.read_text(encoding="utf-8"))[source_id]
    report = {
        "source": source_id, "landing": source["landing"], "license_record": args.license_note or source["license"],
        "selected_games": 0, "eligible_rows": 0, "errors": [], "seed": args.seed, "per_game": args.per_game,
    }
    records = ucsd_games(args, report, source["url"]) if args.stream_source else csv_games(args, report)
    counts = Counter()
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.out.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            for game_id, game in records:
                selected = game.select(args.per_game)
                report["selected_games"] += bool(selected)
                for _, signature, text, language, label, date in selected:
                    row = {
                        "item_id": f"steam:{game_id}", "source": source_id, "source_url": source["landing"],
                        "review_ref": f"{signature:016x}", "text": text, "language": language,
                        "posted_on": date, "overall_sentiment": label, "weak_label": True,
                    }
                    output.write(json.dumps(row, ensure_ascii=False) + "\n")
                    counts[label] += 1
            output.close()
            temporary.replace(args.out)
        finally:
            temporary.unlink(missing_ok=True)
    report.update({"sampled_reviews": sum(counts.values()), "overall_sentiment_counts": dict(counts), "sha256": digest(args.out)})
    args.out.with_suffix(".report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "errors"}, ensure_ascii=False))
    return 0 if counts else 2


if __name__ == "__main__":
    raise SystemExit(main())
