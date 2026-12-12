"""Render the auditable results of one Taxonomy Induction run."""

from collections import Counter
from importlib.metadata import version as package_version
from platform import machine, python_version

from .scoring import THRESHOLDS, evaluate_split


def render_report(taxonomy, induction, features, matches, labels, selection, checksums):
    dataset = induction["dataset"]
    clusters = induction["clusters"]
    terms = induction["terms"]
    statuses = Counter(cluster["review"]["status"] for cluster in clusters)
    by_tag = {tag["id"]: tag for tag in taxonomy["tags"]}
    threshold = features[0]["threshold"] if features else selection[0]
    tag_counts = Counter(tag["group"] for tag in taxonomy["tags"])
    groups = ", ".join(
        f"{label.lower()} ({tag_counts[group]})" for group, label in taxonomy["facets"].items()
    )
    lines = [
        "# Taxonomy Induction",
        "",
        f"Обработано игр — **{dataset['games']}**, с отметкой `synthetic: true` — "
        f"**{dataset['synthetic']}**, с `synthetic: false` — {dataset['declared_non_synthetic']}, "
        f"без флага — {dataset['unspecified']}. SHA-256 входного JSON — `{dataset['catalog_sha256']}`.",
        "",
        f"Таксономия `{taxonomy['version']}` включает **{len(taxonomy['tags'])}** характеристик. "
        f"Фасеты и число тегов — {groups}.",
        "",
        f"Извлечено **{len(terms)}** нормализованных терминов, "
        f"из них {sum('source_tags' in item['sources'] for item in terms)} встречаются в исходных тегах. "
        f"Average-linkage по расстоянию `1 − cosine` с порогом {induction['distance_threshold']:.2f} "
        f"дал **{len(clusters)}** кластеров, включая "
        f"{sum(len(row['terms']) == 1 for row in clusters)} одиночных. "
        f"В самом большом кластере {max((len(row['terms']) for row in clusters), default=0)} терминов.",
        "",
        f"Ручная проверка приняла {statuses['accepted']} кластеров, отклонила "
        f"{statuses['rejected']}, оставила {statuses['pending']} на проверке.",
        "",
        "## Примеры кластеров",
        "",
        "| Термины | Средний cosine | Первый кандидат | Ручное решение |",
        "|---|---:|---|---|",
    ]
    reviewed = [cluster for cluster in clusters if cluster["review"]["status"] != "pending"]
    pending = sorted(
        (cluster for cluster in clusters
         if len(cluster["terms"]) > 1 and cluster["review"]["status"] == "pending"),
        key=lambda row: row["mean_pairwise_cosine"],
        reverse=True,
    )
    for cluster in [*reviewed, *pending[:5]]:
        names = ", ".join(cluster["terms"])
        similarity = cluster["mean_pairwise_cosine"]
        similarity_text = f"{similarity:.3f}" if similarity is not None else "—"
        suggestion = cluster["suggestions"][0]["tag_id"]
        review = cluster["review"]
        decision = review.get("note", "требуется проверка").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {names} | {similarity_text} | `{suggestion}` | {decision} |")
    if not reviewed and not pending:
        lines.append("| — | — | — | Нет многотерминных или проверенных кластеров. |")

    aliases = [
        row for row in terms
        if len(row["forms"]) > 1 and "source_tags" in row["sources"]
    ]
    if aliases:
        examples = ", ".join(
            f"«{'», «'.join(row['forms'][:3])}» → «{row['embedding_text']}»" for row in aliases[:3]
        )
        lines += ["", f"Примеры объединения поверхностных форм — {examples}."]

    parents = [tag for tag in taxonomy["tags"] if tag["parent_id"] is not None]
    if parents:
        lines += ["", "### Проверенные связи «частный вид → общий вид»", ""]
        lines += [f"- {tag['label']} → {by_tag[tag['parent_id']]['label']}." for tag in parents]

    lines += [
        "",
        "## Многометочная разметка",
        "",
        f"Порог **{threshold:.2f}**. Выдано **{sum(len(row['scores']) for row in features)}** "
        "пар «игра — характеристика» с указанием фрагмента текста. "
        "Баллы выражают косинусную близость фрагментов и характеристик.",
        "",
    ]
    if labels is None:
        lines.append("Для этого прогона ручные метки отсутствуют. Precision, recall и F1 не вычислялись.")
    else:
        reviewed_tags = set(labels["reviewed_tags"])
        results = {
            split: evaluate_split(labels[split], reviewed_tags, matches, threshold)
            for split in ("dev", "test")
        }
        if selection[1]:
            grid = ", ".join(f"{value:.2f}" for value in THRESHOLDS)
            lines += [
                f"Порог выбран по максимальному micro-F1 на dev из сетки {grid}. "
                "При равном F1 выбран больший порог. Test использован для итоговой оценки.",
                "",
            ]
        lines += [
            f"Ручная проверка подтверждения по тексту охватывает {len(reviewed_tags)} тегов. "
            "Остальные теги вне расчёта метрик.",
            "",
            "| Выборка | Игр | TP | FP | FN | Precision | Recall | F1 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for split, row in results.items():
            lines.append(
                f"| {split} | {row['games']} | {row['tp']} | {row['fp']} | {row['fn']} "
                f"| {row['precision']:.3f} | {row['recall']:.3f} | {row['f1']:.3f} |"
            )
        lines += ["", "### Ошибки на test", ""]
        for key, label in (("false_positives", "Лишний тег"), ("false_negatives", "Пропуск")):
            for game_id, tag_id in results["test"][key][:4]:
                match = matches[game_id].get(tag_id)
                if match:
                    fragment = " ".join(match.text.split())
                    reason = "совпадение с исключением" if match.exclusion_wins else f"балл {match.score:.3f}"
                    evidence = f"«{fragment}» ({reason}, `{match.field}`)."
                else:
                    evidence = "Текстовое свидетельство отсутствует."
                lines.append(f"- {label} `{tag_id}` у `{game_id}`. {evidence}")
        if not results["test"]["fp"] and not results["test"]["fn"]:
            lines.append("На проверенных парах ошибок не найдено.")

    lines += [
        "",
        "## Условия прогона",
        "",
        f"- Локальная модель `{induction['model_version']}` на CPU. "
        "[Карточка модели и лицензия Apache 2.0]"
        "(https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2).",
        f"- Python {python_version()}, {machine()}, ONNX Runtime {package_version('onnxruntime')}, "
        f"scikit-learn {package_version('scikit-learn')}, pymorphy3 {package_version('pymorphy3')}.",
        "- Извлечение использует исходные теги, описания и инструкции, а оценка игр использует описания и инструкции. "
        "Источники каждого свидетельства сохранены.",
        "- Для синтетических игр измеряется совпадение с ручным чтением текстов. "
        "Качество на играх Яндекса и перенос порогов требуют разрешённого корпуса и независимой проверки.",
        "- Фрагменты, которые описывают декорации, и похожие словоформы из разных игровых контекстов "
        "могут давать семантически близкие кластеры. Теги без достаточного текстового свидетельства остаются неизвестными.",
        "",
        "Команды запуска, ограничения источников и порядок ручной проверки описаны в "
        "`docs/taxonomy_induction.md`.",
        "",
        "## Контрольные суммы",
        "",
    ]
    lines += [f"- `{filename}` — `{digest}`." for filename, digest in checksums.items()]
    return "\n".join(lines) + "\n"
