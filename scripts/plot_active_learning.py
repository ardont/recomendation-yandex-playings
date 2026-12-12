"""Render reproducible comparison figures from the stage 4 JSON files."""

import argparse
import json
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
POLICIES = {
    "exploitation": ("Релевантность", "#283D66", "o"),
    "random": ("Случайная", "#878E9D", "s"),
    "diversity": ("Разнообразие", "#087F72", "^"),
    "uncertainty": ("Неопределённость", "#B25E3C", "D"),
    "hybrid": ("Гибридная", "#6955A5", "P"),
}
TAXONOMY_NAMES = {
    "stage3": "Этап 3",
    "global_dev": "Общий порог",
    "per_tag_dev": "Пороги тегов",
    "definitions": "Новые определения",
    "positive_examples": "+ Положительные примеры",
    "contrastive": "+ Отрицательные примеры",
    "description": "Описания",
    "instructions": "Инструкции",
    "two_fields": "Свидетельства из двух полей",
    "lexical_hybrid": "Лексико-семантический гибрид",
}


def finish(figure, output, title, subtitle):
    figure.text(.035, .97, title, fontweight="bold", fontsize=17, va="top")
    figure.text(.035, .915, subtitle, fontsize=9.5, color="#58647A", va="top")
    figure.savefig(output, dpi=170, facecolor="white", metadata={"Software": "Matplotlib"})
    plt.close(figure)


def draw_active(data, path):
    fig, (curve, times) = plt.subplots(1, 2, figsize=(12, 4.6), gridspec_kw={"width_ratios": [1.42, 1]})
    fig.subplots_adjust(top=.80, bottom=.22, left=.075, right=.965, wspace=.37)
    summary = data["active_summary"]
    speed = {row["policy"]: row for row in data["learning_speed"]}
    for policy, (title, color, marker) in POLICIES.items():
        rows = [row for row in summary if row["policy"] == policy]
        curve.plot([row["interactions"] for row in rows], [row["ndcg_at_5"] for row in rows],
                   color=color, marker=marker, markersize=4.5, linewidth=1.9, label=title)
    curve.set(title="Качество на общем holdout", xlabel="Учтённые реакции", ylabel="Средний NDCG@5")
    curve.set_xticks(range(1, max(data["checkpoints"]) + 1))
    curve.set_ylim(max(0, math.floor(10 * min(row["ndcg_at_5"] for row in summary)) / 10 - .05), 1.04)
    curve.grid(axis="y")

    y = np.arange(len(POLICIES))
    labels = [title for title, _, _ in POLICIES.values()]
    colors = [color for _, color, _ in POLICIES.values()]
    p50 = [speed[key]["query_latency_ms"] for key in POLICIES]
    p95 = [speed[key]["query_latency_p95_ms"] for key in POLICIES]
    times.barh(y, p95, height=.58, color=colors, alpha=.25, label="p95")
    times.barh(y, p50, height=.36, color=colors, label="p50")
    times.set(yticks=y, yticklabels=labels, xlabel="Выбор следующей игры, мс", title="Задержка выбора")
    times.set_xlim(0, 1.25 * max(p95))
    times.invert_yaxis()
    times.grid(axis="x")
    times.legend(loc="lower right", frameon=False, fontsize=9)
    fig.legend(*curve.get_legend_handles_labels(), loc="lower center", bbox_to_anchor=(.50, .025),
               ncol=5, frameon=False, fontsize=9)
    prefix = "Синтетические данные" if data["synthetic"] else "Размеченный каталог"
    finish(fig, path, "Стратегии активного изучения предпочтений",
           f"{prefix} · {len(data['protocol']['profiles'])} профиля · {len(data['seeds'])} seed · общий первый лайк")


def draw_ranking(data, path):
    fig, (curve, end) = plt.subplots(1, 2, figsize=(12, 4.65))
    fig.subplots_adjust(top=.79, bottom=.22, left=.075, right=.97, wspace=.30)
    models = sorted({row["model"] for row in data["fixed_summary"]})
    colors = ("#878E9D", "#3D6994", "#283D66", "#087F72", "#B25E3C", "#6955A5", "#3C7A95")
    for model, color, marker in zip(models, colors, ("o", "s", "^", "D", "P", "X", "*"), strict=True):
        rows = [row for row in data["fixed_summary"] if row["model"] == model]
        curve.plot([row["interactions"] for row in rows], [row["ndcg_at_5"] for row in rows],
                   color=color, marker=marker, linewidth=1.7, markersize=4.5, label=model)
    curve.set(title="Качество после фиксированных реакций", xlabel="Учтённые реакции", ylabel="Средний NDCG@5")
    curve.set_xticks(data["checkpoints"])
    curve.set_ylim(0, 1.04)
    curve.grid(axis="y")
    last = [row for row in data["fixed_summary"] if row["interactions"] == max(data["checkpoints"])]
    x = np.arange(len(models))
    for offset, (metric, color, label) in zip((-.24, 0, .24), (
        ("precision_at_5", "#283D66", "Precision@5"),
        ("recall_at_5", "#087F72", "Recall@5"),
        ("ndcg_at_5", "#B25E3C", "NDCG@5"),
    ), strict=True):
        end.bar(x + offset, [row[metric] for row in last], width=.23, color=color, label=label)
    end.set(title=f"Метрики после {max(data['checkpoints'])} реакций", xticks=x, xticklabels=models, ylim=(0, 1.08))
    end.grid(axis="y")
    end.legend(loc="lower center", bbox_to_anchor=(.50, -.29), ncol=3, frameon=False, fontsize=9)
    curve.legend(loc="lower center", bbox_to_anchor=(.50, -.34), ncol=7, frameon=False,
                 fontsize=8.5, handlelength=1.3, columnspacing=1.0)
    prefix = "Синтетические данные" if data["synthetic"] else "Размеченный каталог"
    finish(fig, path, "Модели ранжирования M0–M6",
           f"{prefix} · одна последовательность реакций на профиль · одинаковые кандидаты")


def draw_taxonomy(data, path):
    fig, (tradeoff, split) = plt.subplots(1, 2, figsize=(13, 6.35), gridspec_kw={"width_ratios": [1.62, 1]})
    fig.subplots_adjust(top=.81, bottom=.18, left=.25, right=.96, wspace=.22)
    datasets = data["datasets"]
    holdout = datasets["locked_stage3_holdout"]["variants"]
    names = list(TAXONOMY_NAMES)
    y = np.arange(len(names))
    for offset, (metric, color, label) in zip((-.24, 0, .24), (
        ("precision", "#283D66", "Precision"),
        ("recall", "#087F72", "Recall"),
        ("f1", "#B25E3C", "F1"),
    ), strict=True):
        tradeoff.barh(y + offset, [holdout[name]["micro"][metric] for name in names], height=.22,
                      label=label, color=color)
    tradeoff.set(yticks=y, yticklabels=list(TAXONOMY_NAMES.values()), xlim=(0, 1),
                 title="Разметка 22 карточек на holdout", xlabel="Micro-метрики")
    tradeoff.invert_yaxis()
    tradeoff.grid(axis="x")
    tradeoff.legend(loc="lower center", bbox_to_anchor=(.5, -.28), ncol=3, frameon=False, fontsize=9)

    for name, title, color, marker in (
        ("development", "Development", "#283D66", "o"),
        ("legacy_test", "Прежний test", "#878E9D", "s"),
        ("locked_stage3_holdout", "Holdout этапа 3", "#087F72", "D"),
    ):
        split.scatter([datasets[name]["variants"][variant]["micro"]["f1"] for variant in names],
                      y, label=title, color=color, s=32, marker=marker, zorder=3)
    split.set(title="Перенос по выборкам", xlabel="Micro-F1", yticks=y, yticklabels=[], xlim=(0, 1))
    split.invert_yaxis()
    split.grid(axis="both")
    split.legend(loc="lower center", bbox_to_anchor=(.5, -.28), ncol=2, frameon=False, fontsize=8)
    finish(fig, path, "Эксперименты с многометочной классификацией",
           "Синтетические данные · пороги выбраны на development · оба проверочных набора зафиксированы")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT / "data/experiments/stage4")
    args = parser.parse_args()
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 9.5, "axes.titlesize": 11,
        "axes.titleweight": "bold", "axes.titlepad": 9, "axes.spines.top": False, "axes.spines.right": False,
        "axes.edgecolor": "#BBC4D4", "grid.color": "#E6EBF3", "axes.axisbelow": True,
        "text.color": "#24334C", "axes.labelcolor": "#334660", "xtick.color": "#53617A", "ytick.color": "#53617A",
    })
    ranking = json.loads((args.directory / "exploration_results.json").read_text(encoding="utf-8"))
    draw_active(ranking, args.directory / "active_learning.png")
    draw_ranking(ranking, args.directory / "ranking_metrics.png")
    taxonomy_path = args.directory / "taxonomy_refinement.json"
    if taxonomy_path.is_file():
        taxonomy = json.loads(taxonomy_path.read_text(encoding="utf-8"))
        draw_taxonomy(taxonomy, args.directory / "taxonomy_recall.png")


if __name__ == "__main__":
    main()
