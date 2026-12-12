import json
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, field_validator

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "data" / "fixtures"
PROCESSED = ROOT / "data" / "processed"
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Game(BaseModel):
    game_id: NonEmpty
    title: NonEmpty
    description: str
    genres: list[NonEmpty]
    launch_url: NonEmpty
    image_url: str | None = None
    how_to_play: str | None = None
    source_tags: list[str] = Field(default_factory=list)
    source_url: str | None = None
    collected_at: str | None = None
    synthetic: bool = False
    session_minutes: Annotated[int, Field(strict=True, gt=0)] | None = None

    @field_validator("launch_url", "image_url")
    @classmethod
    def validate_browser_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        url = urlsplit(value)
        if url.scheme in {"http", "https"} and url.hostname:
            return value
        if value.startswith("/") and not value.startswith("//") and "\\" not in value:
            return value
        raise ValueError("Ожидается URL http(s) или локальный путь от корня")


def default_catalog_path() -> Path:
    for path in (PROCESSED / "catalog.json", FIXTURES / "dev_catalog.json"):
        if path.is_file():
            return path
    return FIXTURES / "product_catalog.json"


class Catalog:
    def __init__(self, path: Path):
        rows = json.loads(path.read_text(encoding="utf-8"))
        self._load(rows, path.resolve().is_relative_to(FIXTURES), path)

    @classmethod
    def from_rows(cls, rows):
        catalog = cls.__new__(cls)
        catalog._load(rows, False, "каталог витрины")
        return catalog

    def _load(self, rows, fixture, label):
        games = TypeAdapter(list[Game]).validate_python(rows)
        self.games: dict[str, Game] = {}
        self.rows: list[dict] = []
        for row, game in zip(rows, games, strict=True):
            if game.game_id in self.games:
                raise ValueError(f"{label}: повторяется game_id {game.game_id!r}")
            game.synthetic = fixture or game.synthetic
            self.rows.append({**row, **game.model_dump()})
            launch_host = urlsplit(game.launch_url).hostname or ""
            if game.synthetic and launch_host.endswith(".invalid"):
                game.launch_url = "/demo?" + urlencode({"game_id": game.game_id})
            self.games[game.game_id] = game

        self.genres = sorted({genre for game in games for genre in game.genres})
        self.synthetic = fixture or (bool(games) and all(game.synthetic for game in games))
