"""Opt-in browser checks against the locally delivered, authorized catalog."""

import os
import re
from itertools import combinations
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from fastapi.testclient import TestClient

from scripts.smoke_cpu import application
from src.api.carousel_ranking import Context, ShelfRanker
from src.api.main import create_app
from src.api.modes import ModeRecommender
from src.api.release_snapshot import load_release_snapshot

SNAPSHOT = os.environ.get("RECO_STAGE7_SMOKE_SNAPSHOT")
MANIFEST_SHA = os.environ.get("RECO_STAGE7_SMOKE_MANIFEST_SHA256")
PREVIOUS_SNAPSHOT = os.environ.get("RECO_STAGE7_SMOKE_PREVIOUS_SNAPSHOT")
PREVIOUS_SHA = os.environ.get("RECO_STAGE7_SMOKE_PREVIOUS_MANIFEST_SHA256")
ENRICHMENT_REPLAY = os.environ.get("RECO_STAGE7_SMOKE_ENRICHMENT_REPLAY")
pytestmark = pytest.mark.skipif(not SNAPSHOT, reason="Set RECO_STAGE7_SMOKE_SNAPSHOT for real-catalog QA")


@pytest.fixture(scope="module")
def real_app(tmp_path_factory):
    taxonomy = os.environ.get("RECO_STAGE7_SMOKE_TAXONOMY")
    snapshot = load_release_snapshot(Path(SNAPSHOT), Path(taxonomy) if taxonomy else None, MANIFEST_SHA)
    config = {
        "RECO_SNAPSHOT_PATH": str(snapshot.path),
        "RECO_SNAPSHOT_MANIFEST_SHA256": snapshot.manifest_sha256,
        "RECO_TAXONOMY_PATH": str(snapshot.taxonomy.resolve()),
    }
    if ENRICHMENT_REPLAY:
        config["RECO_STAGE7_ENRICHMENT_REPLAY"] = ENRICHMENT_REPLAY
    with application(tmp_path_factory.mktemp("stage7-real") / "profiles.sqlite3", **config) as base:
        yield base, snapshot


@pytest.fixture(scope="module")
def real_browser():
    browser_api = pytest.importorskip("playwright.sync_api")
    with browser_api.sync_playwright() as playwright, playwright.chromium.launch() as browser:
        yield browser, browser_api.expect


def start(page, base, genre=None):
    page.goto(base)
    label = page.locator("#catalog-label")
    label.wait_for(timeout=10000)
    assert label.inner_text() == "Каталог игр"
    if genre:
        editor = page.locator("#onboarding")
        if not editor.evaluate("details => details.open"):
            editor.locator("summary").click()
        page.get_by_role("checkbox", name=genre, exact=True).check()
        with page.expect_response(lambda response: "/carousels?" in response.url and response.ok) as update:
            page.get_by_role("button", name="Сохранить жанры").click()
        return update.value.json()["carousels"]
    page.locator(".shelf").first.wait_for()
    return page.locator(".shelf").evaluate_all("""rows => rows.map(row => ({
        feed_id: row.dataset.feedId,
        items: [...row.querySelectorAll(".tile")].map(tile => ({game_id: tile.dataset.gameId}))
    }))""")


def open_focus(page, feed_id="for-you"):
    shelf = page.locator(f'[data-feed-id="{feed_id}"]')
    shelf.get_by_role("button", name="Открыть ленту", exact=True).click()
    focus = page.locator(".focus-card")
    focus.wait_for()
    return focus


def local_assets_only(context, base):
    context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())


def test_three_jury_profiles_at_different_viewports(real_app, real_browser):
    base, snapshot = real_app
    browser, expect = real_browser
    seen = []
    for genre, width in ((None, 1280), ("Головоломки", 1024), ("Гонки", 390)):
        with browser.new_context(viewport={"width": width, "height": 844}) as context:
            local_assets_only(context, base)
            page = context.new_page()
            rows = start(page, base, genre)
            assert 4 <= len(rows) <= 6
            assert snapshot.snapshot_id == page.request.get(base + "/api/catalog").json()["snapshot_id"]
            seen.append(tuple((row["feed_id"], tuple(item["game_id"] for item in row["items"])) for row in rows))
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            card = open_focus(page)
            game_id = card.get_attribute("data-game-id")
            title = card.get_by_role("heading", level=2).inner_text()
            page.reload()
            expect(card.get_by_role("heading", level=2)).to_have_text(title)
            assert card.get_attribute("data-game-id") == game_id
            if snapshot.catalog.games[game_id].session_minutes is None:
                expect(card.get_by_text("Длительность неизвестна", exact=True)).to_be_visible()
            card.get_by_text("Почему эта игра?", exact=True).click()
            expect(card.get_by_role("listitem").first).to_be_visible()
    assert len(set(seen)) == 3


def test_session_undo_saved_reset_and_full_catalog(real_app, real_browser):
    base, snapshot = real_app
    browser, expect = real_browser
    with browser.new_context() as context:
        local_assets_only(context, base)
        page = context.new_page()
        start(page, base, "Гонки")
        profile_id = page.evaluate("localStorage.getItem('reco.product.profile')")
        api = f"{base}/api/profiles/{profile_id}"
        card = open_focus(page)
        saved = card.get_attribute("data-game-id")
        card.get_by_role("button", name="Сохранить", exact=True).click()
        expect(page.locator("#app-status")).to_have_text("Игра сохранена.")
        held = []
        next_card = re.compile(r"/carousel-card\?")
        page.route(next_card, lambda route: held.append(route), times=1)
        with page.expect_request(next_card):
            card.get_by_role("button", name="Нравится", exact=True).click()
        expect(page.locator("#app-status")).to_have_text("Реакция учтена. Подбор обновлён.")
        page.get_by_role("link", name="К подборкам").click()
        for request in held:
            request.continue_()

        page.get_by_label("Цель").select_option("explore")
        page.get_by_role("button", name="Подобрать на сейчас").click()
        expect(page.get_by_role("heading", name="Сегодня", exact=True)).to_be_visible()
        themed = open_focus(page, "today")
        themed.get_by_role("button", name="Не нравится", exact=True).click()
        expect(page.locator("#app-status")).to_have_text("Реакция учтена. Подбор обновлён.")
        active = page.evaluate("sessionStorage.getItem('reco.carousel.session')")
        result = page.request.get(f"{api}/carousel-research?session_id={active}").json()
        assert result["profile"]["likes"] == [saved]
        assert result["profile"]["dislikes"] == []
        assert len(result["session_profile"]["dislikes"]) == 1

        page.get_by_role("button", name="Пропустить", exact=True).click()
        expect(page.locator("#app-status")).to_have_text("Игра пропущена.")
        page.get_by_role("button", name="Отменить последнюю реакцию").click()
        expect(page.locator("#app-status")).to_have_text("Последняя реакция отменена.")
        page.get_by_role("link", name="К подборкам").click()
        page.get_by_role("button", name="Завершить сессию").click()
        expect(page.get_by_role("heading", name="Сегодня", exact=True)).to_have_count(0)
        page.get_by_role("link", name="Избранное", exact=True).click()
        expect(page.locator("#saved-games").get_by_role("heading", name=snapshot.catalog.games[saved].title)).to_be_visible()
        page.get_by_role("link", name="История", exact=True).click()
        page.get_by_text("Сбросить профиль", exact=True).click()
        page.get_by_role("button", name="Подтвердить полный сброс").click()
        expect(page.locator("#app-status")).to_have_text("Профиль очищен.")
        assert page.request.get(api + "/saved").json() == []
        assert page.request.get(api).json()["genres"] == []

    # Exhaust a fresh profile through the actual API so no timing-dependent viewport events consume items.
    with browser.new_context() as context:
        request = context.request
        profile = request.post(base + "/api/profiles").json()["profile_id"]
        api = f"{base}/api/profiles/{profile}"
        session = request.post(api + "/carousel-session", data={}).json()["session_id"]
        query = f"?session_id={session}"
        layout = request.get(api + "/carousels" + query).json()

        def event(kind, layout, game=None):
            data = {
                "event_type": kind, "event_id": str(uuid4()), "session_id": session,
                "layout_token": layout["layout_token"], "feed_id": "for-you",
            }
            if game:
                data["game_id"] = game
            assert request.post(api + "/events", data=data).ok

        event("feed_open", layout)
        seen = set()
        for _ in snapshot.catalog.games:
            card = request.get(api + "/carousel-card" + query).json()
            game = card["item"]["game_id"]
            assert game not in seen
            seen.add(game)
            event("skip", card, game)
        assert seen == snapshot.catalog.games.keys()
        assert request.get(api + "/carousel-card" + query).json()["item"] is None


def test_live_rank_scores_and_actual_reactions(real_app, real_browser):
    base, snapshot = real_app
    browser, _ = real_browser
    ranker = ShelfRanker(ModeRecommender(snapshot.catalog, snapshot.artifacts), snapshot.evidence, verified_catalog=True)
    profile = {"genres": ["race"], "likes": [], "dislikes": []}
    tag_block = ranker.modes.engine.blocks["source_tags"]
    assert tag_block.known.sum() == snapshot.coverage["games_with_source_tags"]
    individual = []
    for feed in ("for-you", "reaction"):
        row = ranker.rank_feed(feed, "1", profile, {}, set(), Context(), limit_items=len(snapshot.catalog.games))
        scores = {item["game_id"]: item["score"] for item in row["items"]}
        individual.append(scores)
        for item in row["items"]:
            assert item["score"] == pytest.approx(sum(part["value"] for part in item["contributions"]))
    general, reaction = individual
    assert any((general[a] - general[b]) * (reaction[a] - reaction[b]) < 0
               for a, b in combinations(general.keys() & reaction.keys(), 2))

    after = []
    with browser.new_context() as context:
        request = context.request
        for signal in ("like", "dislike"):
            guest = request.post(base + "/api/profiles").json()["profile_id"]
            api = f"{base}/api/profiles/{guest}"
            assert request.put(api + "/genres", data={"genres": ["race"]}).ok
            active = request.post(api + "/carousel-session", data={}).json()["session_id"]
            query = f"?session_id={active}"
            layout = request.get(api + "/carousels" + query).json()
            row = next(row for row in layout["carousels"] if row["feed_id"] == "for-you")
            game_id = row["items"][0]["game_id"]
            result = request.post(api + "/events", data={
                "event_type": "feedback", "event_id": str(uuid4()), "session_id": active,
                "layout_token": layout["layout_token"], "feed_id": row["feed_id"], "game_id": game_id, "reaction": signal,
            })
            assert result.ok
            report = request.get(api + "/carousel-research" + query).json()
            orders = []
            for side in ("before", "after"):
                rows = report[side]
                ranked = next(row for row in rows if row["feed_id"] == "for-you")
                assert all(item["game_id"] != game_id for item in ranked["items"])
                orders.append(([row["feed_id"] for row in rows], [item["game_id"] for item in ranked["items"]]))
            assert orders[0][0] != orders[1][0]
            assert orders[0][1] != orders[1][1]
            after.append(orders[1])
    assert after[0] != after[1]


@pytest.mark.skipif(os.environ.get("RECO_STAGE7_CHECK_LIVE_LINKS") != "1", reason="Live navigation is opt-in")
def test_launch_opens_authorized_game_page_and_returns(real_app, real_browser):
    base, snapshot = real_app
    browser, expect = real_browser
    checked = set()
    for genre in (None, "Головоломки", "Гонки"):
        with browser.new_context() as context:
            page = context.new_page()
            rows = start(page, base, genre)
            card = open_focus(page, rows[0]["feed_id"])
            game_id = card.get_attribute("data-game-id")
            if game_id in checked:
                continue
            game = snapshot.catalog.games[game_id]
            target = urlsplit(game.launch_url)
            with page.expect_navigation(wait_until="domcontentloaded", timeout=25000) as navigation:
                card.get_by_role("button", name="К игре", exact=True).click()
            response = navigation.value
            assert response is not None
            received = urlsplit(response.url)
            assert response.ok, f"Launch page answered HTTP {response.status}"
            assert received.hostname == target.hostname and received.path.rstrip("/") == target.path.rstrip("/")
            title_pattern = re.compile(r"\s+".join(map(re.escape, game.title.split())), re.IGNORECASE)
            expect(page).to_have_title(title_pattern, timeout=8000)
            checked.add(game_id)
            print(f"Chromium launch: {game_id} HTTP {response.status}")
            page.go_back(wait_until="domcontentloaded")
            expect(page.get_by_role("heading", name="Нашли то, что искали?")).to_be_visible()
            page.get_by_role("button", name="Да", exact=True).click()
            expect(page.locator("#app-status")).to_have_text("Ответ сохранён.")
            report = page.request.get(base + "/api/research/carousel-analytics?catalog=real").json()
            assert report["counts"]["launch"] >= len(checked)
            assert report["counts"]["return"] >= len(checked)
            assert report["counts"]["discovery_answer"] >= len(checked)
    assert len(checked) >= 2


@pytest.mark.skipif(not PREVIOUS_SNAPSHOT, reason="Set RECO_STAGE7_SMOKE_PREVIOUS_SNAPSHOT for rollout QA")
def test_real_snapshot_rollout_preserves_old_user_state(real_app, monkeypatch, database_path):
    _, current = real_app
    previous = load_release_snapshot(Path(PREVIOUS_SNAPSHOT), expected_sha=PREVIOUS_SHA)
    assert previous.catalog.games.keys() < current.catalog.games.keys()

    def pin(snapshot):
        monkeypatch.setenv("RECO_SNAPSHOT_PATH", str(snapshot.path))
        monkeypatch.setenv("RECO_SNAPSHOT_MANIFEST_SHA256", snapshot.manifest_sha256)
        monkeypatch.setenv("RECO_TAXONOMY_PATH", str(snapshot.taxonomy))

    pin(previous)
    with TestClient(create_app(database_path=database_path)) as app:
        profile = app.post("/api/profiles").json()["profile_id"]
        url = f"/api/profiles/{profile}"
        assert app.put(url + "/genres", json={"genres": ["race"]}).is_success
        state = app.post(url + "/carousel-session", json={}).json()
        query = {"session_id": state["session_id"]}
        layout = app.get(url + "/carousels", params=query).json()
        for_you = next(row for row in layout["carousels"] if row["feed_id"] == "for-you")
        game = for_you["items"][0]["game_id"]
        envelope = {**query, "layout_token": layout["layout_token"], "feed_id": for_you["feed_id"], "game_id": game}
        assert app.post(url + "/events", json={
            **envelope, "event_type": "feedback", "reaction": "like", "event_id": str(uuid4()),
        }).is_success

    pin(current)
    with TestClient(create_app(database_path=database_path)) as app:
        assert app.get("/api/catalog").json()["snapshot_id"] == current.snapshot_id
        assert game in {row["game_id"] for row in app.get(url + "/saved").json()}
        research = app.get(url + "/carousel-research", params=query).json()
        assert research["profile"]["genres"] == ["race"]
        assert research["profile"]["likes"] == [game]
        assert set(research["games"]) == current.catalog.games.keys()
        layout = app.get(url + "/carousels", params=query).json()
        assert any(item["game_id"] not in previous.catalog.games
                   for row in layout["carousels"] for item in row["items"])
        assert app.post(url + "/events", json={
            **envelope, "event_type": "launch", "event_id": str(uuid4()),
        }).status_code == 409


@pytest.mark.skipif(not ENRICHMENT_REPLAY, reason="Set RECO_STAGE7_SMOKE_ENRICHMENT_REPLAY for Agent A's real trace")
def test_real_enrichment_uses_verified_revisions_and_actual_rank(real_app, real_browser):
    base, _ = real_app
    browser, expect = real_browser
    with browser.new_context() as context:
        local_assets_only(context, base)
        page = context.new_page()
        page.goto(base + "/research/carousels")
        result = page.request.get(base + "/api/research/real-enrichment-demo")
        assert result.ok
        replay = result.json()
        assert replay["synthetic"] is False
        assert replay["stages"][0]["available"] is False
        assert replay["stages"][1]["available"] is True
        assert replay["stages"][1]["item"] is None
        final = replay["stages"][-1]
        assert final["item"]["position"] <= final["item"]["candidate_count"]
        assert final["item"]["score"] == pytest.approx(sum(part["value"] for part in final["item"]["contributions"]))
        panel = page.locator("#real-enrichment")
        expect(panel.get_by_role("heading", name=replay["title"])).to_be_visible(timeout=12000)
        expect(panel.get_by_text("Игры нет в снимке", exact=True)).to_be_visible()
        expect(panel.get_by_text("Вклады", exact=True)).to_be_visible()


def test_defense_profiles_use_real_api_and_isolated_histories(real_app, real_browser):
    base, snapshot = real_app
    browser, expect = real_browser
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        local_assets_only(context, base)
        page = context.new_page()
        page.goto(base + "/assets/demo-profiles.html")
        expect(page.locator("#prepare")).to_be_enabled(timeout=15000)
        page.on("dialog", lambda dialog: dialog.accept())
        page.locator("#prepare").click()
        expect(page.locator("#status")).to_contain_text("Готово", timeout=60000)
        stored = page.evaluate("JSON.parse(localStorage.getItem('reco.defense.profiles.v1'))")
        assert stored["snapshot"] == snapshot.snapshot_id
        profiles = stored["profiles"]
        assert len(set(profiles.values())) == 3
        for key, counts in (("cold", (0, 0)), ("warm", (1, 1)), ("established", (6, 2))):
            api = base + "/api/profiles/" + profiles[key]
            profile = page.request.get(api).json()
            assert profile["genres"] == ([] if key == "cold" else ["race"])
            events = page.request.get(api + "/events").json()
            assert tuple(sum(e["kind"] == "feedback" and e["reaction"] == signal for e in events)
                         for signal in ("like", "dislike")) == counts
            actual = page.request.get(api + "/carousels").json()
            assert actual["snapshot_id"] == snapshot.snapshot_id and actual["carousels"]
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.locator(".profile").nth(1).get_by_role("button", name="Сравнить").click()
        expect(page.locator("#preview-title")).to_contain_text("Тёплый")
        assert page.locator("#rows .game").count() > 0
        with page.expect_navigation():
            page.locator(".profile").nth(1).get_by_role("button", name="Открыть витрину").click()
        page.locator(".shelf").first.wait_for()
        assert page.evaluate("localStorage.getItem('reco.product.profile')") == profiles["warm"]
        page.goto(base + "/assets/demo-profiles.html")
        expect(page.locator("#restore")).to_be_enabled()
        with page.expect_navigation():
            page.locator("#restore").click()
        page.locator(".shelf").first.wait_for()
        assert page.evaluate("localStorage.getItem('reco.product.profile')") not in profiles.values()


def test_final_pick_three_clean_profiles_and_lost_response_recovery(real_app, real_browser):
    base, snapshot = real_app
    browser, expect = real_browser
    seen = set()
    for genre, width in ((None, 1280), ("Головоломки", 1024), ("Гонки", 390)):
        with browser.new_context(viewport={"width": width, "height": 844}) as context:
            local_assets_only(context, base)
            page = context.new_page()
            page.goto(base + "/pick")
            expect(page.locator("#apply-genres")).to_be_enabled(timeout=15000)
            if genre:
                page.get_by_role("checkbox", name=genre, exact=True).check()
            page.locator("#apply-genres").click()
            expect(page.locator("#game-card")).to_be_visible(timeout=15000)
            profile = page.evaluate("localStorage.getItem('reco.product.profile')")
            assert profile and profile not in seen
            seen.add(profile)
            api = base + "/api/profiles/" + profile
            first = page.locator("#game-title").inner_text()
            pending = page.request.get(api + "/next").json()
            assert pending["title"] == first and pending["synthetic"] is False
            first_id = pending["game_id"]
            envelopes = []
            pattern = re.compile(r"/api/profiles/[^/]+/feedback$")

            def lose_response(route):
                envelopes.append(route.request.post_data_json)
                result = route.fetch()
                assert result.status == 204
                route.abort("failed")

            page.route(pattern, lose_response, times=1)
            page.locator("#like").click()
            expect(page.locator("#error-message")).to_contain_text("Сервис недоступен")
            assert len(envelopes) == 1

            def record_retry(route):
                envelopes.append(route.request.post_data_json)
                route.continue_()
            page.route(pattern, record_retry, times=1)
            page.locator("#retry").click()
            expect(page.locator("#error-panel")).to_be_hidden()
            expect(page.locator("#notice")).to_contain_text("Добавлено в сохранённое")
            assert envelopes[0]["event_id"] == envelopes[1]["event_id"]
            events = page.request.get(api + "/events").json()
            assert sum(e["kind"] == "feedback" and e["game_id"] == first_id for e in events) == 1
            assert first_id in {g["game_id"] for g in page.request.get(api + "/saved").json()}
            next_game = page.request.get(api + "/next").json()
            assert next_game["game_id"] != first_id
            page.locator("#dislike").click()
            expect(page.locator("#notice")).to_contain_text("Реакция учтена")
            page.reload()
            expect(page.locator("#game-card")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            dash = page.request.get(api + "/dashboard").json()
            assert dash["permanent_counts"] == {"likes": 1, "dislikes": 1}
            page.goto(base + "/profile")
            expect(page.locator("#profile-summary")).to_contain_text("Постоянные: 1 лайков, 1 дизлайков")
            expect(page.locator("#saved")).to_contain_text(first)
            page.goto(base + "/admin")
            expect(page.locator("#counts")).to_contain_text("Лайки")
            expect(page.locator("#journal")).to_contain_text(first)
            assert profile not in page.locator("#journal").inner_text()
