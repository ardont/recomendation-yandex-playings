# Stage 7. Выпуск с реальным каталогом

Релиз подготовлен от `349c64d7b1db4ec2f39a947523b89db6e451f055`. Первая поставка D содержала 30 карточек. Проверенная текущая поставка содержит 500 игр и 25 жанров. У всех 500 есть векторы MiniLM размерности 384. Инструкции доступны у 436 игр, выделенные аспекты у 359. Словарь содержит 570 записей, из них 377 встречаются в текущем срезе. Все 30 прежних ID входят в новый каталог. [Исходная сборка #31](https://github.com/ardont/recomendation-yandex-playings/pull/31) · [Поставка #28](https://github.com/ardont/recomendation-yandex-playings/issues/28) · [Проверка поставки в PR #34](https://github.com/ardont/recomendation-yandex-playings/pull/34) · [Критерии #26](https://github.com/ardont/recomendation-yandex-playings/issues/26)

| Артефакт | Идентификатор |
|---|---|
| Текущий снимок из 500 игр | `0133fc274f6b2780db7b3a9b3f1fbf719c991a2956ae11c4a069bb3397dd752c` |
| SHA-256 манифеста текущего снимка | `d64b7919696eba377c635204d98235d2a337836fe36a71f8563b7c8fa86b21d3` |
| SHA-256 исходного пакета 500 игр | `9c3a9c909a3a773564c569e9db497a40ada9d25693fdad63c539c26917a22f24` |
| Первый снимок из 30 игр | `994e851b742dc796d934ff29ea0d151a5807123cd9729c78b6db15ac9cc3249b` |
| SHA-256 манифеста первого снимка | `8edcc2e8bb192f726ff3ad929bdc5c53f5727606e0cff7284175256ee5bcabab` |
| SHA-256 исходного пакета 30 игр | `f8fcf678d655e639baebcb0a2833420cfedd8deb707953b34dcc224c89f8becd` |
| Ранжировщик B | `23cb195f6b929e6d0cee8cef90b1e19b803d9182` |
| Пайплайн A | `49a05c4d5d88b242dac2b3aefb52b5557119861c` |

Файлы поставок находятся в `data/raw/live_yandex/expanded-500` и `data/raw/live_yandex/first-30` в worktree D. Для другого рабочего окружения используйте эту поставку по согласованному каналу передачи. Корпус читается с локального диска.

## Проверка и запуск

Задайте путь к каталогу, внутри которого лежит `manifest.json`.

```bash
export STAGE7_SNAPSHOT=/absolute/path/to/expanded-500/runtime/snapshots/0133fc274f6b2780db7b3a9b3f1fbf719c991a2956ae11c4a069bb3397dd752c
export STAGE7_MANIFEST_SHA=d64b7919696eba377c635204d98235d2a337836fe36a71f8563b7c8fa86b21d3

python -m pip install -r requirements-cpu.lock
python -m scripts.verify_stage7_snapshot --snapshot "$STAGE7_SNAPSHOT" --manifest-sha256 "$STAGE7_MANIFEST_SHA" --smoke

RECO_SNAPSHOT_PATH="$STAGE7_SNAPSHOT" RECO_SNAPSHOT_MANIFEST_SHA256="$STAGE7_MANIFEST_SHA" \
  RECO_DB_PATH=data/local/stage7.sqlite3 python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8007
```

[Витрина](http://127.0.0.1:8007/) · [Одиночный подбор](http://127.0.0.1:8007/pick) · [Аналитика реального каталога](http://127.0.0.1:8007/research/analytics?catalog=real)

Контейнер читает артефакты из тома только для чтения. Установка зависимостей выполняется при сборке.

```bash
docker build --platform linux/amd64 -t reco-stage7:amd64 .
docker run --rm --platform linux/amd64 --network none \
  --mount "type=bind,source=$STAGE7_SNAPSHOT,target=/catalog,readonly" reco-stage7:amd64 \
  python -m scripts.verify_stage7_snapshot --snapshot /catalog --manifest-sha256 "$STAGE7_MANIFEST_SHA" --smoke
docker run --rm --platform linux/amd64 -p 127.0.0.1:8007:8000 -v reco-stage7-state:/state \
  --mount "type=bind,source=$STAGE7_SNAPSHOT,target=/catalog,readonly" \
  -e RECO_SNAPSHOT_PATH=/catalog -e "RECO_SNAPSHOT_MANIFEST_SHA256=$STAGE7_MANIFEST_SHA" reco-stage7:amd64
```

Для публикации следующей генерации D передаёт пакет по тому же формату. A строит новый неизменяемый снимок командой `python -m src.enrichment --package /absolute/path/to/package.json --output-dir /absolute/path/to/runtime`. C запускает проверку с новым SHA и перезапускает витрину с той же базой SQLite. Профиль, избранное и журнал переживают обновление. События витрины получают ID снимка, а действие по старому макету требует обновления страницы. Для нестандартной таксономии укажите `--taxonomy` при проверке и `RECO_TAXONOMY_PATH` при запуске. [Подготовка A](16_game_enrichment.md) · [План передачи Stage 7](https://github.com/ardont/recomendation-yandex-playings/blob/c84a34d45b3a6041fa4fd59a0b1f6c7d8b74d188/docs/23_data_transfer_and_swarm.md)

## Как данные доходят до карточки

```mermaid
flowchart LR
    D["Поставка D · каталог v0 и теги"] --> A["Обогащение A · MiniLM, таксономия и свидетельства"]
    A --> G["Приёмка снимка · SHA-256 и ID"]
    G --> C["FastAPI · закреплённый снимок"]
    C --> B["CarouselRanker · баллы игр и лент"]
    B --> UI["Витрина · карточки · объяснения"]
    UI --> DB["SQLite · реакции, сохранение и события"]
    DB --> C
    DB --> M["Аналитика и экспорт с ID снимка"]
```

В реальной сборке добавлена лента «Исследовать мир». Её допуск использует признаки исследования из модели B. В первом срезе условию отвечали пять игр. В следующем срезе состав ленты рассчитан теми же правилами по новым данным. Внутренний порядок учитывает совпадение темы, действия, пространства, семантику и исходные теги. Пустые ленты скрываются. На цифровой карточке указывается неизвестная длительность, когда источник её не подтверждает. [Конфигурация ленты](../src/api/release_carousels.json) · [Контракт B](17_carousel_ranking.md)

Исследовательская страница показывает позиции в реальной витрине и численные вклады из расчёта. Для демонстрации A задайте `RECO_STAGE7_ENRICHMENT_REPLAY=/absolute/path/to/replay/catalog_replay.json`. Каталог `replay/store/snapshots` поставляется рядом с отчётом и содержит предыдущие ревизии. На ноутбуке агента A это `data/raw/stage7-expanded/replay` в его worktree. В контейнере смонтируйте этот каталог только для чтения и задайте путь к отчёту внутри контейнера. Встроенная демонстрация синтетических ревизий A остаётся доступной на той же странице. В аналитике фильтр «Реальные игры» применён к данным экрана и к экспорту. Переход и ответ о выборе записываются как разные события. [Описание аналитики](20_carousel_analytics.md)

## Приёмка

```bash
python -m pip install -r requirements-cpu.lock -r requirements-dev.txt
python -m playwright install chromium
python -m pytest -q

RECO_STAGE7_SMOKE_SNAPSHOT="$STAGE7_SNAPSHOT" RECO_STAGE7_SMOKE_MANIFEST_SHA256="$STAGE7_MANIFEST_SHA" \
  RECO_STAGE7_CHECK_LIVE_LINKS=1 python -m pytest -q -s tests/test_stage7_real_browser.py
```

Чтобы повторить переход с 30 на 500 игр, задайте перед запуском браузерных тестов путь к первому снимку и его контрольную сумму.

```bash
export RECO_STAGE7_SMOKE_PREVIOUS_SNAPSHOT=/absolute/path/to/first-30/runtime/snapshots/994e851b742dc796d934ff29ea0d151a5807123cd9729c78b6db15ac9cc3249b
export RECO_STAGE7_SMOKE_PREVIOUS_MANIFEST_SHA256=8edcc2e8bb192f726ff3ad929bdc5c53f5727606e0cff7284175256ee5bcabab
export RECO_STAGE7_SMOKE_ENRICHMENT_REPLAY=/absolute/path/to/replay/catalog_replay.json
```

Тест браузера использует отдельную временную базу. Путь к `catalog_replay.json` дополнительно включает проверку реального обогащения. Флаг `RECO_STAGE7_CHECK_LIVE_LINKS=1` включает переходы по ссылкам поставки. Снятие флага оставляет проверку реальных данных, профилей и интерфейса без внешней сети. Опция `--check-launch-links` CLI проверяет HTTP HEAD на небольшой выборке, останавливается на 403 или 429 и отдельно возвращает статус для ручной проверки таких ссылок.

[Аудит и результаты](26_stage7_audit.md) · [Сценарий защиты](27_stage7_demo.md)
