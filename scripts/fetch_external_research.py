"""Download selected research files or a bounded Steam metadata sample under data/raw."""

import argparse
import hashlib
import json
import re
import shutil
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

REGISTRY = Path(__file__).resolve().parents[1] / "data/fixtures/acquisition/external_sources.json"
USER_AGENT = "ResearchDatasetAcquisition/1.0"
STEAM_VIEWER = "https://datasets-server.huggingface.co"
STEAM_FIELDS = ("AppID", "Name", "Release date", "About the game", "Categories", "Genres", "Tags")


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def require_https(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.username is not None or not parts.hostname:
        raise ValueError("a credential-free HTTPS URL is required")


class HttpsRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require_https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_https(url):
    require_https(url)
    opener = build_opener(HttpsRedirect())
    return opener.open(Request(url, headers={"User-Agent": USER_AGENT}), timeout=30)


def manifest_path(dest):
    return dest.with_name(f"{dest.name}.manifest.json")


def download(url, dest, max_bytes, *, revision=None):
    if dest.exists():
        if dest.stat().st_size > max_bytes:
            raise ValueError("existing file exceeds budget")
        record_path = manifest_path(dest)
        if record_path.is_file():
            record = json.loads(record_path.read_text(encoding="utf-8"))
            if record.get("revision") != revision or record.get("sha256") != digest(dest):
                raise ValueError("existing file does not match the requested revision or manifest checksum")
            return
    with open_https(url) as response:
        size = response.headers.get("Content-Length")
        if size and int(size) > max_bytes:
            raise ValueError("remote file exceeds budget")
        with NamedTemporaryFile(dir=dest.parent, delete=False) as output:
            temporary = Path(output.name)
            try:
                count = 0
                for chunk in iter(lambda: response.read(64 * 1024), b""):
                    count += len(chunk)
                    if count > max_bytes:
                        raise ValueError("download exceeds budget")
                    output.write(chunk)
                if size is not None and count != int(size):
                    raise ValueError("incomplete download")
                output.close()
                temporary.replace(dest)
            finally:
                temporary.unlink(missing_ok=True)


def read_json_url(url, max_bytes):
    with open_https(url) as response:
        raw = response.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("source response exceeds remaining budget")
        return json.loads(raw), len(raw), response.headers.get("X-Revision")


def steam_viewer_sample(repo, dest, revision, slices, rows_per_slice, budget):
    if dest.is_file():
        existing = json.loads(dest.read_text(encoding="utf-8"))
        if (existing["repo_id"], existing["revision"], existing["slices"], existing["rows_per_slice"]) != (
                repo, revision, slices, rows_per_slice) or existing["downloaded_bytes"] > budget:
            raise ValueError("cached viewer sample has a different revision or budget")
        return
    hub = f"https://huggingface.co/api/datasets/{repo}"
    info, used, _ = read_json_url(hub, min(budget, 128 * 1024))
    if info.get("sha") != revision or info.get("cardData", {}).get("license") != "mit":
        raise ValueError("viewer source revision or MIT declaration changed")
    sizes, received, _ = read_json_url(f"{STEAM_VIEWER}/size?{urlencode({'dataset': repo})}", budget - used)
    used += received
    split = next(row for row in sizes["size"]["splits"] if (row["config"], row["split"]) == ("default", "train"))
    total = split["num_rows"]
    if total < slices * rows_per_slice:
        raise ValueError("requested sample is larger than the split")
    offsets = [(2 * n + 1) * total // (2 * slices) - rows_per_slice // 2 for n in range(slices)]
    rows = []
    for offset in offsets:
        time.sleep(1)
        query = urlencode({"dataset": repo, "config": "default", "split": "train", "offset": offset, "length": rows_per_slice})
        page, received, served_revision = read_json_url(f"{STEAM_VIEWER}/rows?{query}", budget - used)
        used += received
        if served_revision != revision:
            raise ValueError("viewer did not serve the requested pinned dataset revision")
        if page.get("num_rows_total") != total or len(page["rows"]) != rows_per_slice:
            raise ValueError("viewer returned an incomplete sample or changed split")
        for entry in page["rows"]:
            game = {key: entry["row"][key] for key in STEAM_FIELDS}
            rows.append({**game, "row_index": entry["row_idx"], "source_split": "train"})
    result = {
        "repo_id": repo, "revision": revision, "slices": slices, "rows_per_slice": rows_per_slice,
        "source_rows": total, "offsets": offsets, "downloaded_bytes": used, "rows": rows,
    }
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=dest.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(result, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.close()
            temporary.replace(dest)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    sources = json.loads(REGISTRY.read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=sorted(sources))
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--license-reviewed", action="store_true")
    parser.add_argument("--license-note", help="Non-secret record of reviewed terms and attribution")
    parser.add_argument("--out", type=Path, default=Path("data/raw/external"))
    parser.add_argument("--max-mib", type=int, default=256)
    parser.add_argument("--file", help="Exact registered Hugging Face file")
    parser.add_argument("--revision", help="Full Hugging Face revision SHA")
    source_option = parser.add_mutually_exclusive_group()
    source_option.add_argument("--local-file", type=Path, help="File obtained from a reviewed landing page")
    source_option.add_argument("--viewer-slices", type=int, help="Sample Steam metadata from the publisher's dataset viewer")
    parser.add_argument("--rows-per-slice", type=int, default=40)
    args = parser.parse_args()

    if args.list:
        print(json.dumps(sources, indent=2, ensure_ascii=False))
        return 0
    if not args.source or not args.license_reviewed or not args.license_note or args.max_mib <= 0:
        parser.error("source, license review/note and byte budget required")
    if not args.out.resolve().is_relative_to((Path.cwd() / "data/raw").resolve()):
        parser.error("output must be inside gitignored data/raw")
    if args.revision and not re.fullmatch(r"[a-f0-9]{40}", args.revision):
        parser.error("expected a full SHA-1 revision")
    source = sources[args.source]
    directory = args.out / args.source
    directory.mkdir(parents=True, exist_ok=True)
    budget = args.max_mib * 1024 * 1024
    if args.local_file:
        local = args.local_file
        if not local.is_file() or local.stat().st_size > budget:
            parser.error("manual file missing or over budget")
        dest = directory / local.name
        if local.resolve() != dest.resolve():
            if dest.exists() and digest(dest) != digest(local):
                parser.error("destination exists with different checksum")
            if not dest.exists():
                shutil.copyfile(local, dest)
    elif args.viewer_slices is not None:
        if (not source.get("viewer_repo_id") or not args.revision or not 1 <= args.viewer_slices <= 30
                or not 1 <= args.rows_per_slice <= 100):
            parser.error("choose a Steam viewer source, pinned revision, up to 30 slices and up to 100 rows per slice")
        dest = directory / f"metadata-{args.revision[:12]}-{args.viewer_slices}x{args.rows_per_slice}.json"
        steam_viewer_sample(source["viewer_repo_id"], dest, args.revision, args.viewer_slices, args.rows_per_slice, budget)
    elif source["method"] == "https":
        dest = directory / source["file"]
        download(source["url"], dest, budget)
    elif source["method"] == "hf":
        if not args.revision or args.file != source["file"]:
            parser.error("choose the exact registered Hugging Face file and full revision SHA")
        dest = directory / Path(args.file).name
        download(f"https://huggingface.co/datasets/{source['repo_id']}/resolve/{args.revision}/{args.file}", dest, budget,
                 revision=args.revision)
    elif source["method"] == "kaggle":
        print(f"Inspect: kaggle datasets files -d {source['slug']}")
        print("Use --local-file for a reviewed file. Steam metadata also supports --viewer-slices.")
        return 2
    else:
        print(f"Select one file from {source['landing']} and use --local-file.")
        return 2

    manifest = {
        "source": args.source, "landing": source["landing"], "license_record": args.license_note,
        "file": dest.name, "bytes": dest.stat().st_size, "sha256": digest(dest),
        "revision": args.revision, "purpose": source["purpose"],
    }
    manifest_path(dest).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
