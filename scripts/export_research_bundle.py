import argparse
import csv
import hashlib
import io
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data/experiments/stage5/benchmark_snapshot.json"
STAGE3 = "df06b9419712b313e8e536eb93972331e09945db"
STAGE4 = "ddd35190a1a74ccf4cccde4410441a4896ed6fd9"
DATA = "dc66ede0d7cefe0c18fd9621ea4e8faed9367cbb"
REPO = "https://github.com/ardont/recomendation-yandex-playings"
SEED = 11
POLICIES = ("diversity", "uncertainty")
MODELS = tuple(f"M{index}" for index in range(7))
MODEL_METRICS = ("precision_at_5", "relevant_cross_genre", "latency_median_ms", "latency_p95_ms")
FIXED_METRICS = ("precision_at_5", "ndcg_at_5", "recall_at_5", "ranking_latency_ms")
STEP_METRICS = ("precision_at_5", "ndcg_at_5")

INPUTS = {
    "stage3_json": (STAGE3, "data/experiments/stage3/ranking_results.json"),
    "stage3_csv": (STAGE3, "data/experiments/stage3/ranking_results.csv"),
    "base_json": (STAGE4, "data/experiments/stage4/exploration_results.json"),
    "base_csv": (STAGE4, "data/experiments/stage4/exploration_results.csv"),
    "extended_json": (STAGE4, "data/experiments/stage4/extended/exploration_results.json"),
    "extended_csv": (STAGE4, "data/experiments/stage4/extended/exploration_results.csv"),
    "taxonomy_json": (STAGE4, "data/experiments/stage4/taxonomy_refinement.json"),
    "taxonomy_csv": (STAGE4, "data/experiments/stage4/taxonomy_refinement.csv"),
    "catalog": (DATA, "data/fixtures/dev_catalog.json"),
    "extended_catalog": (DATA, "data/benchmarks/extended/catalog.json"),
}


def load_inputs():
    artifacts, sources = {}, {}
    for key, (revision, path) in INPUTS.items():
        blob = subprocess.check_output(["git", "show", f"{revision}:{path}"], cwd=ROOT)
        if path.endswith(".csv"):
            artifacts[key] = list(csv.DictReader(io.StringIO(blob.decode("utf-8-sig"))))
        else:
            artifacts[key] = json.loads(blob)
        sources[key] = {"url": f"{REPO}/blob/{revision}/{path}", "sha256": hashlib.sha256(blob).hexdigest()}
    return artifacts, sources


def check_csv(record, csv_row, fields):
    for field in fields:
        value = record[field]
        text = csv_row[field]
        if isinstance(value, (int, float)):
            matched = text != "" and float(text) == value
        elif isinstance(value, list):
            matched = "|".join(value) == text
        else:
            matched = ("" if value is None else value) == text
        if not matched:
            raise ValueError(f"JSON и CSV расходятся по полю {field}: {record}")


def select(row, fields):
    return {field: row[field] for field in fields}


def stage3(data, csv_rows, games):
    if data["synthetic"] is not True:
        raise ValueError("Для демо нужен синтетический Stage 3")
    summary = {
        row["model"]: row for row in data["aggregate_results"]
        if row["split"] == "holdout" and row["reactions"] == 5
    }
    csv_summary = {
        row["model"]: row for row in csv_rows
        if row["split"] == "holdout" and row["reactions"] == "5" and row["profile"] == "macro"
    }
    for model in MODELS:
        check_csv(summary[model], csv_summary[model], MODEL_METRICS)
    example, = [
        row for row in data["rank_changes"]
        if (row["model"], row["profile"], row["game_id"], row["before_reactions"], row["after_reactions"])
        == ("M6", "control", "dev-022", 0, 1)
    ]
    reaction, = data["feedback"][example["profile"]][:example["after_reactions"]]
    original, recommendation = games[reaction["game_id"]], games[example["game_id"]]
    if set(original["genres"]).intersection(recommendation["genres"]):
        raise ValueError("Пример должен связывать разные жанры")
    return {
        "game_count": data["game_count"], "holdout_count": len(data["candidate_order"]["holdout"]),
        "profile_count": len(data["feedback"]), "reactions": 5,
        "models": [select(summary[model], ("model", *MODEL_METRICS)) for model in MODELS],
        "transition": {
            "model": example["model"], "profile": example["profile"],
            "anchor": original, "reaction": reaction["reaction"], "recommendation": recommendation,
            "before": select(example["before"], ("rank", "score", "contributions")),
            "after": select(example["after"], ("rank", "score", "contributions")),
        },
    }


def stage4(data, csv_rows, games):
    protocol = data["protocol"]
    if data["synthetic"] is not True or set(protocol["query"]) | set(protocol["holdout"]) != games.keys():
        raise ValueError("Набор ID Stage 4 должен совпадать с синтетическим каталогом")
    checkpoints = data["checkpoints"]
    csv_index = {
        (row["experiment"], row["name"], row["profile"], row["seed"], int(row["interactions"])): row
        for row in csv_rows
    }
    summaries = {}
    for group, key, fields in (
        ("fixed_summary", "model", FIXED_METRICS), ("active_summary", "policy", STEP_METRICS),
    ):
        rows = [row for row in data[group] if row["interactions"] in checkpoints]
        for row in rows:
            check_csv(row, csv_index[group, row[key], "", "", row["interactions"]], fields)
        summaries[group] = [select(row, (key, "interactions", *fields)) for row in rows]

    profiles = [profile["id"] for profile in protocol["profiles"]]
    replay = {profile: {policy: [] for policy in POLICIES} for profile in profiles}
    for row in data["active_steps"]:
        policy, profile, step = row["policy"], row["profile"], row["interactions"]
        if policy not in POLICIES or row["seed"] != SEED:
            continue
        fields = ("query_game", "reaction", "top_5", *STEP_METRICS)
        check_csv(row, csv_index["active_steps", policy, profile, str(SEED), step], fields)
        replay[profile][policy].append(select(row, ("interactions", "selection", *fields)))
    for traces in replay.values():
        for rows in traces.values():
            if [row["interactions"] for row in rows] != list(range(1, max(checkpoints) + 1)):
                raise ValueError("В опубликованной траектории пропущен шаг")
    replay_games = {
        game_id for traces in replay.values() for rows in traces.values()
        for step in rows for game_id in (step["query_game"], *step["top_5"])
    }
    return {
        "id": data["benchmark"], "game_count": len(games), "holdout_count": len(data["holdout"]),
        "profile_count": len(profiles), "checkpoints": checkpoints, "base_model": data["base_model"],
        **summaries,
        "learning_speed": [
            select(row, ("policy", "complete", "mean_ndcg_first_10", "query_latency_ms"))
            for row in data["learning_speed"]
        ],
        "games": {key: games[key] for key in sorted(replay_games)},
        "replay": replay, "replay_seed": SEED,
    }


def taxonomy(data, csv_rows):
    metrics = ("precision", "recall", "f1")
    csv_micro = {(row["dataset"], row["variant"]): row for row in csv_rows if row["tag_id"] == "micro"}
    results = {}
    for dataset in ("legacy_test", "locked_stage3_holdout"):
        detail = data["datasets"][dataset]
        if not detail["synthetic"]:
            raise ValueError(f"{dataset}: ожидалась синтетическая выборка")
        results[dataset] = {"games": detail["games"], "variants": {}}
        for key in ("stage3", "per_tag_dev", "lexical_hybrid"):
            micro = detail["variants"][key]["micro"]
            check_csv(micro, csv_micro[dataset, key], metrics)
            results[dataset]["variants"][key] = select(micro, metrics)
    return results


def game_info(catalog):
    if any(game.get("synthetic") is not True for game in catalog):
        raise ValueError("Для публикации демо допустимы только синтетические карточки")
    return {game["game_id"]: select(game, ("game_id", "title", "genres")) for game in catalog}


def build():
    inputs, sources = load_inputs()
    if inputs["stage3_json"]["provenance"]["catalog_sha256"] != sources["catalog"]["sha256"]:
        raise ValueError("Каталог не соответствует опубликованному Stage 3")
    for data, catalog in (("base_json", "catalog"), ("extended_json", "extended_catalog")):
        if inputs[data]["provenance"]["sha256"]["catalog"] != sources[catalog]["sha256"]:
            raise ValueError(f"{catalog}: каталог не соответствует опубликованному Stage 4")
    original = game_info(inputs["catalog"])
    extended = game_info(inputs["extended_catalog"])
    return {
        "schema_version": 1,
        "synthetic": True,
        "simulated_reactions": True,
        "stage3": stage3(inputs["stage3_json"], inputs["stage3_csv"], original),
        "stage4": [
            stage4(inputs["base_json"], inputs["base_csv"], original),
            stage4(inputs["extended_json"], inputs["extended_csv"], extended),
        ],
        "taxonomy": taxonomy(inputs["taxonomy_json"], inputs["taxonomy_csv"]),
        "sources": sources,
    }


def main():
    parser = argparse.ArgumentParser(description="Собрать компактный снимок опубликованных экспериментов")
    parser.add_argument("--check", action="store_true", help="сверить снимок без записи")
    args = parser.parse_args()
    snapshot = json.dumps(build(), ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if args.check:
        if OUTPUT.read_bytes() != snapshot.encode("utf-8"):
            raise SystemExit("Снимок экспериментов отличается от опубликованных данных.")
    else:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(snapshot, encoding="utf-8")
    print(OUTPUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
