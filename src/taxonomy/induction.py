"""Cluster term vectors and apply reviewed links to the faceted taxonomy."""

import hashlib
import json
from collections import defaultdict

import numpy as np
from sklearn.cluster import AgglomerativeClustering


def json_hash(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _is_text_list(value):
    return isinstance(value, list) and all(_is_text(item) for item in value)


def validate_catalog(catalog):
    if not isinstance(catalog, list):
        raise ValueError("Каталог должен быть JSON-массивом")
    seen = set()
    for game in catalog:
        if not isinstance(game, dict) or not _is_text(game.get("game_id")):
            raise ValueError("Каждая запись каталога должна содержать строковый game_id")
        game_id = game["game_id"]
        if game_id in seen:
            raise ValueError(f"Повторяющийся game_id: {game_id}")
        seen.add(game_id)
        for field in ("description", "how_to_play"):
            if game.get(field) is not None and not isinstance(game[field], str):
                raise ValueError(f"{game_id}: {field} должен быть строкой или null")
        if game.get("source_tags") is not None and not _is_text_list(game["source_tags"]):
            raise ValueError(f"{game_id}: source_tags должен быть массивом непустых строк")
        if "synthetic" in game and type(game["synthetic"]) is not bool:
            raise ValueError(f"{game_id}: synthetic должен быть true или false")


def validate_seed(seed):
    if not isinstance(seed, dict) or not _is_text(seed.get("version")):
        raise ValueError("У словаря должна быть строковая version")
    facets = seed.get("facets")
    if not isinstance(facets, dict) or not facets or not all(
        _is_text(group) and _is_text(label) for group, label in facets.items()
    ):
        raise ValueError("Укажите названия фасетов в facets")
    aliases = seed.get("term_aliases", {})
    if not isinstance(aliases, dict) or not all(
        _is_text(term) and _is_text_list(variants) for term, variants in aliases.items()
    ):
        raise ValueError("term_aliases сопоставляет терминам списки вариантов")
    tags = seed.get("tags")
    if not isinstance(tags, list) or not tags:
        raise ValueError("Укажите хотя бы один тег в tags")
    seen = set()
    for tag in tags:
        if not isinstance(tag, dict) or not all(
            _is_text(tag.get(key)) for key in ("id", "group", "label", "definition")
        ):
            raise ValueError("У тега должны быть id, group, label и definition")
        tag_id = tag["id"]
        if tag_id in seen or tag["group"] not in facets:
            raise ValueError(f"{tag_id}: повтор id или неизвестный фасет")
        seen.add(tag_id)
        for key in ("synonyms", "positive_examples", "exclusions"):
            if not _is_text_list(tag.get(key)):
                raise ValueError(f"{tag_id}: {key} должен быть массивом непустых строк")
        if not tag["positive_examples"] or not tag["exclusions"]:
            raise ValueError(f"{tag_id}: добавьте положительные примеры и исключения")


def cosine_matrix(vectors):
    similarities = np.clip(vectors @ vectors.T, -1.0, 1.0)
    np.fill_diagonal(similarities, 1.0)
    return similarities


def cluster_terms(terms, similarities, affinities, tags, distance):
    if len(terms) > 1:
        distances = 1.0 - similarities
        labels = AgglomerativeClustering(
            n_clusters=None, metric="precomputed", linkage="average", distance_threshold=distance
        ).fit_predict(distances)
    else:
        labels = np.zeros(len(terms), dtype=int)

    groups = defaultdict(list)
    for index, label in enumerate(labels):
        groups[label].append(index)

    clusters = []
    for members in groups.values():
        internal = similarities[np.ix_(members, members)]
        medoid = members[int(internal.mean(axis=1).argmax())]
        names = [terms[index]["term"] for index in members]
        alignment = affinities[members].mean(axis=0)
        best = sorted(range(len(tags)), key=alignment.__getitem__, reverse=True)[:3]
        pairwise = internal[np.triu_indices(len(members), k=1)]
        clusters.append({
            "id": f"cluster-{json_hash(names)[:12]}",
            "terms": names,
            "medoid": terms[medoid]["term"],
            "mean_pairwise_cosine": round(float(pairwise.mean()), 6) if len(pairwise) else None,
            "suggestions": [
                {"tag_id": tags[i]["id"], "group": tags[i]["group"],
                 "cosine": round(float(alignment[i]), 6)}
                for i in best
            ],
        })
    return clusters


def apply_review(seed, clusters, review):
    tags = {
        tag["id"]: {**tag, "cluster_ids": [], "parent_id": tag.get("parent_id")}
        for tag in seed["tags"]
    }
    by_id = {cluster["id"]: cluster for cluster in clusters}
    if not isinstance(review, dict):
        raise ValueError("Файл ручной проверки должен содержать JSON-объект")
    decisions = review.get("clusters", {})
    parents = review.get("parents", {})
    if not isinstance(decisions, dict) or not isinstance(parents, dict):
        raise ValueError("clusters и parents в файле проверки должны быть объектами")

    for cluster_id, decision in decisions.items():
        if cluster_id not in by_id or not isinstance(decision, dict):
            raise ValueError(f"{cluster_id}: неизвестный кластер или неверный формат решения")
        status = decision.get("status")
        note = decision.get("note")
        if status not in ("accepted", "rejected") or not _is_text(note):
            raise ValueError(f"{cluster_id}: укажите статус accepted/rejected и обоснование note")
        result = {"status": status, "note": note}
        if status == "accepted":
            tag_id = decision.get("tag_id")
            synonyms = decision.get("synonyms", [])
            if not isinstance(tag_id, str) or tag_id not in tags:
                raise ValueError(f"{cluster_id}: неизвестный tag_id")
            if not _is_text_list(synonyms) or not set(synonyms) <= set(by_id[cluster_id]["terms"]):
                raise ValueError(f"{cluster_id}: synonyms должны быть выбранными терминами кластера")
            tag = tags[tag_id]
            tag["cluster_ids"].append(cluster_id)
            tag["synonyms"] = list(dict.fromkeys([*tag["synonyms"], *synonyms]))
            result.update(tag_id=tag_id, synonyms=synonyms)
        by_id[cluster_id]["review"] = result

    for tag_id, parent_id in parents.items():
        if tag_id not in tags:
            raise ValueError(f"{tag_id}: неизвестный дочерний тег")
        tags[tag_id]["parent_id"] = parent_id
    for tag_id, tag in tags.items():
        ancestor_id = tag["parent_id"]
        visited = {tag_id}
        while ancestor_id is not None:
            if not isinstance(ancestor_id, str) or ancestor_id not in tags:
                raise ValueError(f"{tag_id}: неизвестный родитель {ancestor_id!r}")
            if ancestor_id in visited:
                raise ValueError(f"{tag_id}: цикл родительских связей")
            if tags[ancestor_id]["group"] != tag["group"]:
                raise ValueError(f"{tag_id}: родитель должен относиться к тому же фасету")
            visited.add(ancestor_id)
            ancestor_id = tags[ancestor_id]["parent_id"]

    for cluster in clusters:
        cluster.setdefault("review", {"status": "pending"})
    for tag in tags.values():
        tag["cluster_ids"].sort()

    taxonomy = {
        "seed_version": seed["version"],
        "facets": seed["facets"],
        "term_aliases": seed.get("term_aliases", {}),
        "tags": list(tags.values()),
    }
    taxonomy["version"] = f"{seed['version']}+{json_hash(taxonomy)[:12]}"
    for tag in taxonomy["tags"]:
        tag["version"] = taxonomy["version"]
    return taxonomy
