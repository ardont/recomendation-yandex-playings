"""Freeze a family split and blinded target judgments before running Stage 7."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path
from urllib.parse import urlsplit

from src.enrichment.pipeline import _manifest
from src.ingestion.validation import MIN_REAL_GAMES
from src.recommender.io import read_json, read_jsonl
from src.taxonomy.embeddings import MODEL_VERSION
from src.taxonomy.induction import json_hash


CARD_BUDGET = 10
SPLITS = ("feedback", "development", "holdout")


@dataclass(frozen=True)
class Snapshot:
    manifest_hash: str
    snapshot_id: str
    synthetic: bool
    catalog: list
    features: list
    evidence: list
    taxonomy_hash: str


def digest(path):
    with Path(path).open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def create_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with path.open("x", encoding="utf-8") as file:
        file.write(payload)


def yandex_app(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    match = re.fullmatch(r"/games/app/(?:[^/]+-)?([1-9]\d*)/?", parts.path)
    if parts.scheme == "https" and host in {"yandex.ru", "yandex.com"} and match:
        return match[1]
    return None


def load_snapshot(path, *, fixture=False, split_only=None):
    path = Path(path).resolve(strict=True)
    manifest = _manifest(path)
    expected_kind = "synthetic" if fixture else "authorized"
    if manifest["source_kind"] != expected_kind:
        raise ValueError(f"Expected an enrichment snapshot with source_kind={expected_kind}")
    catalog = read_json(path / "catalog_ml.json")
    all_ids = {row["game_id"] for row in catalog}
    if len(catalog) != manifest["games"] or len(all_ids) != len(catalog):
        raise ValueError("Catalog size or game IDs disagree with the enrichment manifest")
    if any(row.get("synthetic") is not fixture for row in catalog):
        raise ValueError("Mixed catalog provenance")
    if not fixture:
        app_ids = [yandex_app(row["source_url"]) for row in catalog]
        if None in app_ids or len(set(app_ids)) != len(app_ids) or len(app_ids) < MIN_REAL_GAMES:
            raise ValueError("Expected at least 30 different canonical Yandex Games app cards")
    if split_only is not None and not set(split_only) <= all_ids:
        raise ValueError("Split contains games outside the snapshot")
    ids = all_ids if split_only is None else set(split_only)
    features = read_jsonl(path / "game_features.jsonl")
    evidence = read_jsonl(path / "game_evidence.jsonl")
    for rows in (features, evidence):
        if {row["game_id"] for row in rows} != all_ids or len(rows) != len(catalog):
            raise ValueError("Every catalog game needs one aligned feature and sidecar row")
        if any(row.get("synthetic") is not fixture for row in rows):
            raise ValueError("Feature/sidecar provenance disagrees with catalog")
    if (manifest["configuration"]["model_version"] != MODEL_VERSION
        or any(row.get("semantic_model_version") != MODEL_VERSION for row in features)):
        raise ValueError("Snapshot requires the frozen MiniLM model version")
    versions = {row["taxonomy_version"] for row in (*features, *evidence)}
    if versions != {manifest["configuration"]["taxonomy_version"]}:
        raise ValueError("Snapshot contains incompatible taxonomy versions")
    return Snapshot(digest(path / "manifest.json"), manifest["snapshot_id"], fixture,
                    [row for row in catalog if row["game_id"] in ids],
                    [row for row in features if row["game_id"] in ids],
                    [row for row in evidence if row["game_id"] in ids],
                    manifest["configuration"]["taxonomy_sha256"])


def split_games(catalog, families, seed):
    ids = [row["game_id"] for row in catalog if row["game_id"] in families]
    if set(ids) != families.keys() or any(not isinstance(key, str) or not key.strip() for key in families.values()):
        raise ValueError("Use a nonempty family ID for each selected snapshot game")
    groups = defaultdict(list)
    for game_id in ids:
        groups[families[game_id]].append(game_id)
    if len(groups) < 3:
        raise ValueError("Need distinct families for feedback, development and holdout")

    def priority(family):
        return -len(groups[family]), sha256(f"{seed}\0{family}".encode()).digest()

    targets = dict(zip(SPLITS, (.20, .40, .40), strict=True))
    assigned = {split: set() for split in SPLITS}
    for family in sorted(groups, key=priority):
        target = min(SPLITS, key=lambda split: (len(assigned[split]) + len(groups[family])) / targets[split])
        assigned[target].update(groups[family])
    if len(assigned["feedback"]) < 1 or min(len(assigned[key]) for key in SPLITS[1:]) < CARD_BUDGET:
        raise ValueError("Family allocation needs feedback and ten judged candidates in each evaluation split")
    return {key: [game_id for game_id in ids if game_id in assigned[key]] for key in SPLITS}


def _strings(values):
    return (isinstance(values, list) and all(isinstance(value, str) and value.strip() for value in values)
            and len(values) == len(set(values)))


def validate_cases(cases, feedback):
    if not isinstance(cases, list) or not cases:
        raise ValueError("Expect predefined ranking scenarios")
    ids = [case.get("id") for case in cases]
    profiles = [case.get("profile_id") for case in cases]
    if not _strings(ids) or not _strings(list(dict.fromkeys(profiles))) or len(set(profiles)) < 3:
        raise ValueError("Expect unique scenario IDs and at least three editorial profiles")
    if not any(case.get("context", {}).get(key) for case in cases for key in ("goal", "theme")):
        raise ValueError("Include at least one scenario with an explicit session goal or theme")
    if not any(not any(case.get("context", {}).values()) for case in cases):
        raise ValueError("Include a scenario with the ordinary long-term profile")
    for case in cases:
        if not isinstance(case.get("intent"), str) or not case["intent"].strip():
            raise ValueError(f"{case['id']}: write the intended gameplay for blinded review")
        if not _strings(case.get("reference_genres", [])):
            raise ValueError(f"{case['id']}: invalid reference genres")
        for field in ("profile", "session"):
            preferences = case.get(field, {})
            if not isinstance(preferences, dict) or set(preferences) - {"genres", "likes", "dislikes"}:
                raise ValueError(f"{case['id']}: invalid {field}")
            if any(not _strings(values) for values in preferences.values()):
                raise ValueError(f"{case['id']}: expected lists with unique text values")
            likes, dislikes = set(preferences.get("likes", ())), set(preferences.get("dislikes", ()))
            if likes & dislikes or (likes | dislikes) - set(feedback):
                raise ValueError(f"{case['id']}: reactions must come from the feedback families")
        context = case.get("context", {})
        if (set(context) - {"goal", "mood", "theme", "time_minutes"}
            or any(value is not None and not isinstance(value, str)
                   for key, value in context.items() if key != "time_minutes")):
            raise ValueError(f"{case['id']}: invalid session context")
        minutes = context.get("time_minutes")
        if minutes is not None and (type(minutes) is not int or minutes not in (5, 15, 30)):
            raise ValueError(f"{case['id']}: choose a supported Product time budget")


def freeze(snapshot, families, cases, tags, taxonomy, seed):
    if json_hash(taxonomy) != snapshot.taxonomy_hash:
        raise ValueError("Taxonomy differs from the frozen snapshot")
    if not _strings(tags) or not tags or set(tags) - {tag["id"] for tag in taxonomy["tags"]}:
        raise ValueError("Provide the original taxonomy IDs for aspect annotation")
    splits = split_games(snapshot.catalog, families, seed)
    validate_cases(cases, splits["feedback"])
    return {"schema": 1, "snapshot_id": snapshot.snapshot_id, "snapshot_manifest_sha256": snapshot.manifest_hash,
            "synthetic_fixture": snapshot.synthetic, "taxonomy_sha256": snapshot.taxonomy_hash,
            "seed": seed, "families": families, "splits": splits, "cases": cases, "tags": tags}


def verify_plan(plan, snapshot, taxonomy):
    if (snapshot.manifest_hash != plan["snapshot_manifest_sha256"] or snapshot.snapshot_id != plan["snapshot_id"]
        or snapshot.synthetic is not plan["synthetic_fixture"] or json_hash(taxonomy) != plan["taxonomy_sha256"]):
        raise ValueError("Snapshot or taxonomy changed after freezing the protocol")


def annotation_template(plan, split, kind):
    template = {"split": split, "kind": kind, "snapshot_id": plan["snapshot_id"],
                "annotation_kind": "synthetic_fixture" if plan["synthetic_fixture"] else "human_blinded"}
    if kind == "ranking":
        rows = {case["id"]: dict.fromkeys(plan["splits"][split]) for case in plan["cases"]}
    else:
        rows = {game_id: dict.fromkeys(plan["tags"], "unreviewed") for game_id in plan["splits"][split]}
    return {**template, "labels": rows}


def reviewer_packet(snapshot, plan, split, taxonomy):
    ids = set(plan["splits"][split])
    cards = {row["game_id"]: {key: row.get(key) for key in ("title", "description", "how_to_play")}
             for row in snapshot.catalog if row["game_id"] in ids}
    intents = {row["id"]: row["intent"] for row in plan["cases"]}
    tags = {row["id"]: row["definition"] for row in taxonomy["tags"] if row["id"] in plan["tags"]}
    return {"snapshot_id": snapshot.snapshot_id, "split": split, "games": cards,
            "ranking_intents": intents, "aspect_definitions": tags}


def validate_annotations(plan, path, split, kind):
    data = read_json(path)
    expected = annotation_template(plan, split, kind)
    if any(data.get(key) != value for key, value in expected.items() if key != "labels"):
        raise ValueError(f"Wrong snapshot, split or annotation provenance for {kind}/{split}")
    labels = data["labels"]
    keys = expected["labels"]
    if labels.keys() != keys.keys() or any(row.keys() != keys[key].keys() for key, row in labels.items()):
        raise ValueError(f"Incomplete or foreign annotation IDs in {kind}/{split}")
    if kind == "ranking":
        if any(type(grade) is not int or not 0 <= grade <= 3 for row in labels.values() for grade in row.values()):
            raise ValueError("Each ranking scenario requires explicit grades 0–3 for every candidate")
    elif any(value is not None and (type(value) is not int or value not in (0, 1))
             for row in labels.values() for value in row.values()):
        raise ValueError("Aspect labels must be 0, 1 or null (unknown)")
    elif not any(1 in row.values() for row in labels.values()):
        raise ValueError("Aspect judgments need reviewed positives as well as unknowns")
    return labels


def seal(plan_path, annotation_dir):
    plan = read_json(plan_path)
    families = plan["families"]
    flat = [game_id for split in SPLITS for game_id in plan["splits"][split]]
    if len(flat) != len(set(flat)) or set(flat) != families.keys():
        raise ValueError("The study plan must assign each selected game to exactly one split")
    assigned = [{families[game_id] for game_id in plan["splits"][split]} for split in SPLITS]
    if len(set().union(*assigned)) != sum(map(len, assigned)):
        raise ValueError("A game family crosses study splits")
    if any(len(plan["splits"][key]) < CARD_BUDGET for key in SPLITS[1:]):
        raise ValueError("Each evaluation split must support the fixed budget")
    validate_cases(plan["cases"], plan["splits"]["feedback"])
    locks = {}
    for split in SPLITS[1:]:
        for kind in ("ranking", "aspects"):
            filename = f"{kind}-{split}.json"
            path = annotation_dir / filename
            validate_annotations(plan, path, split, kind)
            locks[filename] = digest(path)
    return {"plan_sha256": digest(plan_path), "annotations": locks}


def locked_annotations(plan_path, seal_path, annotation_dir, split):
    plan = read_json(plan_path)
    lock = read_json(seal_path)
    if lock["plan_sha256"] != digest(plan_path):
        raise ValueError("The study plan changed after annotation freeze")
    results = {}
    for kind in ("ranking", "aspects"):
        name = f"{kind}-{split}.json"
        path = annotation_dir / name
        if digest(path) != lock["annotations"][name]:
            raise ValueError(f"Locked labels changed: {name}")
        results[kind] = validate_annotations(plan, path, split, kind)
    return plan, results
