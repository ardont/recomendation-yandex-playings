# 16. Game Intelligence и холодный старт игры

## Контракт для ML и продукта

В `data/fixtures/enrichment/catalog.json` одна новая синтетическая игра с ID `enrich-beacon-archive`. [Пакет импорта v0](../data/fixtures/enrichment/package.json) · [Пример sidecar с неизвестными значениями](../data/fixtures/enrichment/contract_example/game_evidence.jsonl)

Каталог v0 сохраняет исходные ID тегов. `catalog_ml.json` передаёт названия тегов в `source_tags` и исходные ID в `source_tag_ids`. Строки `game_features.jsonl` сохраняют формат существующего ранжировщика. `game_evidence.jsonl` подключается отдельно и связывается по строковому `game_id`.

- Строка sidecar содержит `game_id`, `feature_version`, `taxonomy_version`, `updated_at` в UTC, `synthetic`, `aspects` и `session_properties`.
- Элемент `aspects` содержит `tag_id`, `score` от 0 до 1, `evidence_strength` от 0 до 1, `source_kind`, массив строк `evidence_refs` и `sentiment`. Источник указан как `title`, `description`, `how_to_play`, `source_tags`, `reviews` или `mixed`. Тональность может быть `positive`, `negative`, `neutral`, `mixed` или `null`.
- `score` описывает поддержку характеристики в профиле. `evidence_strength` отражает степень поддержки источниками. Оба значения некалиброванные. При отсутствии поддержки характеристика может отсутствовать в списке. Тональность относится к отзывам.
- `session_properties` содержит `startup_minutes`, `round_minutes`, `can_resume` и `source_kind`. Неизвестные значения передаются как `null`. При отсутствии строки sidecar используйте признаки и известные поля каталога.
- Пример с `feature_version: "schema-example"` показывает форму данных до подготовки признаков. Фактические оценки появятся в сгенерированных снимках.

[Общий контракт Stage 6](https://github.com/ardont/recomendation-yandex-playings/issues/20) · [Обогащение](https://github.com/ardont/recomendation-yandex-playings/issues/21) · [Валидация каталога](https://github.com/ardont/recomendation-yandex-playings/issues/26)
