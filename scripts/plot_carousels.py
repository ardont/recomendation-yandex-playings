"""Render the three static Stage 6 figures from the JSON results."""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np


TEAL, PURPLE, GRAY, RED = "#007d78", "#6e4792", "#495465", "#ad4732"
PROFILE_LABELS = {
    "deduction": "Дедукция", "logistics": "Логистика", "steering": "Управление",
    "collection": "Коллекция", "craft": "Сборка", "rhythm": "Ритм",
    "exploration": "Исследование", "cooperation": "Кооперация", "session-during": "Смена цели",
}


def save(fig, path):
    fig.savefig(path, dpi=154, bbox_inches="tight", pad_inches=.18, facecolor="white")
    plt.close(fig)


def compare_figures(path, summary):
    models = list(summary)
    positions = np.arange(len(models))
    fig, axes = plt.subplots(1, 2, figsize=(7.7, 3.3), layout="constrained", sharey=True)
    fig.suptitle("Качество лент на синтетическом benchmark", fontweight="bold")
    panels = (
        ("Релевантность", ("precision_at_5", "Precision@5"), ("ndcg_at_5", "NDCG@5")),
        ("Найдена подходящая игра", ("success_at_5", "Success@5"), ("success_at_10", "Success@10")),
    )
    for ax, (title, first, second) in zip(axes, panels, strict=True):
        ax.set_title(title, fontsize=11)
        for offset, (key, label), color in zip((-.19, .19), (first, second), (TEAL, PURPLE), strict=True):
            bars = ax.bar(positions + offset, [summary[name][key] for name in models], width=.33,
                          color=color, label=label, zorder=3)
            ax.bar_label(bars, fmt="%.2f", padding=2, fontsize=7.5)
        ax.set(ylim=(0, 1.15), xticks=positions, xticklabels=models, yticks=np.linspace(0, 1, 5))
        ax.grid(axis="y", alpha=.2, zorder=0)
        ax.legend(loc="lower center", bbox_to_anchor=(.5, -.27), ncol=2, frameon=False, fontsize=9)
        ax.spines[["top", "right"]].set_visible(False)
    save(fig, path)


def paired_figure(path, differences):
    by_case = {(row["case"], row["comparison"]): row for row in differences}
    pairs = (("M3-M2", "Порядок игр", TEAL), ("M4-M3", "Порядок лент", PURPLE))
    positions = np.arange(len(PROFILE_LABELS))
    fig, ax = plt.subplots(figsize=(7.1, 4.5), layout="constrained")
    ax.set_title("Вклад двух уровней ранжирования", loc="left", fontweight="bold")
    for offset, (comparison, label, color) in zip((-.16, .16), pairs, strict=True):
        ax.barh(positions + offset, [by_case.get((case, comparison), {}).get("ndcg_at_5", 0)
                                    for case in PROFILE_LABELS], height=.27, label=label, color=color, zorder=3)
    ax.axvline(0, color=GRAY, linewidth=.9)
    ax.axhline(7.5, color=GRAY, linewidth=.7, alpha=.3)
    ax.set(yticks=positions, yticklabels=list(PROFILE_LABELS.values()), xlabel="Изменение NDCG@5")
    ax.invert_yaxis()
    ax.legend(loc="lower center", bbox_to_anchor=(.5, -.28), ncol=2, frameon=False)
    ax.grid(axis="x", alpha=.2, zorder=0)
    ax.spines[["top", "right", "left"]].set_visible(False)
    save(fig, path)


def exploration_figure(path, summary):
    fig, ax = plt.subplots(figsize=(6.3, 3.55), layout="constrained")
    ax.set_title("Пять симулированных реакций в «Удиви меня»", loc="left", fontweight="bold")
    labels = {"relevance": ("Релевантность", (6, -8)), "diversity": ("Разнообразие", (6, -10)),
              "uncertainty": ("Неопределённость", (6, -2)), "adaptive": ("Адаптивная", (-30, 11))}
    for (name, row), color in zip(summary.items(), (TEAL, GRAY, RED, PURPLE), strict=True):
        x, y = 100 * row["positive_rate"], row["delta_ndcg"]
        ax.scatter(x, y, s=60, color=color, zorder=3)
        label, offset = labels[name]
        ax.annotate(label, (x, y), xytext=offset, textcoords="offset points", color=color, fontsize=9)
    ax.axhline(0, color=GRAY, linewidth=.7)
    ax.set(xlabel="Доля положительных реакций, %", ylabel="Среднее изменение NDCG@5")
    ax.margins(x=.23, y=.28)
    ax.grid(alpha=.22, zorder=0)
    ax.spines[["top", "right"]].set_visible(False)
    save(fig, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    directory = parser.parse_args().directory
    results = json.loads((directory / "results.json").read_text(encoding="utf-8"))
    exploration = json.loads((directory / "exploration.json").read_text(encoding="utf-8"))
    compare_figures(directory / "ranking.png", results["summary"])
    paired_figure(directory / "paired.png", results["paired"])
    exploration_figure(directory / "exploration.png", exploration["summary"])


if __name__ == "__main__":
    main()
