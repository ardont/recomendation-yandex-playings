# Игротека — отчёт финального кандидата, 13.12.2026

**Статус: BLOCKED — обязательная приёмка не завершена. Только draft/pre-release.**
Код кандидата: `2b983452dae456400006208d634a3f44990e3457`. Последующие коммиты документации/CI не означают новую успешную приёмку. Фактический SHA релиза должен совпасть с проверенным HEAD.
Основание: #38 (`3a236f42f112509d4a0e670a567ba88266fbfea4`) уже содержит #37 и #36; #27/#34/#35 — отчёты A/D/B, не слиты вслепую. main и старые теги не менялись.

## Текущие проверенные результаты
Среда частичных локальных тестов: Linux x86_64, Python 3.13.5, Node 22.16.0. Точные копии проверенных файлов сверены по Git blob SHA.
- `python -m pytest -q tests/test_stage7_release_launcher.py`: 8 passed (mock внешних процессов; 0.06 s). Launcher blob cd00fceba6cdbd802a9975c0214b44e0270dfecc, test d3f45523feee5852dc69390ce7c24963d001072d.
- `python -m scripts.run_stage7_release --snapshot /tmp/igroteka-rc/nonexistent --verify-only`: exit 2, отсутствует manifest.json, fallback запрещён. Проверен отрицательный случай, не полный gate.
- `node --test tests/demo_profiles.test.mjs`: 2 passed (mock API, 0/2/8, отказ синтетики), core 8fd41c4ea6729c381454f48c4d5ea7a8199b1ab7, test 3e146a75b0744b8f5fbc030eba74cb5343227443.
- `python -m pytest -q tests/test_final_views.py -k 'radar or pseudonym'`: 2 passed, 2 deselected (0.23 s); вычислительные тесты, импорты Shelf/Context заменены заглушками, не интеграция API. Backend blob 664462723bb98ec80419f99f19a381ce085b5def, test e79b7fd530dc805bdfe94ac5779d574207f6af86.
- Полный checkout недоступен: прямой git не разрешает DNS github.com; GitHub API доступен через подключение. Реальный снимок и replay в этой среде не обнаружены. Полный pytest, реальный браузер, воспроизведение ML на текущем HEAD, проверка SHA поставки и визуальная приёмка NOT RUN/BLOCKED. Не считать 12 частичных тестов полным регрессом.

## Реализация RC
- Витрина и /pick сохраняют текущий ranker, прежние реакции, избранное, историю и API. Добавлена навигация.
- /assets/demo-profiles.html создаёт холодный/тёплый/сформированный сценарные профили через настоящий API (0/2/8). Только отдельная база с явным --db; оператор подтверждает изоляцию. Не пилот.
- /profile: шесть осей рассчитываются из известных taxonomy scores игр с обратной связью. Логика = skills.logic, mechanics.matching; реакция = skills.timing, skills.precision, paces.fast; творчество = mechanics.construction, mechanics.item_creation, mechanics.crafting, actions.assembly; исследование = actions.exploration, actions.navigation; коллекционирование = motivation.collection; стратегия = skills.planning, mechanics.resources, sessions.turn_based. На игру максимум известных scores (clip 0..1), знак реакции, среднее по известным играм, радиус max(0, signed_value). Unknown исключены, число известных показано. Это визуализация evidence, не новый ranker. Постоянный и временный профили отдельно, без временной линии вне контекста.
- /admin: чтение существующей SQLite, счётчики наблюдаемых событий /pick и каруселей, HMAC-псевдонимы, последние 100 записей; сценарные профили идентифицируются из demo localStorage текущего браузера, прочие не классифицированы. Сырые счётчики включают отменённые действия; исторический /pick не имеет snapshot/позиции/версии — unknown. Человеческий пилот не подтверждён. Админка только локально, не публичный сервис.
- /research/carousel-benchmark и /admin: исторические CSV Stage 6, P@5, NDCG и latency по моделям и профилям; отдельная маркировка синтетики. `scripts/evaluate_product.py --output data/local/final-evaluation` экспортирует результаты обязательного эксперимента на комплектном размеченном синтетическом наборе (фиксированный общий pool, K=5, per-profile, JSON/CSV). Не выдавать за качество реального каталога.
- tests/test_stage7_real_browser.py дополнен сценарием трёх чистых контекстов и потери ответа после записи лайка: повтор с тем же event_id, одна запись, reload, кабинет и admin. Тест ещё не запускался на текущем HEAD.

## Поставка D/A
D: в рабочем дереве Agent D `data/raw/live_yandex/expanded-500/runtime/snapshots/0133fc274f6b2780db7b3a9b3f1fbf719c991a2956ae11c4a069bb3397dd752c`. Указанное место документировано, доступ к байтам отсюда не подтверждён. Manifest SHA256 `d64b7919696eba377c635204d98235d2a337836fe36a71f8563b7c8fa86b21d3`; source package SHA256 `9c3a9c909a3a773564c569e9db497a40ada9d25693fdad63c539c26917a22f24`. 500 игр и 500 векторов ×384 — исторически подтверждены Stage 7.
A: `data/raw/stage7-expanded/replay/catalog_replay.json` вместе с `store/snapshots`. Получение через согласованный канал команды; сырые данные, ключи, DB не публиковать. См. docs/25_stage7_release.md.

## Воспроизведение и оставшиеся ворота
```bash
git fetch origin
git switch codex/igroteka-final-rc
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-cpu.lock
export STAGE7_SNAPSHOT="/absolute/path/to/0133fc...752c"
python -m scripts.run_stage7_release --snapshot "$STAGE7_SNAPSHOT" --verify-only
python -m scripts.run_stage7_release --snapshot "$STAGE7_SNAPSHOT" --db data/local/defense-demo.sqlite3 --port 8007
```
Для обогащения добавьте `--replay /absolute/path/to/catalog_replay.json`. Проверить /api/catalog synthetic=false, ID и покрытие. /, /pick, /assets/demo-profiles.html, /profile, /admin, /research/carousels. Не публиковать сервер за пределами loopback.
Для полного регресса установить requirements-dev.txt и Chromium: `python -m playwright install chromium`; `python -m pytest -q`; `node --test tests/demo_profiles.test.mjs`; `python -m scripts.smoke_cpu`; `python -m scripts.evaluate_product --output data/local/final-evaluation`. Реальные тесты включить с переменными из tests/test_stage7_real_browser.py и docs/25_stage7_release.md; проверить отсутствие skips обязательных сценариев. Сохранить отчёты, снять короткое видео, повторить матрицу на точном HEAD. При неуспехе оставить draft.

## Архивные доказательства (не новый прогон)
Stage 7, docs/26_stage7_audit.md: 115 тестов + 25 подтестов macOS; 101 + 25 Linux эмуляция, 6 real skips, отдельный smoke и replay; три реальные ссылки; median 27.38 ms, p95 33.89 ms на 500 играх. Stage 6: 8 синтетических профилей, holdout 64, ранее использован; P@5 M0=0.15, M1=0.775, M2=0.15, M3=0.775, M4=0.6. Это не доказательство выигрыша на реальных людях. Micro-F1 0.370/0.533/0.606 по 6 weak-label играм; реальных отзывов и пилотных данных нет. Исторический replay full-rank 33/33 не top-5. Не заявлять retention или факт запуска игры сверх наблюдаемого перехода.

## Защита
0:00–0:25 проблема/реальные данные; 0:25–1:10 /pick + cold; 1:10–1:55 warm/established + причины разных лент; 1:55–2:30 цель/радар/завершение сессии; 2:30–3:10 действие и admin; 3:10–3:45 P@5, контрольный порядок и ограничения; 3:45–4:15 replay; 4:15–4:40 потеря связи, повтор; 4:40–5:00 переход в игру, ссылка. Видео не снято. Показывать только фактически прошедшие сценарии.
[Матрица приёмки](31_jury_acceptance.md). Баллы себе не начисляем.
