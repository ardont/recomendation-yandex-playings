# Отчёт интеграционного тестирования

Стабильный срез `demo-v1.0.0` в `work/product` включает `work/data` по `6ddb67b` и `work/ml` по `df06b94`. При сверке удалённых веток `main` был на `ac6136d`, исследовательская ветка каталога — на `c62128e`, а `work/evaluation-data` — на `dc66ede` с разметкой расширенного бенчмарка. Тег фиксирует состояние перед экспериментами Active Learning. [Интеграционный PR #18](https://github.com/ardont/recomendation-yandex-playings/pull/18)

## Результаты

| Компонент | Проверено | Результат |
|---|---|---|
| Data | Прямой импорт и импорт пакета с подготовкой для NLP | Совпали каталог, матрица, членства, отчёт качества и статистика. В каталоге 32 записи, в матрице 32 ячейки, в экспорте 45 членств. |
| ML | Тот же набор ID в каталоге и JSONL, подготовка MiniLM, M0–M6 и диагностика классификации | 32 вектора по 384 координаты, 32 записи с исходными тегами, 25 игр с известными оценками таксономии. Комплектный JSONL воспроизведён побайтово. |
| API и SQLite | Актуальный движок, режимы, fallback, конкурентные повторы запросов, повторный вход, журнал, сохранённое и сброс | Повторный GET сохраняет текущую карточку и показ. Сессия и устойчивые реакции изолированы. Исследовательский GET читает профиль без новых событий. |
| Frontend | Старт без жанров, «Головоломки» и «Гонки», шесть режимов, смена жанра, перезагрузка, исчерпание, переход и полный сброс | Сценарии прошли в Chromium 145.0.7632.6. Для «Гонок» проверена ширина 390 пикселей. |
| Чистый CPU-запуск | Установка в новом venv из lock-файла, старт Uvicorn, браузерные маршруты и API, покрытие MiniLM | HTTP-проверки прошли при `HF_HUB_OFFLINE=1`. При ответе профиля семантика загружена для 32 игр. |

`python -m pytest -q` выполнил **65 тестов и 11 подтестов**. Проверка зависимостей `pip check` прошла. Среда — Apple M4, macOS 26.6.2, Python 3.13.5, SQLite 3.49.1, scikit-learn 1.10.0, NumPy 2.5.5, SciPy 1.18.1. При подготовке векторов проверены ONNX Runtime 1.32.0 и tokenizers 0.23.3.

Повторная оценка M0–M6 воспроизвела все 224 строки результатов с отдельным замером времени. CSV метрик классификации совпал побайтово. Micro-F1 составил 0,485 для исходного test и 0,542 для нового синтетического holdout. [Протокол ML](09_recommendation_experiments.md)

## Проверка живой выдачи

| Профиль | Первая игра |
|---|---|
| Без жанра | «Разгон на льду» |
| Головоломки | «Световые швы» |
| Гонки | «Ветряная трасса» |

После лайка «Ветряной трассе» «Лазурный поворот» поднялся со второго места на первое. Исследовательский экран исключил обе уже показанные игры. На одинаковом наборе оставшихся кандидатов «Станция мягкой стыковки» заняла 12-е место без реакции, 3-е в полной выдаче и 6-е при снятии таксономических вкладов. Для её балла 0,1416 вклад MiniLM составляет +0,1176. Для «Ближе к центру» один из вкладов идёт от исходного тега «ветер». В тесте сумма вкладов совпала с баллом модели.

После лайка «Ученику стеклодува» режим «Казуальные» показал «Три полки для глины» с вкладом «Крафт по рецептам». Лайк в теме сохраняется в списке игр и действует в рамках сессии. После выхода остаётся исходная долгосрочная реакция. Для всех записей демо длительность неизвестна. Отдельная тестовая фикстура проверяет приоритет известной подходящей длительности и исключение игр сверх лимита.

Проверено обновление SQLite из версии `f2b60ab`. Текущая карточка с объяснением, сохранённое, журнал и отдельные реакции сессии доступны после запуска новой версии.

Кнопка «К игре» для синтетического каталога использует локальную демостраницу. Для разрешённого каталога API сохраняет и возвращает исходный рабочий URL. Журнал считает переходы по ссылке.

## Воспроизведение

Запустите тесты из корня репозитория после установки пакетов. [Быстрый старт](../README.md#быстрый-старт-на-cpu)

```bash
python -m pip install -r requirements-cpu.lock -r requirements-dev.txt
python -m playwright install chromium
python -m pytest -q
python -m pip check
```

Файлы перепроверки записываются под `data/local/recheck`. Для `--offline` в кеше должны быть токенизатор и ONNX выбранной ревизии MiniLM. При первом запуске подготовки в новом окружении удалите этот аргумент, чтобы скачать модель. Серверу загрузка весов не нужна. [Подготовка модели](taxonomy_induction.md)

```bash
python -m src.ingestion data/fixtures/dev_catalog.json \
  --output-dir data/local/recheck/catalog
python -m src.ingestion --package data/fixtures/dev_catalog_package.json \
  --prepare-ml --output-dir data/local/recheck/package
python -m src.recommender.prepare \
  --catalog data/processed/catalog.json --source-tags data/fixtures/dev_source_tags.csv \
  --taxonomy-features data/fixtures/taxonomy_induction/game_features.jsonl \
  --taxonomy data/fixtures/taxonomy_induction/taxonomy.json \
  --output data/local/recheck/game_features.jsonl --offline
python -m scripts.evaluate --catalog data/fixtures/dev_catalog.json \
  --features data/local/recheck/game_features.jsonl --source-tags data/fixtures/dev_source_tags.csv \
  --output data/local/recheck/ml
python -m scripts.analyze_taxonomy --catalog data/fixtures/dev_catalog.json \
  --output data/local/recheck/ml --offline
```

Эксперименты используют замороженный `data/fixtures/dev_catalog.json` вместе с разметкой и разбиением. Сервис использует его экспорт `data/processed/catalog.json` с теми же текстами, тегами, жанрами и порядком ID. Поле членства остаётся у исходной фикстуры, поэтому контрольные суммы файлов различаются.

| Артефакт | SHA-256 |
|---|---|
| `data/processed/catalog.json` | `024147fcc4c1b5eefe4be2be59220397cf92689a4968c18d8dd9dbb238e4f0ee` |
| `data/fixtures/dev_catalog.json` | `5c841e5d271655159c4772d09a4951289163827d07b03602a8a92607b2f8da8c` |
| `data/fixtures/taxonomy_induction/taxonomy.json` | `1df11247885d90bd9bc9313fa420da9c36bc667af079cdd8927192b11861560f` |
| `data/fixtures/recommendation_demo/game_features.jsonl` | `5ffb26c5a55861ea8e8aa5c36df24e3f5b2c40512565d5bec1a1cd37ac0def49` |

[Сценарий защиты](12_demo_script.md) · [Финальная архитектура](13_final_architecture.md)
