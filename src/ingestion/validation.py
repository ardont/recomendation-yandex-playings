"""Quality checks for a locally supplied, authorized catalog v0 package."""

import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .catalog import CatalogError, ImportResult, _url


MIN_REAL_GAMES = 30


def validate_real_catalog(result: ImportResult, *, minimum_games: int = MIN_REAL_GAMES) -> dict:
    errors = []
    source = result.report.get("source") or {}
    if source.get("kind") != "authorized" or not source.get("permission_ref"):
        errors.append("An authorized source with permission_ref is required")
    if len(result.catalog) < minimum_games:
        errors.append(f"Expected at least {minimum_games} real games, got {len(result.catalog)}")
    duplicates = result.report.get("duplicate_game_ids") or {}
    if duplicates:
        errors.append(f"Duplicate game IDs: {', '.join(duplicates)}")

    urls = [("source.source_url", source.get("source_url"))]
    missing = dict.fromkeys(("image_url", "how_to_play", "source_tags"), 0)
    for game in result.catalog:
        game_id = game["game_id"]
        if game["synthetic"]:
            errors.append(f"{game_id}: synthetic game in a real delivery")
        if not game["description"].strip() or not game["genres"]:
            errors.append(f"{game_id}: description and at least one genre are required")
        for field in ("launch_url", "source_url"):
            urls.append((f"{game_id}.{field}", game[field]))
        if game["image_url"] is not None:
            urls.append((f"{game_id}.image_url", game["image_url"]))
        for field in missing:
            missing[field] += not game[field]
    for row in result.source_tags or ():
        urls.append((f"source_tags.{row['tag_id']}.source_url", row["source_url"]))
    for row in result.memberships:
        urls.append((f"{row['game_id']}.membership.source_url", row["source_url"]))

    for field, url in urls:
        try:
            host = urlsplit(_url(url, field)).hostname.rstrip(".").casefold()
            if host == "invalid" or host.endswith(".invalid"):
                errors.append(f"{field}: .invalid is reserved for synthetic records")
        except CatalogError as error:
            errors.append(str(error))
    return {
        "valid": not errors,
        "real_games": sum(not game["synthetic"] for game in result.catalog),
        "minimum_games": minimum_games,
        "duplicate_game_ids": duplicates,
        "missing_optional_fields": missing,
        "source": source,
        "errors": errors,
        "launch_url_checks": None,
    }


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_launch_urls(
    catalog: list[dict], *, timeout: float = 5, interval: float = 1, stop_on_block: bool = False,
) -> list[dict]:
    """Make one HEAD request per URL and record reachability without following redirects."""
    opener = build_opener(_NoRedirect())
    by_url = {}
    for game in catalog:
        by_url.setdefault(game["launch_url"], []).append(game["game_id"])
    results = []
    previous_start = None
    for url, game_ids in by_url.items():
        if previous_start is not None:
            time.sleep(max(0.0, previous_start + interval - time.monotonic()))
        previous_start = time.monotonic()
        result = {"url": url, "game_ids": game_ids, "status": None, "error": None}
        try:
            request = Request(url, method="HEAD", headers={"User-Agent": "GameCatalogValidation/1.0"})
            with opener.open(request, timeout=timeout) as response:
                result["status"] = response.status
        except HTTPError as error:
            result["status"] = error.code
            error.close()
        except (URLError, OSError, ValueError) as error:
            result["error"] = str(error)
        results.append(result)
        if stop_on_block and result["status"] in {403, 429}:
            break
    return results
