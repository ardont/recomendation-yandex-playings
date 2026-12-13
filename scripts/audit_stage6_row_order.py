"""Reconcile the archived Stage 6 metrics without re-evaluating its seen holdout."""

import argparse
from pathlib import Path
from statistics import mean

from scripts.stage7_protocol import create_json, digest
from src.recommender.io import read_json


def audit(path):
    results = read_json(path)
    if results["evaluation"] != "exploratory_seen_ranking_holdout" or results["synthetic"] is not True:
        raise ValueError("This audit expects the archived Stage 6 synthetic ranking run")
    profiles = {case["case_id"] for case in results["cases"] if not case["case_id"].startswith("session-")}
    by_case = {(row["case"], row["model"]): row for row in results["runs"]}
    comparisons = []
    for profile in sorted(profiles):
        fixed, reordered = (by_case[profile, model] for model in ("M3", "M4"))
        row = {"profile": profile}
        for model, result in (("M3", fixed), ("M4", reordered)):
            row[model] = {"first_feed": result["source_feeds"][0], "p_at_5": result["precision_at_5"],
                          "ndcg_at_5": result["ndcg_at_5"],
                          "relevant_in_top_5": len(set(result["top_10"][:5]) & set(result["relevant_ids"]))}
        row["delta_ndcg_at_5"] = reordered["ndcg_at_5"] - fixed["ndcg_at_5"]
        row["delta_p_at_5"] = reordered["precision_at_5"] - fixed["precision_at_5"]
        comparisons.append(row)
    session = {name: by_case["session-during", name]["ndcg_at_5"] for name in ("M1", "M3", "M4")}
    return {
        "source_sha256": digest(path), "evaluation": "archived_stage6_synthetic", "profiles": len(profiles),
        "precision_delta": mean(row["delta_p_at_5"] for row in comparisons),
        "ndcg_delta": mean(row["delta_ndcg_at_5"] for row in comparisons),
        "ndcg_loss_cases": sum(row["delta_ndcg_at_5"] < 0 for row in comparisons),
        "ndcg_loss_with_first_feed_displaced": sum(
            row["delta_ndcg_at_5"] < 0 and row["M3"]["first_feed"] != row["M4"]["first_feed"] for row in comparisons
        ),
        "session_shift_ndcg_at_5": session, "paired": comparisons,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/experiments/stage6/results.json"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    create_json(args.output, audit(args.source))


if __name__ == "__main__":
    main()
