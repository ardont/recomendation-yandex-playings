import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from src.recommender.io import read_source_tags
from src.recommender.carousels import CarouselRanker

from .artifacts import load_artifacts
from .catalog import ROOT, Catalog, Game, NonEmpty, default_catalog_path
from .modes import ModeRecommender, ModeSelection, ModeState
from .ranking import Explanation
from .research import ResearchReport, research_report
from .storage import Store

FRONTEND = ROOT / "frontend"
DEFAULT_DB = ROOT / "data" / "local" / "product.sqlite3"
BENCHMARK_SNAPSHOT = ROOT / "data" / "experiments" / "stage5" / "benchmark_snapshot.json"


class Genres(BaseModel):
    genres: list[NonEmpty]


class ProfileCreated(BaseModel):
    profile_id: str


class ProfileState(ProfileCreated, Genres):
    started: bool


class CatalogInfo(Genres):
    synthetic: bool


class GameAction(BaseModel):
    game_id: NonEmpty
    event_id: NonEmpty | None = None


class Feedback(GameAction):
    reaction: Literal["like", "dislike"]


class LaunchResult(BaseModel):
    launch_url: str


class RecommendedGame(Game):
    recommendation: Explanation | None = None
    unknown_characteristics: list[str] | None = None


class ProfileEvent(BaseModel):
    event_id: str
    kind: Literal["impression", "feedback", "launch"]
    game_id: str
    reaction: Literal["like", "dislike"] | None
    created_at: str
    title: str | None


@dataclass
class Product:
    catalog: Catalog
    store: Store
    modes: ModeRecommender
    carousels: CarouselRanker

    def game(self, game_id: str) -> Game:
        game = self.catalog.games.get(game_id)
        if game is None:
            raise HTTPException(404, "Игра не найдена в каталоге.")
        return game


def get_product(request: Request, response: Response) -> Product:
    response.headers["Cache-Control"] = "no-store"
    return request.app.state.product


ProductContext = Annotated[Product, Depends(get_product)]
router = APIRouter(prefix="/api")


@router.get("/catalog")
def get_catalog(product: ProductContext) -> CatalogInfo:
    return CatalogInfo(genres=product.catalog.genres, synthetic=product.catalog.synthetic)


@router.post("/profiles", status_code=201)
def create_profile(product: ProductContext) -> ProfileCreated:
    return ProfileCreated(profile_id=product.store.create_profile())


@router.get("/profiles/{profile_id}", response_model=ProfileState)
def get_profile(product: ProductContext, profile_id: str) -> dict:
    return product.store.get_profile(profile_id)


@router.put("/profiles/{profile_id}/genres")
def set_genres(product: ProductContext, profile_id: str, selection: Genres) -> Genres:
    return Genres(genres=product.store.set_genres(profile_id, selection.genres))


@router.get("/profiles/{profile_id}/next")
def get_next(product: ProductContext, profile_id: str) -> RecommendedGame | None:
    result = product.store.next_game(profile_id, product.modes)
    if result is None:
        return None
    game_id, explanation = result
    return RecommendedGame(
        **product.catalog.games[game_id].model_dump(),
        recommendation=explanation, unknown_characteristics=product.modes.unknown.get(game_id),
    )


@router.get("/carousels")
def cold_carousels(product: ProductContext) -> list[dict]:
    empty = {"genres": [], "likes": [], "dislikes": []}
    rows = product.carousels.rank(empty, empty, set(), limit_rows=6, limit_items=5)
    for row in rows:
        for item in row["items"]:
            item["game"] = product.catalog.games[item["game_id"]].model_dump()
    return rows


@router.get("/profiles/{profile_id}/carousels")
def get_carousels(product: ProductContext, profile_id: str) -> list[dict]:
    state = product.store.research_state(profile_id, product.catalog.games)
    selection = state.selection
    context = {**selection.filters, "time_minutes": selection.time_minutes}
    rows = product.carousels.rank(state.profile, state.session, state.excluded, context=context, limit_rows=6, limit_items=5)
    for row in rows:
        for item in row["items"]:
            item["game"] = product.catalog.games[item["game_id"]].model_dump()
    return rows


@router.get("/profiles/{profile_id}/mode", response_model_exclude_none=True)
def get_mode(product: ProductContext, profile_id: str) -> ModeState:
    return product.store.mode(profile_id, product.modes)


@router.get("/profiles/{profile_id}/interests")
def get_interests(product: ProductContext, profile_id: str) -> dict:
    state = product.store.research_state(profile_id, product.catalog.games)
    named_blocks = {"genres", "source_tags", "mechanics", "skills", "motivation", "spaces", "events", "pace_mood", "sessions", "actions"}
    signals = []
    for entry in product.modes.engine.interest_details(state.profile, mode="general"):
        if entry["block"] not in named_blocks:
            continue
        features = [feature for feature in entry["features"] if feature["value"] != 0]
        if features:
            signals.append({"label": entry["label"], "features": features})
    return {"likes": len(state.profile["likes"]), "dislikes": len(state.profile["dislikes"]),
            "session_active": state.selection.temporary, "session_likes": len(state.session["likes"]),
            "session_dislikes": len(state.session["dislikes"]), "signals": signals}


@router.get("/profiles/{profile_id}/research")
def get_research(product: ProductContext, profile_id: str) -> ResearchReport:
    state = product.store.research_state(profile_id, product.catalog.games)
    return research_report(product.modes, state)


@router.get("/research/benchmarks", response_class=FileResponse, include_in_schema=False)
def get_benchmarks():
    return FileResponse(BENCHMARK_SNAPSHOT, media_type="application/json")


@router.put("/profiles/{profile_id}/mode", status_code=204)
def set_mode(product: ProductContext, profile_id: str, selection: ModeSelection) -> None:
    product.store.set_mode(profile_id, selection, product.modes)


@router.post("/profiles/{profile_id}/feedback", status_code=204)
def submit_feedback(product: ProductContext, profile_id: str, feedback: Feedback) -> None:
    product.game(feedback.game_id)
    product.store.feedback(profile_id, feedback.game_id, feedback.reaction, feedback.event_id)


@router.get("/profiles/{profile_id}/saved")
def get_saved(product: ProductContext, profile_id: str) -> list[Game]:
    games = product.catalog.games
    return [games[game_id] for game_id in product.store.saved(profile_id) if game_id in games]


@router.get("/profiles/{profile_id}/events")
def get_events(product: ProductContext, profile_id: str) -> list[ProfileEvent]:
    events = []
    for row in product.store.events(profile_id):
        game = product.catalog.games.get(row["game_id"])
        events.append(ProfileEvent(**dict(row), title=game.title if game else None))
    return events


@router.post("/profiles/{profile_id}/launch")
def launch_game(product: ProductContext, profile_id: str, action: GameAction) -> LaunchResult:
    game = product.game(action.game_id)
    product.store.launch(profile_id, action.game_id, action.event_id)
    return LaunchResult(launch_url=game.launch_url)


@router.post("/profiles/{profile_id}/reset", status_code=204)
def reset_profile(product: ProductContext, profile_id: str) -> None:
    product.store.reset(profile_id)


def create_app(
    *, database_path: Path | None = None, catalog_path: Path | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        selected_catalog = catalog_path or Path(
            os.environ.get("RECO_CATALOG_PATH") or default_catalog_path()
        )
        catalog = Catalog(selected_catalog)
        features_path = os.environ.get("RECO_FEATURES_PATH")
        taxonomy_path = os.environ.get("RECO_TAXONOMY_PATH")
        artifacts = load_artifacts(
            catalog,
            Path(features_path) if features_path else None,
            Path(taxonomy_path) if taxonomy_path else None,
        )
        source_tags = os.environ.get("RECO_SOURCE_TAGS_PATH")
        store = Store(database_path or Path(os.environ.get("RECO_DB_PATH") or DEFAULT_DB))
        modes = ModeRecommender(catalog, artifacts, read_source_tags(source_tags) if source_tags else None)
        app.state.product = Product(catalog, store, modes, CarouselRanker(modes.engine))
        yield

    app = FastAPI(title="Во что сыграть дальше?", lifespan=lifespan)
    app.include_router(router)
    app.mount("/assets", StaticFiles(directory=FRONTEND), name="assets")

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(FRONTEND / "index.html")

    @app.get("/research", include_in_schema=False)
    def research():
        return FileResponse(FRONTEND / "research.html")

    @app.get("/research/benchmarks", include_in_schema=False)
    def benchmarks():
        return FileResponse(FRONTEND / "benchmarks.html")

    @app.get("/demo", response_class=HTMLResponse, include_in_schema=False)
    def demo(game_id: str, product: ProductContext) -> str:
        game = product.game(game_id)
        if not game.synthetic:
            raise HTTPException(404)
        title = escape(game.title)
        return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} — демонстрационный переход</title>
  <link rel="stylesheet" href="/assets/styles.css">
</head>
<body class="demo-page">
  <main class="panel demo-panel">
    <p class="catalog-label"><span></span>Синтетическая запись</p>
    <h1>{title}</h1>
    <p>Демонстрационная страница перехода к игре.</p>
    <a class="button button-primary" href="/">Вернуться к подбору</a>
  </main>
</body>
</html>"""

    return app


app = create_app()
