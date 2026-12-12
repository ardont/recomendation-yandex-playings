#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
python_bin="${CAROUSEL_PYTHON:-.venv/bin/python}"
work_dir="${CAROUSEL_WORK_DIR:-.cache/stage6}"
output="${1:-$work_dir/results}"
snapshot="dc66ede0d7cefe0c18fd9621ea4e8faed9367cbb"
benchmark="$work_dir/evaluation-data/data/benchmarks/extended"
encoder_args=(--catalog "$benchmark/catalog.json" --cache "$work_dir/embeddings.sqlite")
if [[ "${CAROUSEL_OFFLINE:-0}" == 1 ]]; then
    encoder_args+=(--offline)
fi

if ! git cat-file -e "$snapshot^{commit}" 2>/dev/null; then
    git fetch origin work/evaluation-data
fi
mkdir -p "$work_dir/evaluation-data"
git archive "$snapshot" data/benchmarks/extended | tar -x -C "$work_dir/evaluation-data"

taxonomy="$work_dir/taxonomy"
features="$work_dir/extended_features.jsonl"
"$python_bin" -m src.taxonomy --threshold 0.50 --output "$taxonomy" "${encoder_args[@]}"
prepare_args=(--taxonomy "$taxonomy/taxonomy.json" --taxonomy-features "$taxonomy/game_features.jsonl")
"$python_bin" -m src.recommender.prepare "${prepare_args[@]}" "${encoder_args[@]}" --output "$features"
"$python_bin" scripts/evaluate_carousels.py --benchmark "$benchmark" --features "$features" --output "$output"
"$python_bin" scripts/plot_carousels.py --directory "$output"
