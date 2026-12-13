# Игротека — запуск для жюри

**Кандидат, не опубликованный релиз.** Планируемый тег `v1.0.0-hackathon` ещё не принят.
Исходный rollback SHA: `703e3a4760446f75c196d7c92c6d5c77a9fef39f`.
Ветка полировки: [codex/igroteka-final-polish](https://github.com/ardont/recomendation-yandex-playings/tree/codex/igroteka-final-polish). Для фиксированной приёмки используйте SHA из PR/отчёта Actions, а не изменяемое имя ветки. [Draft Release](https://github.com/ardont/recomendation-yandex-playings/releases/tag/untagged-4c18884989545589482c) пока указывает на прежний RC.

## REAL: 500 игр, CPU (macOS/Linux)
Получите у команды D разрешённую полную директорию снимка, содержащую manifest.json и все файлы. Сырой снимок не в Git; доступ жюри к данным ещё требуется подтвердить. [DATA_SOURCES](DATA_SOURCES.md).
```bash
git clone https://github.com/ardont/recomendation-yandex-playings.git
cd recomendation-yandex-playings
git fetch origin
git switch --detach origin/codex/igroteka-final-polish
git rev-parse HEAD
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-cpu.lock
# Замените значение реальным путём, не вводите /path/to/delivered/snapshot буквально.
export STAGE7_SNAPSHOT="/path/to/delivered/snapshot"
python -m scripts.run_stage7_release --snapshot "$STAGE7_SNAPSHOT" --verify-only
python -m scripts.run_stage7_release --snapshot "$STAGE7_SNAPSHOT" --db data/local/defense-demo.sqlite3 --port 8008
```
Открыть http://127.0.0.1:8008/ и /api/catalog: synthetic=false, snapshot_id=0133fc274f6b2780db7b3a9b3f1fbf719c991a2956ae11c4a069bb3397dd752c. Launcher проверяет manifest и векторы, отказывается при ошибке. Интернет нужен для внешних игр/обложек, не для ranker. При занятости порта выберите свободный. Для остановки Ctrl+C. Для replay: дополнительно `--replay /path/to/catalog_replay.json` вместе с соседним store/snapshots.

## SYNTHETIC: только тесты
```bash
RECO_DB_PATH=data/local/synthetic-check.sqlite3 python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8009
```
В чистом окружении без RECO_* overrides: 32 синтетические игры, не сдача реального каталога. Не создавать demo 0/2/8 на этом режиме. /admin и /research только loopback (не через публичный reverse proxy; Docker bridge может быть отклонён).

## Приёмка
```bash
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
export RECO_STAGE7_SMOKE_SNAPSHOT="$STAGE7_SNAPSHOT"
export RECO_STAGE7_SMOKE_MANIFEST_SHA256=d64b7919696eba377c635204d98235d2a337836fe36a71f8563b7c8fa86b21d3
python -m pytest -q
node --test tests/demo_profiles.test.mjs
python -m scripts.evaluate_product --output data/local/final-evaluation
```
Для предыдущего снимка/реального replay задайте RECO_STAGE7_SMOKE_PREVIOUS_SNAPSHOT, RECO_STAGE7_SMOKE_PREVIOUS_MANIFEST_SHA256 и RECO_STAGE7_SMOKE_ENRICHMENT_REPLAY. Для проверки внешних ссылок с сетью: RECO_STAGE7_CHECK_LIVE_LINKS=1. Skips не являются PASS. Чистый клон на реальных данных ещё не подтверждён для нового SHA.
