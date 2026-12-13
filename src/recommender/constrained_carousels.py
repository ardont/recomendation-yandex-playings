"""Opt-in Stage 7 candidates. The integrated Product uses CarouselRanker."""

from statistics import mean

from scipy.stats import rankdata

from .carousel_evidence import context_values
from .carousels import CarouselRanker, _reasons


MIN_INTENT_STRENGTH = .70
MIN_INTENT_ITEMS = 3
COVERAGE_SHRINKAGE = .50
QUALITY_WEIGHT = .16


class ConstrainedCarouselRanker(CarouselRanker):
    """Reserve the first row; allow only an explicitly supported session override."""

    def __init__(self, engine, definitions=None, game_evidence=None, *, first="intent", shrink_items=False,
                 calibrate_rows=False):
        super().__init__(engine, definitions, game_evidence)
        if first not in ("free", "anchor", "intent"):
            raise ValueError(f"Unknown first-row policy: {first}")
        self.first = first
        self.shrink_items = shrink_items
        self.calibrate_rows = calibrate_rows

    def _prepare_rows(self, rows, limit_items):
        reference = next((row.items for row in rows if row.definition.feed_id == "for-you"), None)
        if not self.calibrate_rows or not reference:
            return rows
        # Midranks handle ties, including the zero-profile fallback.
        percentiles = (rankdata([item["score"] for item in reference]) - .5) / len(reference)
        by_id = dict(zip((item["game_id"] for item in reference), percentiles, strict=True))
        for row in rows:
            top = row.items[:min(3, limit_items)]
            del row.factors["candidate_quality"]
            row.factors["common_candidate_quality"] = QUALITY_WEIGHT * mean(
                float(by_id.get(item["game_id"], .5)) for item in top
            )
        return rows

    def _first_row(self, rows, options, context, limit_items):
        if self.first == "free":
            return None
        options_by_feed = {rows[option[1]].definition.feed_id: option for option in options}
        intent = options_by_feed.get("today")
        requested, _ = context_values({key: (context or {}).get(key) for key in ("goal", "theme")})
        if self.first == "intent" and intent:
            filters = rows[intent[1]].definition.filters
            pure_genre = bool(filters.get("genres")) and not filters.get("require_context")
            if requested or pure_genre:
                count = min(MIN_INTENT_ITEMS, limit_items)
                witness = intent[2][:count]
                if len(witness) == count and all(pure_genre or self._strong_topic(item) for item in witness):
                    return intent, f"Первый ряд по явной цели сессии, подтверждено игр {count}"
        if anchor := options_by_feed.get("for-you"):
            return anchor, "Основная лента интересов на первом месте"
        return None

    @staticmethod
    def _strong_topic(item):
        evidence = item["diagnostics"]["theme_evidence"]
        return bool(evidence) and min(row["strength"] for row in evidence) >= MIN_INTENT_STRENGTH

    def _apply_strategy(self, feed, request, items):
        if not self.shrink_items:
            return items
        maximum = max((item["diagnostics"]["active_weight"] for item in items), default=0.0)
        if not maximum:
            return items
        adjusted = []
        for item in items:
            support = item["diagnostics"]["active_weight"] / maximum
            penalty = -max(0.0, item["score"]) * COVERAGE_SHRINKAGE * (1 - support)
            if penalty < -1e-12:
                parts = [*item["contributions"], {"block": "feature_coverage",
                         "label": "Неполное покрытие весов этой ленты", "value": penalty, "feature": None}]
                item = {**item, "score": item["score"] + penalty, "contributions": parts,
                        "reasons": _reasons(parts, ""),
                        "diagnostics": {**item["diagnostics"], "relative_active_weight": support}}
            adjusted.append(item)
        return sorted(adjusted, key=lambda item: (-item["score"], item["_index"]))
