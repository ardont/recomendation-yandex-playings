# Stage 7. Game Intelligence на реальном каталоге

Проверены 500 реальных карточек из разрешённой поставки Agent D. MiniLM рассчитала 500 векторов, у 359 игр есть хотя бы один аспект. Использованы 377 из 570 ID словаря, все 377 разрешены в названия. Инструкция доступна у 436 карточек. Снимок `0133fc274f6b` и его манифест совпали побайтно с результатом Agent D. [Машиночитаемые результаты и SHA-256](../data/experiments/stage7/enrichment_results.json) · [Issue #28](https://github.com/ardont/recomendation-yandex-playings/issues/28)

## Инкрементальная обработка и витрина

Прототипы таксономии кодируются один раз на обновление. Признаки изменившихся игр рассчитываются партиями до 64. Чтение истории сохраняет последнюю ревизию каждой игры в памяти. При публикации прежний JSONL копируется потоком, новые ревизии дописываются в отдельный неизменяемый снимок. Повтор входа с тем же содержимым возвращает прежний снимок без запуска модели.

Воспроизведение на 500 карточках начиналось с 499 игр. Для новой «Уличные Гонки 2D» (`313463`) первое обновление добавило 384-мерный вектор. Инструкция добавила соревновательную цель с оценкой 0,569. Теги добавили вождение 0,565 и гоночный заезд 0,658. Каждый шаг изменил ровно одну игру. Хеши прочих 499 строк совпали. Повтор всего сценария дал те же три ID снимков.

В тесте интеграционного PR #31 на 30 играх карточка появилась на четвёртом месте в «Сегодня» для динамичного контекста и жанра `race` на трёх новых профилях. В объяснении показан вклад аспекта «Вождение». В полном каталоге игра стала 33-й из 33 кандидатов этой ленты при лимите показа в пять игр. Правка загрузчика связывает названия из `catalog_ml.json` с исходными `source_tag_ids`. На пилоте после правки источник тегов доступен у всех 30 карточек. [PR #31](https://github.com/ardont/recomendation-yandex-playings/pull/31)

В локальном нагрузочном прогоне на macOS ARM64 1 000 синтетических карточек с тремя отзывами на каждую обработаны за 38,93 с. Одно обновление заняло 1,817 с, повтор дубликата 0,285 с. 999 незатронутых строк совпали, повтор вернул тот же снимок. Пиковое потребление памяти процесса составило 749 МиБ. Стоимость первичного расчёта зависит от длины и разнообразия текстов.

## Оценка источников

Для эксперимента использованы одинаковые карточки и пары «игра × аспект» во всех четырёх вариантах. Разметка и семейства закреплены до расчётов. В целевой диагностике шесть семейств в development и шесть в holdout. Метки авторства Codex относятся к свидетельствам в текстовых полях карточек. `null` и непроверенные аспекты исключены из метрик. Синтетическая проверка содержит восемь специально подготовленных карточек. [Заморозка реальной диагностики](../data/experiments/stage7/enrichment_label_freeze.json) · [Слабые метки](../data/experiments/stage7/yandex_weak_aspect_labels.json) · [Синтетические метки](../data/fixtures/enrichment/ablation/labels.json)

| Holdout и метод | Описание | + инструкция | + теги | + отзывы |
|---|---:|---:|---:|---:|
| Яндекс, слабые метки, обе реализации | 0,370 | 0,533 | 0,606 | 0,606 |
| Синтетика, MiniLM | 0,200 | 0,800 | 0,875 | 0,875 |
| Синтетика, MiniLM со словарными совпадениями | 0,364 | 0,875 | 0,941 | 0,941 |

В таблице приведён micro-F1. На реальном holdout с инструкциями и тегами precision составил 0,909, recall 0,455, macro-F1 0,467. Обнаружен ложный аспект «Вождение» у карточки про управление заправкой. Большинство ошибок составили пропущенные аспекты. Тексты отзывов отсутствуют во всей поставке Яндекс Игр. Для оценки вклада реальных отзывов потребуется разрешённая выборка. Для независимого сравнения необходимы человеческие метки на новых семействах. Многометочная модель на эмбеддингах требует более крупной целевой разметки. [Протокол #33](https://github.com/ardont/recomendation-yandex-playings/issues/33)

## Steam и игровые аспекты

По проверенному манифесту Agent D локально исследованы 600 карточек, 430 словарных записей и 640 отзывов. Точные совпадения дали 11 кандидатов для обсуждения с Agent B. Среди них `Resource Management` встречается у 15 игр выборки, `Base-Building` у девяти, `Fast-Paced` у семи. MiniLM отметила хотя бы один аспект в 14 из 640 отзывов. Это выход модели на внешнем срезе. Аспектных эталонов для оценки этих предсказаний нет. Общая полярность UCSD относится к отзыву целиком. В Git сохранены агрегаты и хеш подготовленного манифеста. [Метаданные FronkonGames](https://huggingface.co/datasets/FronkonGames/steam-games-dataset) · [Данные UCSD и цитирование Wan и McAuley](https://cseweb.ucsd.edu/~jmcauley/datasets.html#steam_data)

## Журнал решений

- Базовая MiniLM использует `taxonomy_version 0.2+73ab6ff64d55` и `enrichment-v1`. Вариант `--aspect-method grounded` использует те же ID, добавляет совпадения с однозначными фразами, учитывает отрицания рядом с ними и объединяет повторяющиеся свидетельства для оценки поддержки. Он хранится отдельно под `enrichment-v2`.
- Оценка аспекта и тональность отзыва имеют разные поля. Противоречащие фрагменты остаются в ревизиях. Явное отрицание в инструкции или описании ограничивает перенос слабого сигнала из тегов и отзывов в экспериментальном варианте.
- Словарь Steam используется для предложения синонимов. Агентам B и C переданы проверенный снимок и сведения о совместимости. Учёт новых терминов в таксономии зависит от совместного разбора целевой разметки.
- Graphify обновлялся локально в режиме `--code-only`. Граф использован для поиска цепочек импорта, расчёта аспектов и повторного чтения снимка. Наборы данных и кеши исключены.
- `swarm_status` подтвердил Hydrogen для всех трёх ролей при запуске с локальной настройкой процесса. Вызовы `delegate_analysis` остановились на отсутствии ключа `OMNIROUTE_API_KEY`. Анализ и вычисления выполнены локально.

## Воспроизведение

Путь `PACKAGE` указывает на манифест разрешённой поставки Agent D. Используется подготовленный локальный кеш MiniLM.

```bash
PACKAGE=data/raw/authorized/source/package.json
python3 -m src.ingestion --package "$PACKAGE" --validate-real --prepare-ml \
  --output-dir data/raw/stage7-validation
python3 -m src.enrichment --package "$PACKAGE" --output-dir data/raw/stage7-runtime
python3 -m scripts.replay_real_enrichment --package "$PACKAGE" --game-id 313463 \
  --aspect-method minilm --out data/raw/stage7-replay
```

Для воспроизведения проверки API запустите команду из checkout PR #31 с правкой разрешения исходных тегов. `A_CHECKOUT` указывает на checkout Agent A.

```bash
PYTHONPATH="$PWD" python3 "$A_CHECKOUT/scripts/smoke_real_enrichment.py" \
  --replay "$A_CHECKOUT/data/raw/stage7-replay" --mood dynamic --theme race \
  --output "$A_CHECKOUT/data/raw/stage7-replay/api.json"
```

Команда оценки по замороженным слабым меткам использует первый пакет Agent D из 30 игр. Для отдельной человеческой проверки задаются новый файл меток и его предварительно зафиксированный SHA-256. Обычный запуск оценивает development. Флаг `--split holdout` запускает отложенную проверку. Параметр `--candidate-taxonomy` принимает согласованный словарь с теми же ID и новой версией.

```bash
PILOT_PACKAGE=data/raw/authorized/first-30/source/package.json
python3 -m scripts.evaluate_enrichment_sources --package "$PILOT_PACKAGE" \
  --labels data/experiments/stage7/yandex_weak_aspect_labels.json \
  --labels-sha256 e2e12e0e5d19314fb5b4c9bd63e831267c981e0ac1f2aca9eb2f5db306c52c87 \
  --split both --output data/raw/enrichment_weak_ablation.json
python3 -m scripts.measure_enrichment_scale --games 1000 --reviews-per-game 3 \
  --out data/raw/enrichment-scale
```

Для сравнения четырёх источников на синтетических карточках добавьте подготовленные отзывы.

```bash
FIXTURE=data/fixtures/enrichment/ablation
python3 -m scripts.evaluate_enrichment_sources --package "$FIXTURE/package.json" \
  --reviews "$FIXTURE/reviews.json" --labels "$FIXTURE/labels.json" \
  --labels-sha256 e78079929bd20261ed004abbab6c8bbdafe78f781a193d1e2413aaf5ceaa49dc \
  --split both --output data/raw/enrichment_synthetic_ablation.json
```

Исследование подготовленных файлов Steam использует локальный DuckDB 1.4.3 и MiniLM.

```bash
STEAM_DATA_DIR=data/raw/external/prepared
python3 -m scripts.count_steam_aspect_terms \
  --metadata "$STEAM_DATA_DIR/steam_metadata.parquet" \
  --metadata-column description --metadata-column tags \
  --metadata-column genres --metadata-column categories \
  --vocabulary "$STEAM_DATA_DIR/steam_vocabulary.parquet" \
  --reviews "$STEAM_DATA_DIR/steam_reviews.parquet" --review-aspects \
  --source-ref "Agent D prepared v1. FronkonGames v64 and UCSD Wan and McAuley" \
  --output data/raw/steam_aspect_research.json
```

## Проверки

На macOS ARM64 в ветке Agent A прошли 89 тестов и 14 подтестов. В предпросмотре объединения с PR #31 прошли 113 тестов, 25 подтестов и обе smoke-проверки. Linux AMD64 без сети прошёл 21 целевой тест, три подтеста, запуск встроенного каталога, TF-IDF fallback и проверку API с реальным снимком из 500 игр. Оба прогона сравнения источников воспроизвелись побайтно. Демо Stage 6 на тех же весах сохранило прежний журнал.

Код и результаты зафиксированы в `a946bb69eae6bdb4a2f522d29c267c4ef7fc3d7f`. [Коммит реализации](https://github.com/ardont/recomendation-yandex-playings/commit/a946bb69eae6bdb4a2f522d29c267c4ef7fc3d7f) · [PR #27](https://github.com/ardont/recomendation-yandex-playings/pull/27)
