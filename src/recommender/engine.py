"""Adaptive, offline ranking through the product's v0 contract."""

import json
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from pathlib import Path

import numpy as np

from .features import BLOCK_LABELS, GROUP_SPACES, build_blocks
from .modes import MODE_FIELDS, PRIMARY_FILTER, TOPICS, matching_topics

TAXONOMY_BLOCKS = frozenset((*GROUP_SPACES.values(), "legacy_taxonomy"))


@lru_cache(maxsize=1)
def _default_config():
    return json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf-8"))


def _unit(vector):
    norm = np.linalg.norm(vector)
    return vector / norm if norm > 1e-12 else np.zeros_like(vector)


class RecommendationEngine:
    def __init__(
        self,
        catalog: Sequence[Mapping],
        features: Iterable[Mapping] | None = None,
        *,
        source_tags: Mapping[str, str] | None = None,
        model: str | None = None,
        config: Mapping | None = None,
    ):
        self.game_ids = [game["game_id"] for game in catalog]
        self.positions = {game_id: index for index, game_id in enumerate(self.game_ids)}
        if len(self.positions) != len(self.game_ids):
            raise ValueError("Повторяющийся game_id в каталоге")
        self.genres = [set(game.get("genres") or ()) for game in catalog]
        self.catalog_genres = set().union(*self.genres)
        by_id = {}
        for feature in features or ():
            game_id = feature["game_id"]
            if game_id not in self.positions:
                continue
            if game_id in by_id:
                raise ValueError(f"Повторяющийся game_id в признаках: {game_id}")
            by_id[game_id] = feature
        rows = [by_id.get(game_id, {}) for game_id in self.game_ids]
        self.has_features = bool(by_id)
        self.blocks, resolved, taxonomy = build_blocks(catalog, rows, source_tags)
        self.topics = matching_topics(resolved, taxonomy)
        self.config = config if config is not None else _default_config()
        self.model = model
        if model is not None and model not in self.config["models"]:
            raise ValueError(f"Неизвестная модель: {model}")
        if self.blocks["semantic"].known.any() or any("source_tag_titles" in row for row in rows):
            self.general = dict(self.config["general"])
            if not self.blocks["semantic"].known.any():
                self.general["tfidf"] += self.general.pop("semantic")
        else:
            self.general = {**self.config["models"]["M2"], "legacy_taxonomy": 0.20}

    def _positions(self, ids):
        return {self.positions[item] for item in ids if item in self.positions}

    def _reactions(self, profile):
        dislikes = self._positions(profile.get("dislikes", ()))
        likes = self._positions(profile.get("likes", ())) - dislikes
        return sorted(likes), sorted(dislikes)

    def _signal(self, block, reactions, prior=None, legacy=False):
        likes, dislikes = ([i for i in positions if block.known[i]] for positions in reactions)
        count = len(likes) + len(dislikes)
        vector = np.zeros(block.matrix.shape[1])
        if likes:
            vector += np.asarray(block.matrix[likes].mean(axis=0)).ravel()
        if dislikes:
            vector -= self.config["dislike_weight"] * np.asarray(block.matrix[dislikes].mean(axis=0)).ravel()
        confidence = 1.0 if legacy else count / (count + self.config["reaction_shrinkage"])
        if prior is None or not prior.any():
            return confidence * _unit(vector)
        return _unit(confidence * vector + self.config["genre_prior_weight"] * prior)

    def _unfamiliar(self, preferred, shown):
        familiar = set(preferred)
        for index in shown:
            familiar.update(self.genres[index])
        return self.catalog_genres - familiar

    def mode_options(self, preferred_genres, shown, selection=None):
        new_genres = self._unfamiliar(preferred_genres, self._positions(shown))
        if selection is not None and selection.kind == "explore":
            active = selection.filters.get("genre")
            if active in self.catalog_genres and active not in preferred_genres:
                new_genres.add(active)
        return {
            **{field: [{"value": key, "label": topic.title} for key, topic in topics.items()
                       if self.topics[field][key]] for field, topics in TOPICS.items()},
            "genre": [{"value": genre, "label": genre} for genre in sorted(new_genres)],
        }

    def rank_mode(self, selection, profile, session, excluded_ids, limit=5):
        """Adapter for the product's ModeSelection and session feedback."""
        return self.rank(profile, excluded_ids, limit, mode=selection.kind,
                         filters=selection.filters, session=session)

    def rank(self, profile, excluded_ids, limit=5, *, mode="general", filters=None, session=None):
        return self._rank(profile, excluded_ids, limit, mode, filters or {}, session, False)

    def rank_details(
        self, profile, excluded_ids, limit=5, *, mode="general", filters=None,
        session=None, include_taxonomy=True,
    ):
        """The v0 result plus numeric contributions that sum to the final score."""
        return self._rank(profile, excluded_ids, limit, mode, filters or {}, session, True, include_taxonomy)

    def _weights(self, mode, include_taxonomy=True):
        if mode == "general":
            weights = self.general if self.model is None else self.config["models"][self.model]
        elif not self.has_features:
            weights = self.config["models"]["M2"]
        else:
            weights = dict(self.config["modes"][mode])
            if not self.blocks["semantic"].known.any():
                weights["tfidf"] = weights.get("tfidf", 0) + weights.pop("semantic", 0)
        return {
            name: weight for name, weight in weights.items()
            if weight and (include_taxonomy or name not in TAXONOMY_BLOCKS)
        }

    def _weighted_signals(self, preferred, reactions, session_reactions, weights):
        prior = _unit(np.asarray([name in preferred for name in self.blocks["genres"].names], dtype=float))
        for name, weight in weights.items():
            block = self.blocks[name]
            if not block.known.any():
                continue
            signal = self._signal(
                block, reactions, prior if name == "genres" else None, legacy=name == "legacy_taxonomy"
            )
            yield name, BLOCK_LABELS[name], block, weight * signal
            if session_reactions is not None:
                local = self._signal(block, session_reactions)
                yield (f"session.{name}", f"{BLOCK_LABELS[name]} в сессии", block,
                       (weight * self.config["session_weight"]) * local)

    def interest_details(self, profile, *, mode="general", session=None):
        """Profile vectors used by ranking, with the largest named components per block."""
        result = []
        for key, label, block, vector in self._weighted_signals(
            set(profile.get("genres", ())), self._reactions(profile),
            self._reactions(session) if session is not None else None, self._weights(mode),
        ):
            terms = sorted(range(len(block.names)), key=lambda i: -abs(vector[i]))[:3]
            result.append({
                "block": key, "label": label, "strength": float(np.linalg.norm(vector)),
                "features": [
                    {"id": block.names[i], "title": (block.titles or {}).get(block.names[i], block.names[i]),
                     "value": float(vector[i])}
                    for i in terms if abs(vector[i]) > 1e-12
                ],
            })
        return result

    def _query(self, mode, filters, preferred, excluded):
        query = {
            field: (TOPICS[field][value].title, self.topics[field][value])
            for field, value in filters.items() if field != "genre"
        }
        if mode == "explore":
            target = filters.get("genre")
            if target:
                new = {target} if target in self.catalog_genres and target not in preferred else set()
            else:
                new = self._unfamiliar(preferred, excluded)
            matches = {i for i, genres in enumerate(self.genres) if genres & new}
            query["genre"] = ("Новый жанр", matches)
        return query

    def _rank(self, profile, excluded_ids, limit, mode, filters, session, details, include_taxonomy=True):
        if mode not in MODE_FIELDS or set(filters) - set(MODE_FIELDS[mode]):
            raise ValueError(f"Неверный режим или фильтр: {mode}")
        for field, value in filters.items():
            if field != "genre" and value not in TOPICS[field]:
                raise ValueError(f"Неизвестное значение фильтра {field}: {value}")
        if limit <= 0 or not self.game_ids:
            return []

        preferred = set(profile.get("genres", ()))
        reactions = self._reactions(profile)
        session_reactions = self._reactions(session or {})
        excluded = self._positions(excluded_ids)
        excluded.update(i for positions in (*reactions, *session_reactions) for i in positions)
        candidates = set(range(len(self.game_ids))) - excluded
        query = self._query(mode, filters, preferred, excluded)
        primary = "genre" if mode == "explore" else PRIMARY_FILTER.get(mode)
        if primary in query:
            candidates.intersection_update(query[primary][1])
        elif query:
            candidates.intersection_update(set().union(*(matches for _, matches in query.values())))
        if not candidates:
            return []

        totals = np.zeros(len(self.game_ids))
        components = []
        for key, label, block, vector in self._weighted_signals(
            preferred, reactions, session_reactions if any(session_reactions) else None,
            self._weights(mode, include_taxonomy),
        ):
            if vector.any():
                values = block.matrix @ vector
                totals += values
                components.append((key, label, values, block, vector))
        for field, (label, matches) in query.items():
            values = np.zeros(len(self.game_ids))
            values[sorted(matches)] = self.config["query_weight"]
            totals += values
            components.append((f"filter.{field}", label, values, None, None))

        ranked = sorted(candidates, key=lambda i: (-totals[i], i))[:limit]
        return [self._result(i, totals[i], components, details) for i in ranked]

    def _result(self, index, score, components, details):
        reasons = []
        contributions = []
        for key, label, values, block, vector in components:
            value = float(values[index])
            if value == 0:
                continue
            evidence = block.evidence(index, vector) if block is not None and key != "legacy_taxonomy" else None
            display = f"{label} {value:+.3f}"
            if evidence:
                display += f" («{evidence['title']}» {evidence['value']:+.3f})"
            reasons.append(display)
            if details:
                contributions.append({"block": key, "label": label, "value": value, "feature": evidence})
        result = {"game_id": self.game_ids[index], "score": float(score),
                  "reasons": reasons or ["Фиксированный порядок при равном счёте"]}
        if details:
            result["contributions"] = contributions
        return result
