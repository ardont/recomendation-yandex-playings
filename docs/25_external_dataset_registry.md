# Внешние исследовательские датасеты

Проверено 13 декабря 2026 года. Версии, размеры и адреса загрузки закреплены в `data/fixtures/acquisition/external_sources.json`. Данные и манифесты с SHA-256 находятся в `data/raw/external`. Подготовка использует Python и DuckDB 1.4.3.

## Источники и условия использования

| Источник | Объём и условия | Что подготовлено |
| --- | --- | --- |
| FronkonGames Steam Games Dataset | Kaggle v64, MIT, `games.csv` 526 170 188 Б и `games.json` 1 069 776 900 Б. Выборка получена через Hugging Face Dataset Viewer того же издателя. API вернул закреплённый `X-Revision` `3466fde01ee75553ad9cfa3f67a84f3969ae7694`. [Kaggle v64](https://www.kaggle.com/api/v1/datasets/view/fronkongames/steam-games-dataset) · [Hugging Face](https://huggingface.co/datasets/FronkonGames/steam-games-dataset) | 12 равномерно разнесённых блоков по 50 записей из 154 221 строки split `train`. 2 661 689 Б ответов API, 600 уникальных Steam AppID, 565 описаний и 343 игры с тегами. |
| Hisham Abdelqader, Steam Games Metadata and Player Reviews (2020–2024) | Версия 2, DOI `10.17632/jxy85cr3th.2`, CC BY 4.0. В публикации указаны 31 832 390 отзывов для 23 107 игр. [Запись Mendeley](https://data.mendeley.com/datasets/jxy85cr3th/2) · [Статья](https://link.springer.com/article/10.1007/s11042-026-21207-8) | HTTPS-запросы к странице и списку файлов вернули HTTP 403. Размеры отдельных файлов остались неизвестными. Воспроизводимый импорт отдельных разрешённых CSV поддерживается скриптами ниже. |
| UCSD Steam Video Game and Bundle Data | Публичная выдача со ссылками на публикации для цитирования. Отдельная лицензия на распространение не указана. Использование в локальном исследовании команды. `bundle_data.json.gz` 92 498 Б, `steam_games.json.gz` 2 664 464 Б, `australian_user_reviews.json.gz` 6 935 922 Б. [Загрузка и цитирование](https://mcauleylab.ucsd.edu/public_datasets/data/datasets.html#steam_data) · [Расширенное описание UCSD](https://cseweb.ucsd.edu/~jmcauley/datasets.html#steam_data) | 613 бандлов, 3 500 уникальных членств. 2 362 карточки с совпавшими Steam AppID из 2 816 ID, встречавшихся в выборке бандлов и отзывов. 640 отзывов для 32 игр с обеими полярностями, из них 444 положительных и 196 отрицательных. У 532 есть полная дата публикации. |
| Anton Kozyriev, Game Recommendations on Steam | Kaggle v28, CC0 1.0. `recommendations.csv` 2 023 223 067 Б, `users.csv` 193 068 018 Б. Файлы `games.csv` и `games_metadata.json` 4 863 790 и 17 548 605 Б. `app_id`, `user_id`, дата, часы игры и `is_recommended` подходят для отдельного временного эксперимента. [Карточка и лицензия](https://www.kaggle.com/api/v1/datasets/view/antonkozyriev/game-recommendations-on-steam) · [Список файлов](https://www.kaggle.com/api/v1/datasets/list/antonkozyriev/game-recommendations-on-steam) | Проверены схема и размеры. События оставлены до постановки отдельного эксперимента. |
| Yandex Yambda | Apache-2.0, издатель указывает исследовательское назначение. Ревизия `4dcfdd370180347ac75f6ece07d76cac196e3da4`. Только `sequential/50m/likes.parquet`, 6 847 183 Б, 8 283 непустых/доступных пользовательских строк файла и 881 456 событий. [Карточка](https://huggingface.co/datasets/yandex/yambda) · [Ревизия источника](https://huggingface.co/datasets/yandex/yambda/tree/4dcfdd370180347ac75f6ece07d76cac196e3da4/sequential/50m) | Из 200 детерминированно выбранных последовательностей получено 18 753 отметки `like`, включая 10 559 с `is_organic=true`. |
| RecSys Challenge 2025 | Synerise, CC BY-NC 4.0. Пять типов событий интернет-магазина и Parquet со свойствами товаров. Около 150 млн посещений и 19 млн пользователей. [Данные и условия](https://www.recsyschallenge.com/2025/#dataset) · [Схема файлов](https://github.com/Synerise/recsys2025) | Подходит как протокол для построения профилей и временной проверки. Загрузка отложена до отдельного сценария. |

Для UCSD следует указать *Generating and Personalizing Bundle Recommendations on Steam*, Apurva Pathak, Kshitiz Gupta, Julian McAuley, SIGIR 2017, и *Item Recommendation on Monotonic Behavior Chains*, Mengting Wan, Julian McAuley, RecSys 2018. Для исторических метаданных V2 также указан *Self-Attentive Sequential Recommendation*, Wang-Cheng Kang, Julian McAuley, ICDM 2018. [Список публикаций UCSD](https://cseweb.ucsd.edu/~jmcauley/datasets.html#steam_data)

## Таблицы для Agent A и Agent B

| Файл в `data/raw/external/prepared-v2` | Поля и применение |
| --- | --- |
| `steam_metadata.parquet` | 600 строк. `item_id` вида `steam:<appid>`, `title`, `description`, `release_date_source`, списки `genres`, `categories`, `tags`, исходные `source_row`, `source_split`, `source_revision`. Вход для словаря механик и подбора примеров. Теги отражают метки исходной площадки. |
| `steam_vocabulary.parquet` | 430 строк. `kind` (`tag`, `genre`, `category`), `term_key`, `source_label`, `games` с числом уникальных игр в выборке. Кандидаты в синонимы и определения для ручной проверки Agent A. Равномерный отбор блоков по строкам ограничивает объём и сохраняет разнообразие, но не задаёт вероятности по всему каталогу Steam. |
| `steam_reviews.parquet` | 640 строк. `item_id`, `source`, `source_url`, `review_ref` по хешу текста, `text`, `posted_on`, `language`, `overall_sentiment`, `weak_label`. Метка отражает `recommend` из UCSD. Для аспектной разметки извлекать конкретное свидетельство из текста. В исходнике UCSD отсутствует поле языка, поэтому `language` пусто. |
| `steam_bundle_members.parquet` | 3 500 строк. `bundle_id` вида `steam:bundle:<id>`, `item_id`, `bundle_title`, `item_title`, `source_genres`. Пригодно для поиска пар и тематических групп. Отражает состав коммерческих наборов на момент сбора UCSD. |
| `steam_ucsd_metadata.parquet` | 2 362 исторические карточки, ограниченные ID из бандлов и выбранных отзывов. `item_id`, `title`, `release_date_source`, `genres`, `tags`. Совпадение выполняется по Steam AppID в одном пространстве идентификаторов. |
| `yambda_like_sequences.parquet` | 18 753 события. `sample_user_id` с локальным номером, `item_id` вида `yambda:track:<id>`, `event_index`, `source_timestamp`, `is_organic`, `event_type`. Время сохранено в относительной шкале источника. Начальная дата скрыта издателем, порядок событий проверен. Подходит для отдельной проверки импорта последовательностей и обработки органических событий. Все события из файла являются отметками `like`. [Пояснение издателя о времени](https://huggingface.co/datasets/yandex/yambda/discussions/15) |

UCSD выгружен в память с лимитом 8 МиБ. Архив содержит поля аккаунтов, которые отбрасываются перед записью. Из текста убираются ссылки, контакты, упоминания аккаунтов по шаблонам и прямые совпадения с ID автора. В выборке остаётся свободный текст для работы команды в локальном окружении. Для сравнения ML методов на каталоге Яндекс Игр сохраняйте отдельную редакционную разметку и разделение по семействам игр согласно [#33](https://github.com/ardont/recomendation-yandex-playings/issues/33).

## Воспроизведение

Запускайте команды из корня ветки. На macOS с Python.org при отсутствии корней в Python можно указать системный файл `export SSL_CERT_FILE=/etc/ssl/cert.pem`. Проверка TLS остаётся включённой.

```bash
python3 -m scripts.fetch_external_research --list
python3 -m venv data/raw/external/venv
data/raw/external/venv/bin/python -m pip install duckdb==1.4.3

python3 -m scripts.fetch_external_research --source steam-metadata \
  --license-reviewed --license-note 'MIT, FronkonGames, doi:10.57967/hf/0511' \
  --revision 3466fde01ee75553ad9cfa3f67a84f3969ae7694 \
  --viewer-slices 12 --rows-per-slice 50 --max-mib 8
python3 -m scripts.fetch_external_research --source ucsd-bundles \
  --license-reviewed --license-note 'UCSD research and SIGIR 2017 citation' --max-mib 1
python3 -m scripts.fetch_external_research --source ucsd-games \
  --license-reviewed --license-note 'UCSD research and ICDM 2018 citation' --max-mib 4
python3 -m scripts.sample_external_steam_reviews --stream-source ucsd-reviews \
  --license-note 'UCSD research and RecSys 2018 citation' \
  --max-mib 8 --max-games 32 --per-game 20 \
  --out data/raw/external/ucsd-reviews/steam_review_sample.jsonl
python3 -m scripts.fetch_external_research --source yambda \
  --license-reviewed --license-note 'Apache-2.0, Yandex Yambda research only' \
  --file sequential/50m/likes.parquet --revision 4dcfdd370180347ac75f6ece07d76cac196e3da4 --max-mib 8

data/raw/external/venv/bin/python -m scripts.prepare_external_research \
  --metadata data/raw/external/steam-metadata/metadata-3466fde01ee7-12x50.json \
  --bundles data/raw/external/ucsd-bundles/bundle_data.json.gz \
  --ucsd-games data/raw/external/ucsd-games/steam_games.json.gz \
  --reviews data/raw/external/ucsd-reviews/steam_review_sample.jsonl \
  --yambda data/raw/external/yambda/likes.parquet --yambda-users 200
```

Публичный viewer отвечает за текущую ревизию. При изменении `X-Revision` CLI завершает работу до записи смешанного среза. Сохранённая выборка проверяется по SHA-256. Для Mendeley после восстановления доступа выберите CSV из DOI, сверьте размеры и заголовки, зарегистрируйте их через `fetch_external_research --source mendeley-steam-2020-24 --local-file ...`. `sample_external_steam_reviews <директория CSV> --review-column <фактическое имя> --rating-column <фактическое имя> --max-games 32 --per-game 20` сохраняет только выбранные поля и текстовые хеши.
