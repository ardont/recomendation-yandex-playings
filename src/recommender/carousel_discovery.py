"""Mine thematic rules and review them without retaining personal history."""

from collections import defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import combinations
from math import sqrt

from .carousel_evidence import number
from .carousels import FeedDefinition


MIN_GAMES = 4
MIN_SUPPORT_PROFILES = 5
MIN_EXPERIMENT_PROFILES = 30
MIN_VISIBLE_IMPRESSIONS = 150
MIN_SELECTION_LOWER_BOUND = .15
MAX_NEGATIVE_UPPER_BOUND = .35
MIN_DIVERSITY = .35


@dataclass(frozen=True)
class DiscoveredFeed:
    definition: FeedDefinition
    unique_games: int
    genre_count: int
    positive_profiles: int
    source: str


def discover_candidates(ranker, game_ids, *, aggregate_support=None, private_likes=(), synthetic_demo=False, limit=6):
    """Propose frequent trait pairs in a fixed catalog split.

    Aggregate support is keyed by a sorted pair of traits and contains distinct-profile
    counts from actual positive feedback. Private likes affect candidate ordering in
    memory and are absent from returned objects.
    """
    engine, evidence = ranker.engine, ranker.evidence
    available = engine._positions(game_ids)
    private = engine._positions(private_likes)
    aggregates = aggregate_support or {}
    memberships = defaultdict(set)
    if limit <= 0:
        return []
    for index in sorted(available):
        for pair in combinations(sorted(evidence.traits[index]), 2):
            memberships[pair].add(index)

    ranked = []
    for pair, members in memberships.items():
        if len(members) < MIN_GAMES:
            continue
        genres = set().union(*(engine.genres[index] for index in members))
        if len(genres) < 2:
            continue
        support = aggregates.get(pair, 0)
        if type(support) is not int or support < 0:
            raise ValueError(f"{pair}: нужно число уникальных профилей")
        # Likes outside the mining split can guide the private view without adding support.
        private_matches = sum(all(evidence.match(index, key) > 0 for key in pair) for index in private)
        if synthetic_demo:
            source, support = "synthetic_catalog_demo", 0
        elif support >= MIN_SUPPORT_PROFILES:
            source = "catalog_and_aggregate_feedback"
        elif private_matches:
            source = "private_candidate"
        else:
            continue
        priority = private_matches if source == "private_candidate" else 0
        ranked.append((pair, members, len(genres), support, priority, source))

    result, accepted = [], []
    for pair, members, genres, support, _, source in sorted(
        ranked, key=lambda row: (row[5] == "private_candidate", -row[4], -row[3], -len(row[1]), -row[2], row[0]),
    ):
        if any(len(members & other) / len(members | other) > .70 for other in accepted):
            continue
        accepted.append(members)
        identity = sha256("\0".join(pair).encode()).hexdigest()[:16]
        labels = [evidence.label(min(members), key)[1] for key in pair]
        definition = FeedDefinition(
            feed_id=f"discovery-{identity}", version="1", title=" × ".join(labels),
            scope="personal", objective="frequent_characteristics",
            filters={"all_features": pair},
            weights={"theme": .60, "source_tags": .16, "semantic": .14, "mechanics": .10},
            lifecycle="candidate",
        )
        result.append(DiscoveredFeed(definition, len(members), genres, support, source))
        if len(result) == limit:
            break
    return result


def _wilson(successes, trials):
    z = 1.959963984540054
    share = successes / trials
    denominator = 1 + z * z / trials
    center = (share + z * z / (2 * trials)) / denominator
    radius = z * sqrt(share * (1 - share) / trials + z * z / (4 * trials * trials)) / denominator
    return max(0.0, center - radius), min(1.0, center + radius)


def promotion_check(candidate, stats=None):
    """Evaluate the predeclared promotion gates for an immutable feed version."""
    stats = stats or {}
    feed = candidate.definition
    failures = []
    if (candidate.source != "catalog_and_aggregate_feedback" or candidate.positive_profiles < MIN_SUPPORT_PROFILES
        or candidate.unique_games < MIN_GAMES or candidate.genre_count < 2):
        failures.append("catalog_and_distinct_profile_support")
    if (stats.get("synthetic") is not False or stats.get("simulated") is not False
        or (stats.get("feed_id"), stats.get("version")) != (feed.feed_id, feed.version)):
        failures.append("real_metrics_for_version")
    if stats.get("position_control") not in ("randomized", "counterbalanced"):
        failures.append("position_control")
    impressions, profiles = stats.get("visible_impressions"), stats.get("unique_profiles")
    selections, negatives = stats.get("selections"), stats.get("negative_reactions")
    diversity = stats.get("intra_list_diversity")
    if not number(diversity, MIN_DIVERSITY):
        failures.append("diversity")
    if (type(impressions) is not int or type(profiles) is not int
        or not MIN_EXPERIMENT_PROFILES <= profiles <= impressions or impressions < MIN_VISIBLE_IMPRESSIONS):
        failures.append("sample_size")
    selection_ci = negative_ci = None
    if (all(type(value) is int for value in (impressions, selections, negatives))
        and impressions > 0 and min(selections, negatives) >= 0 and max(selections, negatives) <= impressions):
        selection_ci = _wilson(selections, impressions)
        negative_ci = _wilson(negatives, impressions)
        if selection_ci[0] < MIN_SELECTION_LOWER_BOUND:
            failures.append("selection_lower_bound")
        if negative_ci[1] > MAX_NEGATIVE_UPPER_BOUND:
            failures.append("negative_upper_bound")
    else:
        failures.append("attributed_outcomes")
    return {"eligible": not failures, "failed_checks": failures,
            "selection_95ci": selection_ci, "negative_95ci": negative_ci}


def advance(candidate, *, approved=False, stats=None):
    """Review one transition. No callback, scheduler or registry writes."""
    feed = candidate.definition
    if approved is not True:
        return candidate
    can_experiment = (candidate.source == "synthetic_catalog_demo"
                      or candidate.source == "catalog_and_aggregate_feedback"
                      and candidate.positive_profiles >= MIN_SUPPORT_PROFILES)
    if feed.lifecycle == "candidate" and can_experiment and candidate.unique_games >= MIN_GAMES and candidate.genre_count >= 2:
        return replace(candidate, definition=replace(feed, lifecycle="experimental"))
    if feed.lifecycle == "experimental" and promotion_check(candidate, stats)["eligible"]:
        return replace(candidate, definition=replace(feed, lifecycle="global", scope="global"))
    return candidate
