"""Build independently normalized catalog matrices for ranking."""

import re
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_matrix
from sklearn.feature_extraction import DictVectorizer
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize


GROUP_SPACES = {
    "mechanics": "mechanics",
    "skills": "skills",
    "motivation": "motivation",
    "spaces": "spaces",
    "events": "events",
    "paces": "pace_mood",
    "mood": "pace_mood",
    "pace_mood": "pace_mood",
    "sessions": "sessions",
    "actions": "actions",
}
BLOCK_LABELS = {
    "genres": "Жанры",
    "source_tags": "Исходные теги",
    "tfidf": "Текст (TF-IDF)",
    "semantic": "Семантика",
    "mechanics": "Механики",
    "skills": "Навыки",
    "motivation": "Мотивация",
    "spaces": "Пространства",
    "events": "События",
    "pace_mood": "Настроение и темп",
    "sessions": "Сессионные свойства",
    "actions": "Действия",
    "legacy_taxonomy": "Таксономия",
}


@dataclass(frozen=True)
class Block:
    matrix: csr_matrix | np.ndarray
    known: np.ndarray
    names: tuple[str, ...] = ()
    titles: dict | None = None

    def evidence(self, index, vector):
        if not self.names or not self.known[index]:
            return None
        row = self.matrix.getrow(index)
        values = row.data * vector[row.indices]
        feature = int(np.argmax(np.abs(values)))
        if abs(values[feature]) <= 1e-12:
            return None
        key = self.names[row.indices[feature]]
        return {"id": key, "title": (self.titles or {}).get(key, key), "value": float(values[feature])}


def _sparse(matrix, names=(), titles=None):
    matrix = matrix.tocsr()
    matrix.eliminate_zeros()
    if all(matrix.shape):
        matrix = normalize(matrix)
    return Block(matrix, matrix.getnnz(axis=1) > 0, tuple(names), titles)


def _dictionaries(rows, titles=None):
    vectorizer = DictVectorizer()
    matrix = vectorizer.fit_transform(rows or [{}])[:len(rows)]
    return _sparse(matrix, vectorizer.get_feature_names_out(), titles)


def _finite_scores(scores):
    return {
        key: float(value) for key, value in (scores or {}).items()
        if isinstance(key, str) and isinstance(value, (int, float))
        and not isinstance(value, bool) and np.isfinite(value) and value != 0
    }


def _text_block(catalog):
    texts = [
        " ".join(game.get(field) or "" for field in ("title", "description", "how_to_play"))
        for game in catalog
    ]
    vectorizer = TfidfVectorizer(ngram_range=(1, 2), token_pattern=r"(?u)\b\w+\b")
    if any(re.search(r"\w", value) for value in texts):
        return _sparse(vectorizer.fit_transform(texts), vectorizer.get_feature_names_out())
    return _sparse(csr_matrix((len(catalog), 0)))


def _semantic_block(features):
    known = {}
    model_versions = set()
    dimensions = None
    for index, feature in enumerate(features):
        raw = feature.get("semantic_embedding")
        if raw is None:
            continue
        vector = np.asarray(raw, dtype=np.float32)
        if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all():
            raise ValueError("Семантический эмбеддинг должен быть конечным вектором")
        if dimensions is not None and vector.size != dimensions:
            raise ValueError("Смешаны семантические эмбеддинги разной размерности")
        dimensions = vector.size
        if feature.get("semantic_model_version"):
            model_versions.add(feature["semantic_model_version"])
        norm = np.linalg.norm(vector)
        if norm > 1e-12:
            known[index] = vector / norm
    if len(model_versions) > 1:
        raise ValueError("Смешаны версии модели семантических эмбеддингов")
    matrix = np.zeros((len(features), dimensions or 0), dtype=np.float32)
    for index, vector in known.items():
        matrix[index] = vector
    return Block(matrix, np.any(matrix, axis=1))


def build_blocks(catalog, rows, source_dictionary=None):
    """Return matrices, resolved source tags per game and confirmed taxonomy scores."""
    source_titles = {}
    taxonomy_titles = {}
    source_rows, taxonomy_rows = [], []
    groups = defaultdict(list)
    for game, row in zip(catalog, rows, strict=True):
        # catalog_ml.json projects source_tags to titles and keeps original IDs separately.
        raw_tags = game.get("source_tag_ids", game.get("source_tags")) or ()
        if source_dictionary is not None:
            sources = {key: source_dictionary[key] for key in raw_tags if key in source_dictionary}
        elif "source_tag_titles" in row:
            sources = {
                key: title for key, title in row["source_tag_titles"].items()
                if key in raw_tags and isinstance(title, str) and title.strip()
            }
        else:
            # Earlier v0 fixtures and the NLP projection can supply displayed names directly.
            displayed = game.get("source_tags") or ()
            sources = {key: key for key in displayed if key.strip() and key.casefold() != "synthetic"}
        source_titles.update(sources)
        source_rows.append(sources)

        scores = _finite_scores(row.get("scores"))
        for tag_id in row.get("unknowns") or ():
            scores.pop(tag_id, None)
        taxonomy_rows.append(scores)
        taxonomy_titles.update(row.get("tag_titles") or {})
        group_by_tag = {
            tag_id: name for name, members in (row.get("scores_by_group") or {}).items()
            for tag_id in members
        }
        per_group = defaultdict(dict)
        for tag_id, score in scores.items():
            space = GROUP_SPACES.get(group_by_tag.get(tag_id, tag_id.partition(".")[0]))
            if space:
                per_group[space][tag_id] = score
        for space in dict.fromkeys(GROUP_SPACES.values()):
            groups[space].append(per_group[space])

    blocks = {
        "genres": _dictionaries([{genre: 1.0 for genre in game.get("genres") or ()} for game in catalog]),
        "source_tags": _dictionaries(
            [{tag_id: 1.0 for tag_id in sources} for sources in source_rows], source_titles
        ),
        "tfidf": _text_block(catalog),
        "semantic": _semantic_block(rows),
        "legacy_taxonomy": _dictionaries(taxonomy_rows, taxonomy_titles),
    }
    for space in dict.fromkeys(GROUP_SPACES.values()):
        blocks[space] = _dictionaries(groups[space], taxonomy_titles)
    return blocks, source_rows, taxonomy_rows
