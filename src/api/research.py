from pydantic import BaseModel

from .catalog import Game
from .modes import ModeRecommender, ModeSelection
from .ranking import Contribution, FeatureInfluence, Profile, RankedGame, Reaction
from .storage import RankingState

TOP = 5


class Coverage(BaseModel):
    taxonomy_version: str | None
    semantic_model: str | None
    games: int
    semantic: int
    source_tags: int
    taxonomy: int


class FeedbackInfo(BaseModel):
    title: str
    reaction: Reaction
    temporary: bool


class Interest(BaseModel):
    block: str
    label: str
    before_strength: float | None
    strength: float
    before_features: list[FeatureInfluence]
    features: list[FeatureInfluence]


class ResearchGame(BaseModel):
    game_id: str
    title: str
    genres: list[str]
    session_minutes: int | None
    unknown_characteristics: int | None
    before_position: int | None
    position: int
    without_taxonomy_position: int | None
    score: float
    contributions: list[Contribution]


class ResearchReport(BaseModel):
    synthetic: bool
    coverage: Coverage
    selection: ModeSelection
    profile: Profile
    session: Profile
    feedback: FeedbackInfo | None
    interests: list[Interest]
    excluded_count: int
    ranked: list[ResearchGame]
    cross_genre: list[ResearchGame]


def titles(profile: Profile, games: dict[str, Game]) -> Profile:
    return {
        "genres": profile["genres"],
        "likes": [games[game_id].title for game_id in profile["likes"]],
        "dislikes": [games[game_id].title for game_id in profile["dislikes"]],
    }


def research_report(modes: ModeRecommender, state: RankingState) -> ResearchReport:
    selection, profile, session, excluded = state.selection, state.profile, state.session, state.excluded
    engine, games = modes.engine, modes.catalog.games
    ranked = modes.rank(selection, profile, session, excluded)
    ablated = modes.rank(selection, profile, session, excluded, include_taxonomy=False)
    before = []
    before_interests = {}
    feedback = None
    if state.feedback:
        previous_profile, previous_session = state.feedback.without_reaction(profile, session)
        before = modes.rank(selection, previous_profile, previous_session, excluded)
        before_interests = {
            entry["block"]: entry for entry in engine.interest_details(
                previous_profile, mode=selection.kind, session=previous_session if selection.temporary else None,
            )
        }
        feedback = FeedbackInfo(
            title=games[state.feedback.game_id].title,
            reaction=state.feedback.reaction, temporary=state.feedback.temporary,
        )
    after_interests = engine.interest_details(
        profile, mode=selection.kind, session=session if selection.temporary else None,
    )
    interests = [
        Interest(
            **entry, before_strength=before_interests.get(entry["block"], {}).get("strength"),
            before_features=before_interests.get(entry["block"], {}).get("features", []),
        )
        for entry in after_interests
    ]
    before_positions = {row["game_id"]: i for i, row in enumerate(before, 1)}
    ablated_positions = {row["game_id"]: i for i, row in enumerate(ablated, 1)}
    comparison_ids = {row["game_id"] for row in ranked[:TOP] + ablated[:TOP]}

    def card(row: RankedGame, position: int, comparison: bool = True) -> ResearchGame:
        game_id = row["game_id"]
        game = games[game_id]
        unknown = modes.unknown.get(game_id)
        return ResearchGame(
            game_id=game_id, title=game.title, genres=game.genres, session_minutes=game.session_minutes,
            unknown_characteristics=None if unknown is None else len(unknown),
            before_position=before_positions.get(game_id) if comparison else None,
            position=position, without_taxonomy_position=ablated_positions.get(game_id) if comparison else None,
            score=row["score"], contributions=row["contributions"],
        )

    explore = modes.rank(ModeSelection(kind="explore", time_minutes=selection.time_minutes), profile, session, excluded)
    taxonomy = modes.artifacts.taxonomy
    return ResearchReport(
        synthetic=modes.catalog.synthetic,
        coverage=Coverage(
            taxonomy_version=taxonomy.version if taxonomy else None,
            semantic_model=next((row.semantic_model_version for row in modes.artifacts.rows if row.semantic_embedding), None),
            games=len(games), semantic=int(engine.blocks["semantic"].known.sum()),
            source_tags=int(engine.blocks["source_tags"].known.sum()),
            taxonomy=int(engine.blocks["legacy_taxonomy"].known.sum()),
        ),
        selection=selection, profile=titles(profile, games), session=titles(session, games), feedback=feedback,
        interests=interests, excluded_count=len(excluded.intersection(games)),
        ranked=[card(row, i) for i, row in enumerate(ranked, 1) if row["game_id"] in comparison_ids],
        cross_genre=[card(row, i, False) for i, row in enumerate(explore[:3], 1)],
    )
