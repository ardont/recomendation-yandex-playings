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

from .artifacts import load_artifacts
from .carousel_ranking import load_evidence
from .carousel_analytics import router as carousel_analytics_router
from .carousels import Carousels, router as carousel_router
from .catalog import ROOT, Catalog, Game, NonEmpty, default_catalog_path
from .modes import ModeRecommender, ModeSelection, ModeState
from .ranking import Explanation
from .release_snapshot import load_release_snapshot, snapshot_taxonomy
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
    snapshot_id: str | None = None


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
    kind: Literal["impression", "feedback", "launch", "skip", "undo", "save"]
    game_id: str
    reaction: Literal["like", "dislike"] | None
    created_at: str
    title: str | None


@dataclass
class Product:
    catalog: Catalog
    store: Store
    modes: ModeRecommender
    snapshot_id: str | None = None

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


@router.get("/catalog", response_model_exclude_none=True)
def get_catalog(product: ProductContext) -> CatalogInfo:
    return CatalogInfo(
        genres=product.catalog.genres, synthetic=product.catalog.synthetic, snapshot_id=product.snapshot_id,
    )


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


@router.get("/profiles/{profile_id}/mode", response_model_exclude_none=True)
def get_mode(product: ProductContext, profile_id: str) -> ModeState:
    return product.store.mode(profile_id, product.modes)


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
        snapshot_setting = os.environ.get("RECO_SNAPSHOT_PATH")
        snapshot = Path(snapshot_setting).resolve(strict=True) if snapshot_setting else None
        catalog_override = catalog_path or os.environ.get("RECO_CATALOG_PATH")
        features_override = os.environ.get("RECO_FEATURES_PATH")
        evidence_override = os.environ.get("RECO_EVIDENCE_PATH")
        taxonomy_setting = os.environ.get("RECO_TAXONOMY_PATH")
        taxonomy = Path(taxonomy_setting) if taxonomy_setting else snapshot_taxonomy(snapshot) if snapshot else None
        source_tags = os.environ.get("RECO_SOURCE_TAGS_PATH")
        manifest_sha = os.environ.get("RECO_SNAPSHOT_MANIFEST_SHA256")
        snapshot_id = None
        if manifest_sha is not None:
            if snapshot is None or any((catalog_override, features_override, evidence_override, source_tags)):
                raise ValueError("Для закреплённого манифеста задайте RECO_SNAPSHOT_PATH и при необходимости таксономию")
            release = load_release_snapshot(snapshot, taxonomy, manifest_sha)
            catalog, artifacts, evidence = release.catalog, release.artifacts, release.evidence
            snapshot_id = release.snapshot_id
        else:
            snapshot_catalog = snapshot / "catalog_ml.json" if snapshot else None
            catalog = Catalog(Path(catalog_override or snapshot_catalog or default_catalog_path()))
            features = Path(features_override) if features_override else snapshot / "game_features.jsonl" if snapshot else None
            artifacts = load_artifacts(catalog, features, taxonomy)
            evidence_path = Path(evidence_override) if evidence_override else snapshot / "game_evidence.jsonl" if snapshot else None
            evidence = load_evidence(evidence_path, catalog)
        store = Store(database_path or Path(os.environ.get("RECO_DB_PATH") or DEFAULT_DB))
        modes = ModeRecommender(catalog, artifacts, read_source_tags(source_tags) if source_tags else None)
        app.state.product = Product(catalog, store, modes, snapshot_id)
        app.state.shelves = Carousels(store, modes, evidence, snapshot_id=snapshot_id)
        yield

    app = FastAPI(title="Во что сыграть дальше?", lifespan=lifespan)
    # Research/admin only on loopback. TestClient bypass for injected test database.
    @app.middleware("http")
    async def local_research_only(request: Request, call_next):
        path = request.url.path
        if path == "/admin" or path.startswith("/research") or path.startswith("/api/research"):
            host = request.url.hostname
            client = request.client.host if request.client else ""
            testing = database_path is not None and client == "testclient" and host == "testserver"
            loopback = client in {"127.0.0.1", "::1"} and host in {"127.0.0.1", "::1", "localhost"}
            forwarded = any(k in request.headers for k in ("forwarded","x-forwarded-for","x-forwarded-host"))
            if not testing and (not loopback or forwarded):
                return Response(status_code=403)
        response = await call_next(request)
        if path.startswith("/api/") or path == "/admin":
            response.headers["Cache-Control"] = "no-store"
        return response
    app.include_router(router)
    app.include_router(carousel_router)
    app.include_router(carousel_analytics_router)
    from .final_views import router as final_views_router
    app.include_router(final_views_router)
    from .product_metrics import router as product_metrics_router
    app.include_router(product_metrics_router)
    app.mount("/assets", StaticFiles(directory=FRONTEND), name="assets")

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(FRONTEND / "shelves.html")

    @app.get("/profile", include_in_schema=False)
    def final_profile():
        return FileResponse(FRONTEND / "profile.html")

    @app.get("/admin", include_in_schema=False)
    def final_admin():
        return FileResponse(FRONTEND / "admin.html")

    @app.get("/pick", include_in_schema=False)
    def pick():
        return FileResponse(FRONTEND / "index.html")

    @app.get("/research/carousels", include_in_schema=False)
    def carousel_research():
        return FileResponse(FRONTEND / "carousel-research.html")

    @app.get("/research", include_in_schema=False)
    def research():
        return FileResponse(FRONTEND / "research.html")

    @app.get("/api/research/enrichment-demo")
    def enrichment_demo(request: Request):
        demo = request.app.state.shelves.demo
        return {"synthetic": True, "snapshots": demo.snapshots, "trace": demo.trace}

    @app.get("/api/research/real-enrichment-demo")
    def real_enrichment_demo(request: Request):
        return request.app.state.shelves.demo.real_replay

    @app.get("/research/analytics", include_in_schema=False)
    def analytics():
        return FileResponse(FRONTEND / "carousel-analytics.html")

    @app.get("/research/benchmarks", include_in_schema=False)
    def benchmarks():
        return FileResponse(FRONTEND / "benchmarks.html")

    @app.get("/demo", response_class=HTMLResponse, include_in_schema=False)
    def demo(game_id: str, product: ProductContext, surface: Literal["shelf", "pick"] = "pick") -> str:
        game = product.game(game_id)
        if not game.synthetic:
            raise HTTPException(404)
        title = escape(game.title)
        return_path = "/?resume=1" if surface == "shelf" else "/pick"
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
    <a class="button button-primary" href="{return_path}">Вернуться к подбору</a>
  </main>
</body>
</html>"""

    return app


app = create_app()
