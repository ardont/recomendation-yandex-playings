"""Collect authorized metadata from public Yandex Games HTML into a catalog v0 package."""

import argparse
import datetime as dt
import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from html.parser import HTMLParser
from itertools import zip_longest
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from src.ingestion.export import _publish

ROOT = "https://yandex.ru/games/"
HOSTS = {"yandex.ru", "www.yandex.ru"}
APP = re.compile(r"^/games/app/(?:[^/]+-)?([0-9]+)/?$")
SLUG = re.compile(r"[a-z0-9_-]+")
CATEGORY = re.compile(r"/games/category/([a-z0-9_-]+)/?")
CATEGORIES = ("puzzles", "race", "strategy", "simulator", "casual", "arcade", "adventure", "economic")
COLLECTIONS = {"new", "editors_choice"}
GENRES = {
    "головоломки": "puzzles", "головоломка": "puzzles", "puzzle": "puzzles", "puzzles": "puzzles",
    "гонки": "race", "гоночные игры": "race", "racing": "race", "race": "race",
    "стратегии": "strategy", "strategy": "strategy", "симуляторы": "simulator",
    "simulation": "simulator", "simulator": "simulator", "казуальные": "casual", "casual": "casual",
    "аркады": "arcade", "arcade": "arcade", "приключения": "adventure", "adventure": "adventure",
    "экономические": "economic", "economic": "economic", "action": "action", "экшен": "action",
    "role-playing": "role", "ролевые": "role", "role": "role", "midcore": "midcore",
}
CACHE_VERSION = 1
MAX_HTML = 8 * 1024 * 1024


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def public_url(url):
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if (parts.scheme != "https" or parts.hostname not in HOSTS or parts.username is not None
            or parts.port not in (None, 443)
            or not (APP.fullmatch(path) or CATEGORY.fullmatch(path)
                    or path in ("/games", "/games/tags", "/games/all-games"))):
        raise ValueError("unsupported public Yandex Games page")
    if path == "/games":
        path += "/"
    # The only pagination used is the links printed on the public all-games index.
    query = parts.query if path == "/games/all-games" and re.fullmatch(r"page=[1-9][0-9]*", parts.query) else ""
    return urlunsplit(("https", parts.hostname, path, query, ""))


def game_id(url):
    match = APP.fullmatch(urlsplit(url).path)
    return match.group(1) if match else None


class SourceRestricted(ValueError):
    pass


class RestrictedRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            target = public_url(newurl)
        except ValueError as error:
            raise SourceRestricted("redirect outside supported public pages") from error
        return super().redirect_request(req, fp, code, msg, headers, target)


class Page(HTMLParser):
    SCRIPTS = {"__appData__", "__appState__", "__playPageData__"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.ld = []
        self.scripts = {}
        self.canonical = None
        self.challenge = False
        self.reading_title = False
        self.title = []
        self.script = None
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonical = attrs.get("href")
        if tag == "script":
            if (attrs.get("type") or "").lower() == "application/ld+json":
                self.script = "ld"
            elif attrs.get("id") in self.SCRIPTS:
                self.script = attrs["id"]
        if tag == "title":
            self.reading_title = True
        if tag == "form" and "captcha" in (attrs.get("action") or "").casefold():
            self.challenge = True

    def handle_data(self, data):
        if self.script is not None:
            self.buffer.append(data)
        if self.reading_title:
            self.title.append(data)

    def handle_endtag(self, tag):
        if tag == "title":
            self.reading_title = False
        if tag != "script" or self.script is None:
            return
        try:
            value = json.loads("".join(self.buffer))
        except (ValueError, RecursionError):
            value = None
        if self.script == "ld" and value is not None:
            self.ld.append(value)
        elif isinstance(value, dict):
            self.scripts[self.script] = value
        self.script = None
        self.buffer.clear()


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def strings(value):
    if isinstance(value, str):
        return [value]
    return [text for text in value if isinstance(text, str)] if isinstance(value, list) else []


def clean(value):
    if not isinstance(value, str):
        return ""

    class Text(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts = []

        def handle_data(self, data):
            self.parts.append(data)

    parser = Text()
    parser.feed(value)
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def mapping(value):
    return value if isinstance(value, dict) else {}


def list_values(value):
    return value if isinstance(value, list) else []


def unique(iterable):
    return list(dict.fromkeys(iterable))


def numeric_ids(values):
    return unique(str(value) for value in list_values(values) if re.fullmatch(r"[1-9][0-9]*", str(value)))


def text_list(values):
    return unique(text for raw in strings(values) if (text := clean(raw)))


def score(value, low, high):
    return value if type(value) in (float, int) and low <= value <= high else None


def count(value):
    return value if type(value) is int and value >= 0 else None


def flag(value):
    return value if type(value) is bool else None


def asset_url(raw):
    raw = mapping(raw).get("url") if isinstance(raw, dict) else raw
    if not isinstance(raw, str) or any(char.isspace() for char in raw):
        return None
    try:
        parts = urlsplit(raw)
        if parts.scheme == "https" and parts.hostname and parts.username is None and parts.port in (None, 443):
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except ValueError:
        pass
    return None


def release_date(node, details):
    raw = node.get("datePublished")
    if isinstance(raw, str):
        try:
            return dt.date.fromisoformat(raw).isoformat() if len(raw) == 10 else dt.datetime.fromisoformat(raw).isoformat()
        except ValueError:
            pass
    published = count(details.get("firstPublished"))
    if published:
        try:
            return dt.datetime.fromtimestamp(published, dt.timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    return None


def linked_page(base, value):
    if isinstance(value, str):
        try:
            return public_url(urljoin(base, value))
        except ValueError:
            pass
    return None


def schema_type(node, expected):
    return any(kind.rsplit("/", 1)[-1] in expected for kind in strings(node.get("@type")))


def tag_dictionary(page, origin, allowed_ids=None):
    rows = {}
    for key in ("__appState__", "__appData__"):
        table = mapping(page.scripts.get(key, {}).get("tagDataMappedByID"))
        for tag_id, item in table.items():
            if not tag_id.isascii() or not tag_id.isdecimal() or (allowed_ids is not None and tag_id not in allowed_ids):
                continue
            item = mapping(item)
            title = clean(item.get("title"))
            if title:
                rows[tag_id] = {"tag_id": tag_id, "title": title, "source_url": origin}
    return list(rows.values())


def card_record(page, url, collected_at):
    gid = game_id(url)
    if not gid:
        return None
    app_data = page.scripts.get("__appData__", {})
    details = mapping(page.scripts.get("__playPageData__", {}).get("gameData"))
    breadcrumb = mapping(app_data.get("breadcrumbGame"))
    for record in (details, breadcrumb):
        if "appID" in record and str(record["appID"]) != gid:
            return None

    canonical = linked_page(url, page.canonical) if page.canonical else url
    if not canonical or game_id(canonical) != gid:
        return None
    node = {}
    for item in walk(page.ld):
        if not schema_type(item, {"VideoGame", "Game"}):
            continue
        links = [linked_page(url, value) for value in strings(item.get("url")) + strings(item.get("@id"))]
        if links and all(link and game_id(link) == gid for link in links):
            node = item
            break
    if not node and str(details.get("appID")) != gid:
        return None

    title = clean(details.get("title")) or clean(node.get("name"))
    description = clean(details.get("description")) or clean(node.get("description"))
    if not title or not description:
        return None
    features = mapping(details.get("features"))
    extras = mapping(details.get("extraFeatures"))
    player = mapping(node.get("aggregateRating"))
    category_ids = numeric_ids(details.get("categoryIDs", breadcrumb.get("categoryIDs")))
    categories = mapping(app_data.get("categoryDataMappedByID"))
    game_categories = []
    for category_id in category_ids:
        category = mapping(categories.get(category_id))
        slug, name = category.get("name"), clean(category.get("title"))
        if isinstance(slug, str) and SLUG.fullmatch(slug):
            game_categories.append({"category_id": category_id, "slug": slug, "title": name or None})
    raw_genres = text_list(node.get("genre"))
    genres = unique(category["slug"] for category in game_categories if category["slug"] not in COLLECTIONS)
    basis = "card_categories" if genres else None
    if not genres:
        genres = unique(GENRES[name.casefold()] for name in raw_genres if name.casefold() in GENRES)
        basis = "card_jsonld" if genres else None

    tag_ids = numeric_ids(details.get("tagIDs"))
    image = node.get("image")
    media = mapping(details.get("media"))
    images = image if isinstance(image, list) else [image]
    image_url = next((clean_url for item in [*images, media.get("cover")] if (clean_url := asset_url(item))), None)
    screenshots = node.get("screenshot")
    images = screenshots if isinstance(screenshots, list) else [screenshots]
    screenshot_urls = unique(clean_url for item in images if (clean_url := asset_url(item)))
    rating = score(details.get("rating"), 1, 5)
    row = {
        "game_id": gid, "title": title, "description": description,
        "how_to_play": clean(details.get("instruction")) or None,
        "genres": genres, "source_tags": tag_ids, "source_tag_ids": tag_ids,
        "category_ids": category_ids, "categories": game_categories,
        "launch_url": canonical, "image_url": image_url, "screenshot_urls": screenshot_urls,
        "release_date": release_date(node, details), "age_rating": clean(features.get("age_rating")) or None,
        "developer": clean(mapping(details.get("developer")).get("name")) or None,
        "cloud_saves": flag(features.get("cloud_save")), "languages": text_list(features.get("languages")),
        "page_language": clean(node.get("inLanguage")) or None, "platforms": text_list(node.get("gamePlatform")),
        "leaderboards": flag(extras.get("leaderboards")), "in_app_purchases": flag(extras.get("purchases")),
        "player_rating": rating if rating is not None else score(player.get("ratingValue"), 1, 5),
        "player_rating_count": count(details.get("ratingCount")),
        "platform_rating": score(details.get("gqRating"), 0, 100),
        "review_count": count(player.get("reviewCount")), "text_review_count": None,
        "source_url": canonical, "collected_at": collected_at, "synthetic": False,
    }
    provenance = {
        "game_id": gid, "source_url": canonical, "collected_at": collected_at, "genre_basis": basis,
        "raw_genres": raw_genres, "release_date": row["release_date"],
        "card_schema": [key for key, available in (("jsonld", node), ("play_page_game_data", details)) if available],
        "review_count_basis": "jsonld.aggregateRating.reviewCount" if row["review_count"] is not None else None,
    }
    return {"row": row, "provenance": provenance, "tags": tag_dictionary(page, url, set(tag_ids))}


def apply_observed_genres(result, categories):
    row, evidence = result["row"], result["provenance"]
    if not row["genres"]:
        row["genres"] = unique(category for category in categories if category not in COLLECTIONS)
        if row["genres"]:
            evidence["genre_basis"] = "observed_listing"
    return bool(row["genres"])


def parse_card(html, url, collected_at, observed_genres=()):
    page = Page()
    page.feed(html)
    result = card_record(page, url, collected_at)
    if result and apply_observed_genres(result, observed_genres):
        return result["row"], result["provenance"]
    return None


def listing_links(html, url):
    page = Page()
    page.feed(html)
    return app_links(page.links, url)


def app_links(links, url):
    result = {}
    for link in links:
        target = linked_page(url, link)
        if target and (gid := game_id(target)):
            result.setdefault(gid, target)
    return result


def listing_record(page, url):
    category = CATEGORY.fullmatch(urlsplit(url).path)
    if category:
        # Require the ItemList referenced by this category's CollectionPage.
        nodes = list(walk(page.ld))
        collection = next((node for node in nodes if schema_type(node, {"CollectionPage"})
                           and linked_page(url, node.get("url")) == url), {})
        target = mapping(collection.get("mainEntity"))
        item_list = target if "itemListElement" in target else next(
            (node for node in nodes if target.get("@id") and node.get("@id") == target["@id"]
             and schema_type(node, {"ItemList"})), {},
        )
        candidates = {}
        for item in map(mapping, list_values(item_list.get("itemListElement"))):
            link = linked_page(url, mapping(item.get("item")).get("url"))
            if link and (gid := game_id(link)):
                position = count(item.get("position")) or None
                candidates.setdefault(gid, {"game_id": gid, "url": link, "position": position})
        return {"candidates": list(candidates.values()), "next": None}

    candidates = app_links(page.links, url)
    current = int(urlsplit(url).query.partition("=")[2] or "1")
    next_url = urljoin(ROOT, f"all-games?page={current + 1}")
    # Follow the next link only when it was actually printed on the page.
    seen_next = any(linked_page(url, link) == next_url for link in page.links)
    return {
        "candidates": [{"game_id": gid, "url": link, "position": None} for gid, link in candidates.items()],
        "next": next_url if seen_next and candidates else None,
    }


def project_html(html, url, collected_at):
    page = Page()
    page.feed(html)
    title = " ".join(page.title).casefold()
    if page.challenge or re.search(r"вы не робот|проверка браузера|smartcaptcha|нужно подтвердить|verify you are human", title):
        raise SourceRestricted("challenge page")
    if game_id(url):
        return card_record(page, url, collected_at)
    if urlsplit(url).path == "/games/tags":
        return tag_dictionary(page, url)
    return listing_record(page, url)


def write_json(path, value):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        staging = Path(output.name)
        try:
            json.dump(value, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
            output.close()
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)


class Collector:
    def __init__(self, cache, delay, timeout, max_pages, refresh):
        self.cache = cache
        cache.mkdir(parents=True, exist_ok=True)
        self.delay = delay
        self.timeout = timeout
        self.max_pages = max_pages
        self.refresh = refresh
        self.opener = build_opener(RestrictedRedirect())
        self.last = 0.0
        self.cache_hits = 0
        self.network_pages = 0
        self.errors = []
        self.restriction = None

    @property
    def available(self):
        return self.restriction is None and self.network_pages + self.cache_hits < self.max_pages

    def get(self, url):
        if not self.available:
            return None
        url = public_url(url)
        key = hashlib.sha256(url.encode()).hexdigest()
        path = self.cache / f"{key}.json"
        if path.is_file() and not self.refresh:
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                if (saved["version"] == CACHE_VERSION and saved["url"] == url and saved["status"] == 200
                        and "value" in saved and isinstance(saved["collected_at"], str)
                        and isinstance(saved["sha256"], str) and public_url(saved["final_url"]) == saved["final_url"]):
                    self.cache_hits += 1
                    return saved
            except (OSError, ValueError, KeyError, TypeError):
                pass
        time.sleep(max(0.0, self.delay - (time.monotonic() - self.last)))
        self.network_pages += 1
        try:
            request = Request(url, headers={
                "User-Agent": "HackathonCatalogResearch/1.0", "Accept": "text/html", "Accept-Language": "ru",
            })
            with self.opener.open(request, timeout=self.timeout) as response:
                final = public_url(response.geturl())
                if game_id(url) != game_id(final) or (not game_id(url) and url != final):
                    raise ValueError("redirected to a different source page")
                if response.status != 200 or "text/html" not in response.headers.get("Content-Type", "").lower():
                    raise ValueError("expected a 200 HTML response")
                raw = response.read(MAX_HTML + 1)
                if len(raw) > MAX_HTML:
                    raise ValueError("HTML exceeds 8 MiB")
            collected_at = now()
            value = project_html(raw.decode("utf-8", "replace"), final, collected_at)
            result = {
                "version": CACHE_VERSION, "url": url, "final_url": final, "status": 200,
                "collected_at": collected_at, "sha256": hashlib.sha256(raw).hexdigest(), "value": value,
            }
            # Persist only the selected public fields, even if the HTML also contains account or review data.
            write_json(path, result)
            return result
        except HTTPError as error:
            record = {"url": url, "status": error.code, "retry_after": error.headers.get("Retry-After")}
            error.close()
            self.errors.append(record)
            if error.code in (401, 403, 429):
                self.restriction = record
        except SourceRestricted as error:
            self.restriction = {"url": url, "error": str(error)}
            self.errors.append(self.restriction)
        except (OSError, ValueError, RecursionError) as error:
            self.errors.append({"url": url, "error": str(error)})
        finally:
            self.last = time.monotonic()
        return None


def membership(category, url, stamp, basis, position=None):
    return {
        "category_id": category, "source_url": url, "collected_at": stamp,
        "rank_basis": basis, "rank": position,
    }


def collect(args, collector):
    observed = defaultdict(list)
    candidate_lists = []
    for category in args.categories:
        url = urljoin(ROOT, f"category/{category}")
        item = collector.get(url)
        if item is None:
            continue
        candidates = item["value"]["candidates"]
        if not candidates:
            collector.errors.append({"url": url, "error": "no category ItemList observed"})
        candidate_lists.append(candidates)
        for candidate in candidates:
            observed[candidate["game_id"]].append(membership(
                category, url, item["collected_at"], "category_itemlist_position", candidate["position"],
            ))

    tags = {}
    if (item := collector.get(urljoin(ROOT, "tags"))) is not None:
        tags = {tag["tag_id"]: tag for tag in item["value"]}
        if not tags:
            collector.errors.append({"url": item["url"], "error": "no public tag dictionary observed"})

    seeds = []
    for line in args.seeds.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        gid, _, raw_url = line.split("\t")
        url = public_url(raw_url)
        if game_id(url) != gid:
            raise ValueError(f"seed ID mismatch: {gid}")
        seeds.append({"game_id": gid, "url": url})

    def candidates():
        for batch in zip_longest(*candidate_lists):
            yield from (candidate for candidate in batch if candidate is not None)
        yield from seeds
        url = urljoin(ROOT, "all-games")
        index_urls = set()
        while url and collector.available and url not in index_urls:
            index_urls.add(url)
            index = collector.get(url)
            if index is None:
                break
            data = index["value"]
            yield from data["candidates"]
            url = data["next"]

    rows, provenance, memberships = [], [], []
    seen = set()
    for candidate in candidates():
        if not collector.available:
            break
        gid, url = candidate["game_id"], candidate["url"]
        if gid in seen:
            continue
        seen.add(gid)
        item = collector.get(url)
        if item is None:
            continue
        result = item["value"]
        from_listing = observed.get(gid, [])
        listing_categories = [row["category_id"] for row in from_listing]
        if not result or not apply_observed_genres(result, listing_categories):
            collector.errors.append({"url": url, "status": 200, "error": "unconfirmed game metadata or genre"})
            continue
        row, evidence = result["row"], result["provenance"]
        rows.append(row)
        provenance.append({
            **evidence, "requested_url": item["url"], "final_url": item["final_url"], "http_status": item["status"],
            "sha256": item["sha256"], "observed_listing_categories": listing_categories,
        })
        for entry in from_listing:
            memberships.append({"game_id": gid, **entry})
        for category in row["categories"]:
            memberships.append({"game_id": gid, **membership(
                category["slug"], row["source_url"], row["collected_at"], "card_category",
            )})
        for tag in result["tags"]:
            tags.setdefault(tag["tag_id"], tag)
        if len(rows) >= args.limit:
            break
    return rows, provenance, memberships, tags


def save(args, collector, rows, provenance, memberships, tags):
    tag_ids = {tag for row in rows for tag in row["source_tags"]}
    for row in rows:
        row["source_tag_titles"] = [tags[tag]["title"] for tag in row["source_tags"] if tag in tags]
    missing = Counter()
    for row in rows:
        for field in ("how_to_play", "image_url", "release_date", "age_rating", "developer", "cloud_saves",
                      "player_rating", "player_rating_count", "platform_rating", "review_count", "text_review_count",
                      "languages", "source_tag_ids", "category_ids"):
            if row[field] is None or row[field] == []:
                missing[field] += 1
            else:
                missing.setdefault(field, 0)
    report = {
        "valid_rows": len(rows), "desired": args.limit,
        "genre_counts": dict(sorted(Counter(genre for row in rows for genre in row["genres"]).items())),
        "genre_basis_counts": dict(Counter(item["genre_basis"] for item in provenance)),
        "tags_in_dictionary": len(tags), "tags_in_catalog": len(tag_ids), "unresolved_tag_ids": sorted(tag_ids - tags.keys()),
        "card_category_observations": sum(row["rank_basis"] == "card_category" for row in memberships),
        "listing_category_observations": sum(row["rank_basis"] == "category_itemlist_position" for row in memberships),
        "missing_fields": dict(missing), "collected_review_texts": 0,
        "card_http_200": sum(item["http_status"] == 200 for item in provenance),
        "network_pages": collector.network_pages, "cache_hits": collector.cache_hits,
        "restriction": collector.restriction, "error_count": len(collector.errors), "errors": collector.errors,
    }
    files = {
        "catalog.json": rows, "provenance.json": provenance, "memberships.json": memberships,
        "source_tags.json": sorted(tags.values(), key=lambda tag: int(tag["tag_id"])), "collection_report.json": report,
    }
    with TemporaryDirectory(prefix=".collect-", dir=args.out) as temp:
        staging = Path(temp)
        for name, value in files.items():
            write_json(staging / name, value)
        write_json(staging / "package.json", {
            "catalog": "catalog.json", "memberships": "memberships.json", "source_tags": "source_tags.json",
            "provenance": "provenance.json", "collection_report": "collection_report.json",
            "source": {"kind": "authorized", "source_url": ROOT, "collected_at": now(), "permission_ref": args.permission_ref},
            "sha256": {name: hashlib.sha256((staging / name).read_bytes()).hexdigest() for name in files},
        })
        _publish(staging, args.out, (*files, "package.json"))
    print(json.dumps({key: value for key, value in report.items() if key != "errors"}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--permission-ref", required=True, help="Non-secret reference to permission or a team attestation")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--out", type=Path, default=Path("data/raw/live_yandex"))
    parser.add_argument("--cache", type=Path, help="Share selected-field cache between collection stages under data/raw")
    parser.add_argument("--refresh", action="store_true", help="Fetch fresh evidence for selected pages")
    parser.add_argument("--seeds", type=Path, default=Path("data/fixtures/acquisition/yandex_seed_urls.tsv"))
    parser.add_argument("--categories", nargs="*", default=list(CATEGORIES))
    parser.add_argument("--delay", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--max-pages", type=int, default=200, help="Maximum cached and live source pages processed")
    args = parser.parse_args()
    if not args.permission_ref.strip() or not 1 <= args.delay <= 60 or min(args.limit, args.max_pages) < 1:
        parser.error("invalid limits or permission reference")
    if not 0 < args.timeout <= 60 or any(not SLUG.fullmatch(category) for category in args.categories):
        parser.error("invalid timeout or category")
    args.categories = unique(args.categories)
    args.cache = args.cache or args.out / "cache"
    raw_dir = (Path.cwd() / "data/raw").resolve()
    for path in (args.out, args.cache):
        if not path.resolve().is_relative_to(raw_dir):
            parser.error("output and cache must be under gitignored data/raw")
    args.out.mkdir(parents=True, exist_ok=True)
    collector = Collector(args.cache, args.delay, args.timeout, args.max_pages, args.refresh)
    rows, provenance, memberships, tags = collect(args, collector)
    save(args, collector, rows, provenance, memberships, tags)
    return 0 if len(rows) >= args.limit and not collector.restriction else 2


if __name__ == "__main__":
    raise SystemExit(main())
