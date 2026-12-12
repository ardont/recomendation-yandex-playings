# 17. Независимое ранжирование каруселей

`CarouselRanker` готов к подключению в Product. Он использует признаки текущего `RecommendationEngine` и возвращает карусели из каталога v0. Первый уровень отбирает кандидатов и считает баллы отдельно для каждой ленты. Второй выбирает порядок лент и распределяет повторяющиеся игры. [Общий контракт #20](https://github.com/ardont/recomendation-yandex-playings/issues/20) · [Приёмка #22](https://github.com/ardont/recomendation-yandex-playings/issues/22) · [PR #29](https://github.com/ardont/recomendation-yandex-playings/pull/29)

## Подключение

Экземпляр создаётся для одного поколения каталога, признаков и опционального sidecar. При публикации следующего поколения создайте новый `RecommendationEngine` и замените `CarouselRanker` одним обновлением состояния приложения. Схема конфигурации остаётся прежней. Бизнес-состояние, журнал, текущая карточка и сохранение сессии принадлежат Product. [Sidecar Agent A](https://github.com/ardont/recomendation-yandex-playings/issues/21) · [Интеграция Agent C](https://github.com/ardont/recomendation-yandex-playings/issues/24)

```python
from pathlib import Path

from src.recommender.carousels import CarouselRanker
from src.recommender.engine import RecommendationEngine
from src.recommender.io import read_json, read_jsonl

catalog = read_json(Path("data/fixtures/dev_catalog.json"))
features = read_jsonl(Path("data/fixtures/recommendation_demo/game_features.jsonl"))
engine = RecommendationEngine(catalog, features)
ranker = CarouselRanker(engine)
profile = {"genres": ["race"], "likes": ["dev-005"], "dislikes": []}
session = {"genres": [], "likes": [], "dislikes": []}
excluded_ids = {"dev-005"}
context = {"goal": "react", "mood": None, "time_minutes": None, "theme": None}

rows = ranker.rank(profile, session, excluded_ids, context=context, limit_rows=6, limit_items=5)
one_row = ranker.rank_feed("today", profile, session, excluded_ids, context=context, version="1")
```

- `definitions=None` читает [версионированный JSON](../src/recommender/carousel_definitions.json). Можно передать путь, список словарей или объектов `FeedDefinition`. Версия — строка. Одновременно загружается одна версия каждого ID.
- `game_evidence` принимает строки sidecar, словарь по `game_id` или путь к JSONL. [Синтетический пример](../data/fixtures/carousel_demo/game_evidence.jsonl)
- `context` принимает необязательные `goal`, `mood`, `theme`, `time_minutes`. Канонические темы — `think`, `reaction`, `relax`, `collection`, `explore`, `create`, `plan`. Поддерживаются псевдонимы режима продукта, включая `solve`, `react`, `calm`, `collect`. В `theme` также можно передать `aspect:<tag_id>` или `tag:<название>`. Для «Сегодня» все указанные ограничения должны выполняться.
- `stats` принимает словарь с ключами `(feed_id, version)` или `feed_id:version`, либо список строк с этими полями. Реальные записи содержат целые `impressions`, `selections` и `synthetic: false`. Если передано поле `simulated`, оно должно быть `false`. `selections` — атрибутированные выборы по уникальным видимым показам по одному правилу агрегации. При неизвестных данных вклад нейтрален. Учитывается только совпадающая версия. Вклад ограничен формулой `0.12 × selections / (impressions + 50)`.
- Выход строки содержит `feed_id`, `version`, `title`, `scope`, `objective`, `score`, `reasons`, `items` и `diagnostics`. В элементе есть `game_id`, `score`, `reasons`, `contributions`. Вклад имеет `block`, `label`, `value` и опциональный именованный `feature`. Сумма вкладов даёт балл. `diagnostics.theme_evidence` перечисляет совпадения по всем обязательным условиям ленты. Числа описывают расчёт ранга.
- `rank_feed` возвращает одну полку или `None` для недоступного ID, версии или пустого набора. Её удобно вызывать из режима одиночной карточки с привязанным контекстом. Чтение `rank` и `rank_feed` не создаёт событий.

Долгосрочные реакции используются в `personal` и в настройках общей темы у `global`. Содержимое `session` ранжируется по реакциям текущей сессии. Показанные, оценённые и пропущенные ID исключаются глобально через `excluded_ids`. Пропуск передаётся только в исключения и не меняет предпочтения. Появление в результате чтения ещё не означает видимость.

## Баллы и ограничения

| Лента | Область | Основной сигнал |
|---|---|---|
| Для вас | Personal | Жанры, семантика, тексты и знакомые характеристики по долгосрочному профилю. |
| Знакомые механики — новые жанры | Personal | Подходящий опыт по механикам и навыкам за пределами опорных жанров, с текстовым и теговым fallback. |
| Подумать | Global | Логика, сопоставление, планирование. |
| На реакцию | Global | Тайминг, управление, реакция и темп. |
| Расслабиться | Global | Маркер спокойного темпа в тексте, тегах или аспектах. |
| Собрать коллекцию | Global | Пополнение коллекций по разметке и исходным тегам. |
| Сегодня | Session | Явная цель, настроение, тема или подтверждённое время. |
| Удиви меня | Personal | Новый для профиля жанр при наличии связи со знакомым опытом. |

Каждая строка применяет свою проверку кандидатов до сортировки. После этого веса доступных блоков нормируются по игре. Отдельно учитываются фактические реакции на тему, соответствие контексту, качество верхних кандидатов, количество игр, жанровая новизна и реальные агрегаты. При равном балле действуют порядок каталога и порядок определения лент. Пустые ленты скрываются. На видимой витрине повтор получает штраф 0,10 и допускается максимум в двух строках. Сходство с уже выбранными строками по Jaccard влияет на следующий выбор ленты. Открытие отдельной ленты использует её собственный порядок.

«Сегодня» с ограничением времени принимает игру только при известных и подтверждённых `startup_minutes` и `round_minutes`. Известная длительность раунда при неизвестном старте остаётся неполной. Новизна описывает жанр относительно профиля. Дата сбора карточки не даёт признака новинки. Стартовый каталог не даёт ленты популярности.

## Smoke-тест

```sh
.venv/bin/python -m pytest -q tests/test_carousels.py
.venv/bin/python scripts/smoke_carousels.py
```

На синтетическом демо проверяются профили без жанра, `puzzles` и `race`. В «На реакцию» «Смена световых ворот» (`dev-024`) идёт перед «Табелем дождевого трамвая» (`dev-016`) с тематическими баллами 0,980 и 0,740. В «Знакомых механиках» оценки связи с опытом дают преимущество трамваю, 0,965 против 0,452. [Smoke-тест](../scripts/smoke_carousels.py)

При одинаковом исключении `dev-005` лайк «Ветряной трассы» поднял «На реакцию» с шестого места на первое. Вклад реакций на тему составил +0,237. В «Для вас» `dev-008` поднялась со второго места на первое. Обе игры получили одинаковый вклад жанра (+0,395). Теги дали `dev-008` +0,029 против +0,015 у `dev-006`, семантика +0,076 против +0,072.

В двух поколениях sidecar Agent A сила темы «Подумать» для `enrich-beacon-archive` выросла с 0,443 по `mechanics.matching` до 0,575 по `skills.logic`. Обновление меняет объяснение и версию признаков. Время сессии в обоих поколениях неизвестно. [Снимки Agent A](https://github.com/ardont/recomendation-yandex-playings/tree/398ea6686fe57a4d87e9eb38c76f2a4d97c7cc48/data/fixtures/enrichment/handoff)

## Исследовательские ленты

Product может читать пример [реестра Discovery](../data/experiments/stage6/discovery.json) как отдельный демонстрационный артефакт. Стандартные определения используют стратегию `relevance`. Для офлайн-эксперимента можно отдельно создать `ExplorationCarouselRanker(engine, exploration_definitions("adaptive"))`. Меняются исследовательские строки «Знакомые механики» и «Удиви меня», их версии получают суффикс стратегии. [Протокол Discovery и exploration](18_carousel_experiments.md)
