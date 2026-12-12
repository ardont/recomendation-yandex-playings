"""Build two 16:9 comparison figures from the Stage 5 results."""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter


ROOT = Path(__file__).resolve().parents[1]
POLICIES = {
    "exploitation": ("Exploitation", "#273B63", "o"),
    "random": ("Random", "#848B9C", "s"),
    "diversity": ("Diversity", "#0E806F", "^"),
    "uncertainty": ("Uncertainty", "#BD6346", "D"),
    "hybrid": ("Hybrid", "#78579D", "P"),
    "static_mix": ("Static mix", "#638DAB", "v"),
    "adaptive": ("Adaptive", "#D29624", "*"),
}
PROFILE_LABELS = {
    "deduction": "Логика", "logistics": "Ресурсы", "steering": "Управление",
    "collection": "Коллекции", "craft": "Сборка", "rhythm": "Ритм",
    "exploration": "Исследование", "cooperation": "Кооперация",
}
MODELS = {"M4": ("M4 · без таксономии", "#2F6F9F"), "M6": ("M6 · с таксономией", "#BC6346")}


def annotate(fig, title, description):
    fig.text(.045, .955, title, fontsize=19, fontweight="bold", va="top")
    fig.text(.045, .90, description, fontsize=10, color="#576982", va="top")


def finish(fig, destination, name):
    fig.savefig(destination / name, dpi=160, facecolor="white", metadata={"Software": "Matplotlib"})
    plt.close(fig)


def plot_exploration(development, result, destination):
    fig, (curve, frontier) = plt.subplots(1, 2, figsize=(12.8, 7.2))
    fig.subplots_adjust(top=.77, bottom=.20, left=.095, right=.965, wspace=.34)
    annotate(fig, "Адаптивное исследование предпочтений",
             "Синтетические данные · M6 на ранее просмотренном holdout · веса подобраны на development")
    holdout = [row for row in result["curve"] if row["model"] == "M6"]
    for policy, (title, color, marker) in POLICIES.items():
        rows = [row for row in holdout if row["policy"] == policy]
        curve.plot([row["turn"] for row in rows], [row["ndcg_at_5"] for row in rows],
                   label=title, color=color, marker=marker, markersize=7 if policy == "adaptive" else 4,
                   linewidth=2.9 if policy == "adaptive" else 1.45, zorder=4 if policy == "adaptive" else 2)
    curve.set(title="Качество по мере получения реакций", xlabel="Число реакций", ylabel="Средний NDCG@5",
              xticks=range(1, result["budget"] + 1))
    curve.grid(axis="y")
    handles, labels = curve.get_legend_handles_labels()
    curve.legend(handles, labels, loc="upper center", bbox_to_anchor=(.5, -.17),
                 ncol=4, frameon=False, columnspacing=1.0, handlelength=1.5, fontsize=8.5)

    for kind in ("static_mix", "adaptive"):
        points = [row for row in development["grid"] if row["policy"] == kind]
        title, color, _ = POLICIES[kind]
        frontier.scatter([row["positive_query_yield"] for row in points],
                         [row["mean_ndcg_at_5"] for row in points], c=color, s=31, alpha=.72, label=title)
    boundary = sorted({(row["positive_query_yield"], row["mean_ndcg_at_5"])
                       for row in development["grid"] if row["pareto"]})
    frontier.plot(*zip(*boundary, strict=True), color="#2A4E49", linewidth=1.5, label="Парето")
    selected = development["selected"]
    frontier.scatter(selected["positive_query_yield"], selected["mean_ndcg_at_5"], s=190,
                     marker="*", edgecolor="#273B63", linewidth=1, color="#D29624", zorder=4, label="Выбор на dev")
    frontier.set(title="Компромисс весов на development", xlabel="Лайки на бюджет запросов",
                 ylabel="NDCG@5 в среднем за 1–10 шагов")
    frontier.xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    frontier.grid(alpha=.85)
    frontier.legend(loc="upper center", bbox_to_anchor=(.5, -.17), ncol=2, frameon=False, fontsize=8.5)
    weights = " / ".join(f"{value:.2f}".replace(".", ",") for value in selected["weights"])
    fig.text(.51, .027, f"Базовые веса relevance / diversity / uncertainty  {weights}",
             ha="center", fontsize=9, color="#576982")
    finish(fig, destination, "adaptive_tradeoff.png")


def plot_profiles(result, destination):
    fig, (profile_chart, metrics_chart) = plt.subplots(1, 2, figsize=(12.8, 7.2))
    fig.subplots_adjust(top=.77, bottom=.17, left=.16, right=.97, wspace=.50)
    annotate(fig, "Вклад таксономии и устойчивость по профилям",
             "Синтетические данные · exploratory analysis · одинаковые начальные реакции и бюджет")
    profiles = {(row["model"], row["policy"], row["profile"]): row for row in result["profiles"]}
    ids = list(dict.fromkeys(row["profile"] for row in result["profiles"]))
    for shift, (model, (title, color)) in zip((-.11, .11), MODELS.items(), strict=True):
        x = [
            profiles[model, "adaptive", key]["mean_ndcg_at_5"]
            - profiles[model, "exploitation", key]["mean_ndcg_at_5"]
            for key in ids
        ]
        profile_chart.scatter(x, [i + shift for i in range(len(ids))], color=color, s=33, label=title, zorder=4)
    profile_chart.axvline(0, color="#748196", linewidth=1)
    profile_chart.set(title="Adaptive против Exploitation по профилям",
                      xlabel="Разница среднего NDCG@5 за 1–10 реакций",
                      yticks=range(len(ids)), yticklabels=[PROFILE_LABELS.get(key, key) for key in ids])
    profile_chart.invert_yaxis()
    profile_chart.grid(axis="y")
    profile_chart.legend(loc="upper center", bbox_to_anchor=(.5, -.15), frameon=False, fontsize=9, ncol=2)

    names = {
        "mean_ndcg_at_5": "Средний NDCG@5",
        "precision_at_5": "Precision@5",
        "relevant_cross_genre": "Межжанровые / top‑5",
        "new_characteristics_share": "Новые характеристики",
        "positive_query_share": "Доля лайков",
    }
    for shift, (model, (title, color)) in zip((-.15, .15), MODELS.items(), strict=True):
        row = next(row for row in result["summary"] if row["model"] == model and row["policy"] == "adaptive")
        values = [max(0, row[key] or 0) / (5 if key == "relevant_cross_genre" else 1) for key in names]
        y = [i + shift for i in range(len(names))]
        metrics_chart.barh(y, values, height=.24, color=color, label=title)
        for value, position in zip(values, y, strict=True):
            metrics_chart.text(value + .018, position, f"{value:.3f}".replace(".", ","),
                               fontsize=8, va="center", color=color)
    metrics_chart.set(title="Adaptive с таксономией и без неё", xlim=(0, 1.10),
                      yticks=range(len(names)), yticklabels=list(names.values()))
    metrics_chart.invert_yaxis()
    metrics_chart.grid(axis="x")
    metrics_chart.set_xlabel("Доли и нормированные метрики")
    fig.text(.51, .028, "Precision, межжанровая релевантность и новизна измерены после 10 реакций",
             ha="center", fontsize=9, color="#576982")
    finish(fig, destination, "taxonomy_profiles.png")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT / "data/experiments/stage5")
    args = parser.parse_args()
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 10, "axes.titlesize": 11.5,
        "axes.titleweight": "bold", "axes.titlepad": 11, "axes.spines.top": False,
        "axes.spines.right": False, "axes.edgecolor": "#B8C4D4", "grid.color": "#E6EBF3",
        "axes.axisbelow": True, "text.color": "#24334C", "axes.labelcolor": "#334660",
        "xtick.color": "#53617A", "ytick.color": "#53617A",
    })
    development, observed = [
        json.loads((args.directory / filename).read_text(encoding="utf-8"))
        for filename in ("development.json", "exploratory.json")
    ]
    plot_exploration(development, observed, args.directory)
    plot_profiles(observed, args.directory)


if __name__ == "__main__":
    main()
