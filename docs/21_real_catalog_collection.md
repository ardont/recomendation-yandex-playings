# Сбор реального каталога Яндекс Игр

## Основание и объём

В задаче #28 владелец проекта зафиксировал сообщение команды о разрешении организаторов хакатона собирать публичные данные Яндекс Игр. В #26 приведено то же сообщение. Первичный ответ организаторов и отдельные условия по перепубликации материалов или сбору текстов отзывов в доступных задачах отсутствуют. `source.permission_ref` указывает на свидетельство команды. Каталог подготовлен для локальной работы команды в рамках хакатона. Исходные описания, инструкции и выборки хранятся в `data/raw` на общем рабочем компьютере. [#28](https://github.com/ardont/recomendation-yandex-playings/issues/28) · [#26](https://github.com/ardont/recomendation-yandex-playings/issues/26)

Коллектор запрашивает публичные HTML карточки, категории, словарь тегов и страницы индекса. Запросы следуют последовательно с интервалом 2 секунды между окончанием ответа и следующим запросом. При HTTP 401, 403, 429 или CAPTCHA коллектор завершает сетевой этап, записывает причину и сохраняет собранную часть. `Retry-After` сохраняется в отчёте. Кеш сохраняет разрешённую проекцию полей, время и SHA-256 исходного ответа. Повторный запуск с тем же кешем возобновляет сбор. [Каталог](https://yandex.ru/games/) · [Robots](https://yandex.ru/robots.txt)

## Проверенные источники полей

| Публичная страница | Поля и доказательства |
| --- | --- |
| Игровая карточка `/games/app/…` | JSON-LD `VideoGame`, `__playPageData__.gameData` и `__appData__`. ID сравнивается с конечным и canonical URL. `gameData` даёт описание, инструкцию, ID категорий, ID тегов, облачные сохранения, языки и рейтинги. Язык страницы из `inLanguage` хранится отдельно от языков игры. |
| Категория `/games/category/<slug>` | Связь фиксируется по `CollectionPage.mainEntity` → `ItemList`. `rank_basis=category_itemlist_position` задаёт позицию в полученном списке. Следующая страница категории в проверенной выдаче повторила первую. |
| Словарь `/games/tags` | `__appState__.tagDataMappedByID` дал 570 ID с названиями. Ссылки на тег в словаре указывают на страницу, где непосредственно зафиксировано соответствие. |
| Индекс `/games/all-games` | Публичные ссылки на карточки и фактически присутствующая ссылка следующей страницы `?page=N`. Категории берутся из самих карточек. Состав выборки отражает порядок обходимых страниц и набор выбранных категорий. |

Наблюдения из карточки пишутся с `rank_basis=card_category` и пустым `rank`. В контракте v0 жанровые коды берутся из кодов категорий карточки. `new` и `editors_choice` остаются членствами. `source_tags` и `source_tag_ids` содержат исходные ID, `source_tag_titles` разрешаются через словарь. Наблюдаемые категории и исходный SHA-256 карточки записаны в `provenance.json`.

Имена разработчиков, возрастные ограничения, обложки, снимки экрана, игроковые оценки 1–5 и рейтинг платформы 0–100 хранятся в нормализованном исходном каталоге. Для `release_date` используется `VideoGame.datePublished` с резервным источником `firstPublished`. В `review_count` попадает `aggregateRating.reviewCount` с указанием поля в provenance. `player_rating_count` берётся из `gameData.ratingCount`. `text_review_count` остаётся неизвестным. Карточка может показывать агрегат при отсутствии видимого списка отзывов. [Объяснение двух рейтингов](https://www.yandex.ru/support/games/ru/process.html)

### Сверка готовых парсеров

- YaGamesMCP `c08c515654c6a5562c342b71bbdf114ceb7a3d61`, MIT. Публичный клиент читает `__appData__`; структура подтверждена запросами. Для подробностей карточки потребовался наблюдаемый `__playPageData__`. [YaGamesMCP](https://github.com/PETERGS27/YaGamesMCP/tree/c08c515654c6a5562c342b71bbdf114ceb7a3d61)
- Ссылка ByRandom18 ведёт на MASh4p/YandexGamesDB, `2972a9959e91af4dc88df732eea6d9741b0921a4`. У репозитория режим All Rights Reserved. Публичные страницы индекса и категорий проверены отдельно. Использован Python-коллектор из PR #32 с адаптацией к наблюдаемому HTML. [YandexGamesDB](https://github.com/MASh4p/YandexGamesDB/tree/2972a9959e91af4dc88df732eea6d9741b0921a4) · [PR #32](https://github.com/ardont/recomendation-yandex-playings/pull/32)

## Воспроизведение

Запускайте из корня ветки. На использованном macOS для Python.org потребовался `export SSL_CERT_FILE=/etc/ssl/cert.pem`. Используйте Python проекта с установленными зависимостями из `requirements.txt` и `requirements-taxonomy.txt`. Пайплайн обогащения читает закреплённый MiniLM с локального кеша. При первом запуске загрузку этих весов можно разрешить флагом `--download-model`.

```bash
permission_ref='https://github.com/ardont/recomendation-yandex-playings/issues/28'
cache='data/raw/live_yandex/cache'
python -m scripts.collect_public_yandex --permission-ref "$permission_ref" \
  --limit 8 --max-pages 30 --cache "$cache" --out data/raw/live_yandex/smoke

run='data/raw/live_yandex/first-30'
python -m scripts.collect_public_yandex --permission-ref "$permission_ref" \
  --limit 30 --max-pages 65 --cache "$cache" --out "$run/source"
python -m src.ingestion --package "$run/source/package.json" --validate-real --prepare-ml \
  --output-dir "$run/ingested"
python -m src.enrichment --package "$run/source/package.json" \
  --output-dir "$run/runtime" --cache data/raw/live_yandex/minilm.sqlite

snapshot=$(cd "$run/runtime/current" && pwd -P)
RECO_SNAPSHOT_PATH="$snapshot" RECO_SOURCE_TAGS_PATH="$snapshot/source_tags.json" \
  python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
```

Для расширения используйте новый `run` и тот же кеш. Применённые пределы страниц для 500 и 1 000 карточек составляют 650 и 1 200. Команда `shasum -a 256 -c SHA256SUMS` из корня каждого переданного пакета проверяет исходный пакет, импорт и файлы снимка. Агент C получает путь к неизменяемому снимку из `runtime/snapshots`, а `runtime/current` удобен для своего локального запуска.

| Где искать | Содержимое |
| --- | --- |
| `source` | `package.json`, каталог с дополнительными полями, словарь, исходные членства, provenance и `collection_report.json` |
| `ingested` | `catalog_validation.json`, `catalog_ml.json`, `quality_report.json`, `dataset_stats.json`, `dataset_report.md`, `matrix.csv`, `memberships.csv` |
| `runtime/snapshots/<id>` | `manifest.json`, `catalog_ml.json`, `game_features.jsonl`, `game_evidence.jsonl`, `source_revisions.jsonl` и `source_tags.json` |

## Результаты 13 декабря 2026 года

| Срез | Карточки HTTP 200 | Жанровые коды | Использованные теги | Без инструкции | Без оценки игроков | Без рейтинга платформы | Ошибки источника |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Пилот | 8 | 11 | 69 | 0 | 0 | 0 | 0 |
| Первый экспорт | 30 | 13 | 135 | 0 | 1 | 0 | 0 |
| Расширение | 500 | 25 | 377 | 64 | 13 | 6 | 4 |

У первых 30 карточек проверены 110 исходных наблюдений о членстве: 65 из карточек и 45 из списков категорий. У 500 игр 1 132 наблюдения: 940 из карточек и 192 из списков. После связывания с жанрами действующий импортёр подготовил 216 и 2 179 строк членств. Жанровая матрица содержит 182 и 650 ячеек соответственно. Все ID тегов разрешились. У расширения одна карточка без тегов. Четыре HTTP 404 относятся к URL из исторического списка `349128`, `389490`, `533382`, `409356` и перечислены в файле отчёта.

У первых 30 игр 30 векторов MiniLM размерности 384, у 25 игр есть аспект выше действующего порога. У 500 игр 500 векторов и 359 игр с аспектами. В отдельном локальном тесте FastAPI загрузил реальный каталог, создал профиль и вернул canonical URL из своей операции запуска после показа карточки. В Chromium 145 для ID `354517`, `509015`, `186197` получены HTTP 200 и документы игровых фреймов. У `354517` видим игровой `canvas`. Проверка ограничена доступностью перехода и отрисовки.

Для всех 487 карточек с `aggregateRating.reviewCount` в срезе из 500 значение совпало с `gameData.ratingCount`. В Chromium отдельный список отзывов не отобразился. Справка Яндекс Игр описывает отображение отзывов на странице игры. Покрытие разрешённым текстовым корпусом Яндекс Игр в этой поставке равно 0. Для исследования аспектов подготовлена отдельная выборка Steam с источником UCSD. [Справка Яндекс Игр](https://www.yandex.ru/support/games/ru/process.html) · [Реестр внешних выборок](25_external_dataset_registry.md)

## Контрольные суммы передачи

| Артефакт | SHA-256 `manifest.json` или `package.json` |
| --- | --- |
| `first-30/source/package.json` | `f8fcf678d655e639baebcb0a2833420cfedd8deb707953b34dcc224c89f8becd` |
| `first-30/runtime/snapshots/994e851b742dc796d934ff29ea0d151a5807123cd9729c78b6db15ac9cc3249b/manifest.json` | `8edcc2e8bb192f726ff3ad929bdc5c53f5727606e0cff7284175256ee5bcabab` |
| `expanded-500/source/package.json` | `9c3a9c909a3a773564c569e9db497a40ada9d25693fdad63c539c26917a22f24` |
| `expanded-500/runtime/snapshots/0133fc274f6b2780db7b3a9b3f1fbf719c991a2956ae11c4a069bb3397dd752c/manifest.json` | `d64b7919696eba377c635204d98235d2a337836fe36a71f8563b7c8fa86b21d3` |
| `data/raw/external/prepared-v2/manifest.json` | `b2b18faf72f68a6e2dd6de6f4ba2f0fdf0d15c875f0193e91e9a8f27745ea6d4` |

Agent C получил пути первого и расширенного срезов в рабочем чате. Agent A и Agent B получили пути выборок, реестр полей, условия использования и контрольные суммы. `swarm_status` подтвердил Hydrogen для `design` и `review`. Оба обращения завершились локальной ошибкой `OMNIROUTE_API_KEY is not configured in local environment`, внешних вызовов было 0. Проверка структуры выполнена локальным кодом.

Локальный Graphify 0.9.129 построил AST-граф из 76 файлов Python. Узкие запросы проследили контракты коллектора, импортёра, обновления признаков и подготовки внешних выборок. В индекс вошли исходники и тесты. [Graphify](https://github.com/Graphify-Labs/graphify)

Полный `pytest -q` дал 114 passed, 1 skipped и 25 subtests passed. Дополнительный тест DuckDB прошёл в отдельном окружении. При первом запуске полной проверки мобильный тест каруселей один раз упал на возврате к подборкам, затем прошёл отдельно и в полном повторном прогоне. Повторный запуск пилота использовал 17 записей кеша и 0 сетевых запросов.
