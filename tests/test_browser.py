import re
import socket
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright

@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        yield browser


@pytest.fixture
def url(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert server.started, "Uvicorn did not start"
            yield address
        finally:
            server.should_exit = True
            thread.join(timeout=10)


@pytest.mark.parametrize(
    ("genre", "first_title", "width"),
    [
        ("", "Разгон на льду", 1280),
        ("Головоломки", "Световые швы", 1280),
        ("Гонки", "Ветряная трасса", 390),
    ],
    ids=["cold-start", "puzzles", "racing-mobile"],
)
def test_jury_profile(browser, url, journal, genre, first_title, width):
    with browser.new_context(viewport={"width": width, "height": 844}) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        page.goto(url + '/pick')
        expect(page.get_by_text("Синтетический каталог")).to_be_visible()
        card_title = page.locator("#game-title")
        expect(card_title).to_be_hidden()
        if genre:
            page.get_by_role("checkbox", name=genre).check()
        page.get_by_role("button", name="Начать подбор").click()
        expect(card_title).to_have_text(first_title)
        expect(page.locator("#game-cover").get_by_text("Без обложки")).to_be_visible()
        expect(page.locator("#game-cover img")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        profile_id = page.evaluate("localStorage.getItem('reco.product.profile')")
        assert profile_id
        first_event, = journal(profile_id)
        assert first_event[0] == "impression"
        first_id = first_event[1]
        page.reload()
        expect(card_title).to_have_text(first_title)
        assert journal(profile_id) == [first_event]

        page.get_by_role("button", name="К игре").click()
        expect(page).to_have_url(url + "/demo?game_id=" + first_id)
        expect(page.get_by_text("Синтетическая запись")).to_be_visible()
        page.get_by_role("link", name="Вернуться к подбору").click()
        expect(card_title).to_have_text(first_title)
        assert journal(profile_id) == [first_event, ("launch", first_id, None)]

        page.get_by_role("button", name="Интересно", exact=True).click()
        expect(page.get_by_text("Добавлено в сохранённое.")).to_be_visible()
        expect(card_title).not_to_have_text(first_title)
        if not genre:
            expect(card_title).to_have_text("Финиш над канавой")
        page.get_by_text("Почему эта игра?", exact=True).click()
        expect(page.locator("#recommendation-interests")).to_be_visible()
        expect(page.locator("#recommendation-change")).to_contain_text(first_title)
        saved = page.get_by_role("link", name=re.compile("Сохранённое"))
        saved.click()
        expect(page.get_by_role("heading", name=first_title)).to_be_visible()
        page.reload()
        expect(page.get_by_role("heading", name=first_title)).to_be_visible()
        page.get_by_role("button", name=f"К игре «{first_title}»").click()
        expect(page).to_have_url(url + "/demo?game_id=" + first_id)
        page.go_back()
        expect(page.get_by_role("heading", name="Сохранённые игры")).to_be_visible()
        expect(page.get_by_role("heading", name=first_title)).to_be_visible()
        assert [row[0] for row in journal(profile_id)] == [
            "impression", "launch", "feedback", "impression", "launch"
        ]
        history = page.get_by_role("link", name="История")
        history.click()
        events = page.locator("#history-events")
        expect(events.get_by_role("listitem")).to_have_count(5)
        expect(events.get_by_text("Переход к игре")).to_have_count(2)
        expect(events.get_by_text("Интересно", exact=True)).to_be_visible()
        page.reload()
        expect(events.get_by_role("listitem")).to_have_count(5)

        page.get_by_role("link", name="Подбор", exact=True).click()
        expect(card_title).to_be_visible()
        previous_title = card_title.text_content()
        updated_genre = "Головоломки" if genre == "Гонки" else "Гонки"
        if genre:
            page.get_by_role("checkbox", name=genre).uncheck()
        page.get_by_role("checkbox", name=updated_genre).check()
        page.get_by_role("button", name="Сохранить жанры").click()
        expect(page.get_by_text("Жанры сохранены.")).to_be_visible()
        expect(card_title).not_to_have_text(previous_title)
        updated_title = card_title.text_content()
        page.reload()
        expect(page.get_by_role("checkbox", name=updated_genre)).to_be_checked()
        expect(card_title).to_have_text(updated_title)

        rounds = 30 if not genre else 1
        for index in range(rounds):
            current_title = card_title.text_content()
            page.get_by_role("button", name="Неинтересно").click()
            expect(page.get_by_text("Реакция учтена.")).to_be_visible()
            if genre or index < rounds - 1:
                expect(card_title).to_be_visible()
                expect(card_title).not_to_have_text(current_title)
        if not genre:
            expect(page.get_by_role("heading", name="Каталог просмотрен")).to_be_visible()
            ids = [row[1] for row in journal(profile_id) if row[0] == "impression"]
            assert len(ids) == len(set(ids)) == 32

        page.get_by_role("button", name="Сбросить профиль").click()
        page.get_by_role("button", name="Сбросить", exact=True).click()
        expect(page.get_by_text("Профиль сброшен.")).to_be_visible()
        assert journal(profile_id) == []
        expect(page.get_by_role("checkbox", name=updated_genre)).not_to_be_checked()
        expect(card_title).to_be_hidden()
        saved.click()
        expect(page.get_by_role("heading", name="Здесь пока пусто")).to_be_visible()
        history.click()
        expect(page.get_by_role("heading", name="Событий пока нет")).to_be_visible()
        page.get_by_role("link", name="К подбору", exact=True).click()
        page.get_by_role("button", name="Начать подбор").click()
        expect(card_title).to_have_text("Разгон на льду")
        assert not errors


def choose_mode(page, mode, *, minutes=None, **fields):
    page.get_by_role("button", name="Изменить режим").click()
    dialog = page.get_by_role("dialog", name="Режим подбора")
    dialog.get_by_label("Режим", exact=True).select_option(label=mode)
    if minutes is not None:
        dialog.get_by_label("Доступное время", exact=True).select_option(str(minutes))
    for field, value in fields.items():
        dialog.get_by_label(field, exact=True).select_option(label=value)
    dialog.get_by_role("button", name="Применить режим").click()
    expect(page.get_by_text("Режим применён.")).to_be_visible()
    expect(page.locator("#active-mode")).to_have_text(mode)


def test_additional_modes_in_browser(browser, url, journal):
    with browser.new_context() as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        page.goto(url + '/pick')
        page.get_by_role("checkbox", name="Ролевые").check()
        page.get_by_role("button", name="Начать подбор").click()
        title = page.locator("#game-title")
        expect(title).to_have_text("Ученик стеклодува")
        page.get_by_role("button", name="Интересно", exact=True).click()
        expect(page.get_by_text("Добавлено в сохранённое.")).to_be_visible()

        choose_mode(page, "Исследование нового жанра", **{"Новый жанр": "Казуальные"})
        expect(title).to_have_text("Три полки для глины")
        page.get_by_text("Почему эта игра?", exact=True).click()
        expect(page.locator("#recommendation-mechanics")).to_contain_text("Крафт по рецептам")
        page.get_by_role("button", name="Интересно", exact=True).click()
        expect(page.get_by_text("Добавлено в сохранённое.")).to_be_visible()
        page.get_by_role("button", name="Завершить сессию").click()
        expect(page.locator("#active-mode")).to_have_text("Общие интересы")
        expect(page.get_by_role("checkbox", name="Ролевые")).to_be_checked()

        tags = page.get_by_role("list", name="Теги игры")
        choose_mode(page, "Игровые механики", Механика="Тайминг")
        expect(tags.get_by_text("тайминг", exact=True)).to_be_visible()

        choose_mode(page, "Интересующие навыки", Навык="Память")
        expect(tags.get_by_text("память", exact=True)).to_be_visible()
        page.get_by_role("button", name="Неинтересно").click()
        expect(page.get_by_role("heading", name="Больше игр в этом режиме")).to_be_visible()
        page.get_by_role("button", name="К общим интересам").click()
        expect(page.locator("#active-mode")).to_have_text("Общие интересы")
        expect(title).to_be_visible()

        choose_mode(page, "Игровые пространства", Пространство="Космос")
        expect(tags.get_by_text("космос", exact=True)).to_be_visible()
        choose_mode(
            page, "Текущая цель и настроение", minutes=15,
            Цель="Собрать коллекцию", Настроение="Спокойное",
        )
        expect(tags.get_by_text("сад", exact=True)).to_be_visible()
        expect(page.get_by_text("Длительность партии неизвестна.")).to_be_visible()
        timed_title = title.text_content()
        page.reload()
        expect(page.locator("#active-mode")).to_have_text("Текущая цель и настроение")
        expect(title).to_have_text(timed_title)
        page.get_by_role("button", name="Изменить режим").click()
        dialog = page.get_by_role("dialog", name="Режим подбора")
        expect(dialog.get_by_label("Цель")).to_have_value("collect")
        expect(dialog.get_by_label("Настроение")).to_have_value("calm")
        expect(dialog.get_by_label("Доступное время")).to_have_value("15")
        dialog.get_by_role("button", name="Отмена").click()

        page.get_by_role("button", name="Завершить сессию").click()
        expect(page.locator("#active-mode")).to_have_text("Общие интересы")
        expect(page.get_by_role("checkbox", name="Ролевые")).to_be_checked()
        page.get_by_role("link", name=re.compile("Сохранённое")).click()
        expect(page.get_by_role("heading", name="Три полки для глины")).to_be_visible()
        profile_id = page.evaluate("localStorage.getItem('reco.product.profile')")
        shown = [game_id for kind, game_id, _ in journal(profile_id) if kind == "impression"]
        assert len(shown) == len(set(shown))
        assert not errors


def test_research_page_matches_live_profile_without_changing_history(browser, url, journal):
    with browser.new_context() as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        page.goto(url + '/pick')
        page.get_by_role("checkbox", name="Гонки").check()
        page.get_by_role("button", name="Начать подбор").click()
        title = page.locator("#game-title")
        expect(title).to_have_text("Ветряная трасса")
        expect(page.get_by_text("Длительность партии неизвестна.")).to_be_visible()
        expect(page.get_by_text("Неизвестные характеристики")).to_be_visible()
        page.get_by_role("button", name="Интересно", exact=True).click()
        expect(title).to_have_text("Лазурный поворот")

        profile_id = page.evaluate("localStorage.getItem('reco.product.profile')")
        events = journal(profile_id)
        page.get_by_role("link", name="Исследование ML").click()
        expect(page.get_by_role("heading", name="Исследование ML")).to_be_visible()
        expect(page.locator("#research-coverage")).to_contain_text("семантика 32/32")
        expect(page.locator("#research-profile")).to_contain_text("Ветряная трасса")
        expect(page.locator("#research-feedback")).to_contain_text("«Интересно»")
        comparison = page.locator("#research-ranked").get_by_role("row").filter(has_text="Станция мягкой стыковки")
        expect(comparison.get_by_role("cell")).to_have_count(5)
        expect(comparison.get_by_role("cell").nth(1)).to_have_text("12")
        expect(comparison.get_by_role("cell").nth(2)).to_have_text("3")
        expect(comparison.get_by_role("cell").nth(3)).to_have_text("6")
        comparison.get_by_text("Станция мягкой стыковки", exact=True).click()
        expect(comparison.get_by_text(re.compile(r"Семантика.*\+"))).to_be_visible()
        expect(page.locator("#research-cross")).to_contain_text("Станция мягкой стыковки")
        page.reload()
        expect(page.locator("#research-feedback")).to_contain_text("Ветряная трасса")
        assert journal(profile_id) == events

        page.get_by_role("link", name="К подбору").click()
        expect(title).to_have_text("Лазурный поворот")
        assert journal(profile_id) == events
        page.get_by_role("button", name="Неинтересно").click()
        expect(page.get_by_text("Реакция учтена.")).to_be_visible()
        page.get_by_role("link", name="Исследование ML").click()
        expect(page.locator("#research-feedback")).to_contain_text("«Неинтересно»")
        expect(page.locator("#research-profile")).to_contain_text("Лазурный поворот")
        assert not errors


def test_benchmark_replay_is_opt_in_and_keeps_live_card(browser, url, journal):
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        page.goto(url + "/research/benchmarks")
        expect(page.get_by_text("Синтетические каталоги · реакции симулированы")).to_be_visible()
        expect(page.locator("#stage3-models").get_by_role("row")).to_have_count(7)
        expect(page.locator("#transition-positions")).to_contain_text("7 → 4")
        expect(page.locator("#transition-contributions")).to_contain_text("«ветер»")
        assert page.evaluate("localStorage.getItem('reco.product.profile')") is None

        page.get_by_role("link", name="К подбору").click()
        page.get_by_role("checkbox", name="Гонки").check()
        page.get_by_role("button", name="Начать подбор").click()
        title = page.locator("#game-title")
        expect(title).to_have_text("Ветряная трасса")
        profile_id = page.evaluate("localStorage.getItem('reco.product.profile')")
        events = journal(profile_id)
        page.get_by_role("link", name="Исследование ML").click()
        page.get_by_role("link", name="Эксперименты").click()

        expect(page.locator("#stage4-sample")).to_contain_text("120 игр")
        policies = page.locator("#stage4-policies")
        uncertainty = policies.get_by_role("row").filter(has_text="Uncertainty")
        expect(uncertainty.get_by_role("cell").first).to_have_text("0,843")
        page.get_by_label("Симулированных реакций").select_option("5")
        expect(uncertainty.get_by_role("cell").first).to_have_text("0,716")
        expect(page.locator("#replay-card")).to_be_hidden()
        page.get_by_text("Воспроизвести Diversity или Uncertainty").click()
        expect(page.locator("#replay-game")).to_contain_text("Реверс в меловой шахте")
        expect(page.locator("#replay-selection")).to_contain_text("Расстояние")
        replay = page.locator("#benchmark-replay")
        replay.get_by_label("Стратегия", exact=True).select_option("uncertainty")
        expect(page.locator("#replay-game")).to_contain_text("Каркас над пешеходами")
        expect(page.locator("#replay-feedback")).to_contain_text("«Неинтересно»")
        expect(page.locator("#replay-selection")).to_contain_text("Расхождение комитета")
        page.get_by_label("Выборка", exact=True).select_option("stage3_locked_holdout")
        expect(page.locator("#stage4-sample")).to_contain_text("32 игр")
        expect(page.locator("#replay-game")).to_contain_text("Картотека приливов")
        replay.get_by_label("Шаг", exact=True).select_option("1")
        expect(page.locator("#replay-selection")).to_contain_text("Первый лайк общий")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        page.get_by_role("link", name="К подбору").click()
        expect(title).to_have_text("Ветряная трасса")
        assert journal(profile_id) == events
        assert not errors


def test_carousel_visibility_focus_and_session_mobile(browser, url):
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        expect(page.get_by_role("heading", name="Во что сыграем?")).to_be_visible()
        expect(page.get_by_text("Синтетический каталог")).to_be_visible()
        page.get_by_role("button", name="Пропустить настройку").click()
        rows = page.locator(".shelf")
        assert 4 <= rows.count() <= 6
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        before = page.request.get(url + "/api/research/carousel-analytics").json()
        assert before["counts"].get("carousel_impression", 0) < rows.count()
        first = rows.first
        first.scroll_into_view_if_needed()
        first_id = first.get_attribute("data-feed-id")
        analytics = url + "/api/research/carousel-analytics"
        deadline = monotonic() + 7
        while monotonic() < deadline:
            data = page.request.get(analytics).json()
            visible = next((row for row in data["feeds"] if row["feed_id"] == first_id), {})
            if visible.get("events", {}).get("carousel_impression"):
                break
            sleep(.12)
        else:
            pytest.fail("The row stayed visible without an impression")
        assert len(visible["item_positions"]) < first.locator(".tile").count()
        assert not any(row["feed_id"] == rows.last.get_attribute("data-feed-id") for row in data["feeds"])

        first.get_by_role("button", name="Открыть ленту").click()
        focus = page.locator(".focus-card")
        expect(focus).to_be_visible()
        game = focus.locator("h2").inner_text()
        expect(focus.get_by_text("Без обложки")).to_be_visible()
        page.reload()
        expect(focus.locator("h2")).to_have_text(game)
        focus.get_by_role("button", name="Сохранить").click()
        expect(page.get_by_role("status").first).to_have_text("Игра сохранена.")
        focus.get_by_role("button", name="Пропустить", exact=True).click()
        expect(focus.locator("h2")).not_to_have_text(game)
        page.get_by_role("button", name="Отменить последнюю реакцию").click()

        page.get_by_role("link", name="К подборкам").click()
        expect(page.get_by_role("heading", name="Во что сыграем?")).to_be_visible()
        page.get_by_label("Цель").select_option("solve")
        page.get_by_role("button", name="Подобрать на сейчас").click()
        expect(page.get_by_role("heading", name="Сегодня", exact=True)).to_be_visible()
        page.get_by_role("button", name="Завершить сессию").click()
        expect(page.get_by_role("heading", name="Сегодня", exact=True)).to_have_count(0)
        page.get_by_role("link", name="Избранное").click()
        expect(page.get_by_role("heading", name=game, exact=True)).to_be_visible()
        page.get_by_role("button", name="К игре").click()
        expect(page.get_by_text("Синтетическая запись")).to_be_visible()
        page.get_by_role("link", name="Вернуться к подбору").click()
        expect(page.get_by_role("heading", name="Нашли то, что искали?")).to_be_visible()
        page.get_by_role("button", name="Да", exact=True).click()
        expect(page.get_by_role("status").first).to_have_text("Ответ сохранён.")
        page.get_by_role("link", name="История", exact=True).click()
        expect(page.get_by_text("Отмена реакции", exact=True)).to_be_visible()
        page.get_by_text("Сбросить профиль", exact=True).click()
        page.get_by_role("button", name="Подтвердить полный сброс").click()
        expect(page.get_by_role("status").first).to_have_text("Профиль очищен.")
        assert not errors


def test_integrated_carousel_research_and_analytics_in_browser(browser, url):
    with browser.new_context(viewport={"width": 1280, "height": 900}) as context:
        page = context.new_page()
        page.goto(url)
        page.get_by_role("checkbox", name="Гонки").check()
        page.get_by_role("button", name="Сохранить жанры").click()
        first = page.locator(".shelf").first
        expect(first.get_by_role("heading", name="Для вас", exact=True)).to_be_visible()
        game = first.locator(".tile").first
        expect(game.get_by_role("heading", name="Ветряная трасса")).to_be_visible()
        game.get_by_role("button", name="Нравится").click()
        expect(first.get_by_role("heading", name="На реакцию", exact=True)).to_be_visible()

        page.get_by_role("link", name="Игровой профиль").click()
        expect(page.get_by_text("Ранжирование · carousel-ranker-v1")).to_be_visible()
        expect(page.locator("#reaction-caption")).to_contain_text("Ветряная трасса")
        change = page.get_by_role("row").filter(has_text="На реакцию").first
        expect(change.get_by_role("cell", name="6", exact=True)).to_be_visible()
        expect(change.get_by_role("cell", name="1", exact=True)).to_be_visible()
        summary = page.get_by_text("Описание, инструкция и синтетические отзывы", exact=True)
        revised = page.locator("#evidence > details").filter(has=summary)
        summary.click()
        expect(revised.get_by_role("heading", name="Архив дрейфующих маяков")).to_be_visible()
        expect(revised.get_by_role("cell", name="0,587", exact=True).first).to_be_visible()

        page.get_by_role("link", name="Аналитика витрины").click()
        expect(page.get_by_role("heading", name="Аналитика подбора")).to_be_visible()
        expect(page.get_by_role("cell", name="Переход", exact=True)).to_be_visible()
        page.get_by_label("Источник").select_option("simulated")
        expect(page.get_by_text("В выбранном источнике пока нет событий.")).to_be_visible()

def test_local_profile_switch_and_visit_metrics(browser, url):
    with browser.new_context(viewport={"width": 1280,"height": 900}) as context:
        page=context.new_page()
        page.goto(url)
        expect(page.locator(".tile").first).to_be_visible()
        first=page.evaluate("localStorage.getItem('reco.product.profile')")
        page.locator(".tile").first.get_by_role("button",name="Нравится").click()
        expect(page.get_by_text("Реакция учтена. Подбор обновлён.")).to_be_visible()
        page.locator("#profile-menu summary").click()
        page.get_by_role("button",name="+ Новый чистый профиль").click()
        page.wait_for_function("(old) => localStorage.getItem('reco.product.profile') !== old",arg=first)
        expect(page.locator(".tile").first).to_be_visible()
        second=page.evaluate("localStorage.getItem('reco.product.profile')")
        assert first != second
        assert page.request.get(url+"/api/profiles/"+first+"/saved").json()
        assert page.request.get(url+"/api/profiles/"+second+"/saved").json()==[]
        page.locator("#profile-menu summary").click()
        page.get_by_role("button",name="Гость 1",exact=True).click()
        page.wait_for_function("(old) => localStorage.getItem('reco.product.profile') === old",arg=first)
        expect(page.locator(".tile").first).to_be_visible()
        page.wait_for_function("""async () => {
          const d=await (await fetch('/api/research/product-metrics')).json();
          return (d.counts.feedback||0)>=1 && d.funnel.visits>=2;
        }""",timeout=15000)
        page.goto(url+"/admin")
        expect(page.get_by_role("heading",name="Воронка и время поиска")).to_be_visible()
        expect(page.locator("#product-metrics")).to_contain_text("Завершённые:")
